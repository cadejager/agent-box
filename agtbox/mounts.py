"""The mount planner: one list of entries from every layer, checked against the
block list, resolved (hides, layer precedence, missing paths) and sorted parent
before child. Sandboxes only render the result."""
import os
from dataclasses import dataclass
from typing import Optional

from agtbox import core

BUILTIN, SANDBOX, HOST, PROJECT_DIR, PROJECT, USER, SKILL = range(1, 8)
LAYER_NAMES = {BUILTIN: "built-in", SANDBOX: "sandbox", HOST: "host",
               PROJECT_DIR: "project dir", PROJECT: "project", USER: "user", SKILL: "skill"}


@dataclass(frozen=True)
class Mount:
    """One mount. kind: rw, ro, hide (planned into a ro bind of a placeholder,
    hidden=True), dev, proc. origin: the config file or flag it came from."""
    dst: str
    kind: str
    src: Optional[str] = None
    layer: int = BUILTIN
    origin: str = ""
    optional: bool = False
    hidden: bool = False


@dataclass(frozen=True)
class Block:
    path: str
    subtree: bool
    origin: str


def is_within(path, parent):
    """`path` is strictly below `parent`, compared by components."""
    path, parent = os.path.normpath(path), os.path.normpath(parent)
    if path == parent:
        return False
    return path.startswith(parent.rstrip("/") + "/")


def blocks_from(files):
    out = []
    for f in files:
        for b in f.block:
            if b.endswith("/*"):
                out.append(Block(b[:-2] or "/", True, f.path))
            else:
                out.append(Block(b, False, f.path))
    return out


def _forms(path):
    return {os.path.normpath(path), os.path.realpath(path)}


def _refuses(block, path):
    for r in _forms(path):
        for b in _forms(block.path):
            if r == b or is_within(b, r) or (block.subtree and is_within(r, b)):
                return True
    return False


def check_blocks(requests, blocks):
    """Refuse every (path, origin) that is, contains, or (for a /* block) is
    inside a blocked path."""
    errors = []
    for path, origin in requests:
        for b in blocks:
            if _refuses(b, path):
                errors.append(f"refusing to mount {path} ({origin}): it is or contains "
                              f"blocked {b.path}{'/*' if b.subtree else ''} ({b.origin})")
                break
    if errors:
        raise SystemExit("\n".join(f"Error: {e}" for e in errors))


@dataclass
class Plan:
    mounts: list        # sorted, ready to render
    create: list        # host dirs to create before launch
    warnings: list      # message bodies; the caller prefixes and prints them


def _fail(errors):
    if errors:
        raise SystemExit("\n".join(f"Error: {e}" for e in errors))


def _who(m):
    return f"{m.origin or LAYER_NAMES[m.layer]}, {LAYER_NAMES[m.layer]} layer"


def _under(path, roots):
    return any(path == r or is_within(path, r) for r in roots)


def _nearest(entries, dst):
    """The entry at `dst`, else the closest entry strictly above it."""
    best = None
    for e in entries:
        if (e.dst == dst or is_within(dst, e.dst)) and (best is None or len(e.dst) > len(best.dst)):
            best = e
    return best


def _shows_host(e, path):
    """`e` (at or above `path`) shows the host's own `path` there."""
    if e is None or e.kind not in ("rw", "ro") or e.hidden:
        return False
    return os.path.normpath(os.path.join(e.src, os.path.relpath(path, e.dst))) == path


def _same_layer_dupes(entries):
    seen, errors = {}, []
    for e in entries:
        key = (e.layer, os.path.normpath(e.dst))
        if key in seen:
            errors.append(f"{e.dst} is given twice in the {LAYER_NAMES[e.layer]} layer "
                          f"({seen[key].origin} and {e.origin})")
        else:
            seen[key] = e
    _fail(errors)


def _resolve_hides(entries, hidden_dir, hidden_file, warnings):
    """A hide applies only where the host's own path is visible in the sandbox,
    judged against the highest-layer bind at or above it."""
    binds = [e for e in entries if e.kind != "hide"]
    visible = _highest_per_path(binds)
    out, errors = list(binds), []
    for h in (e for e in entries if e.kind == "hide"):
        cli = h.origin == "-x"
        path = os.path.normpath(h.dst)
        if os.path.lexists(path) and os.path.realpath(path) != path:
            if cli:
                errors.append(f"-x {path}: it goes through a symlink; hide the real path "
                              f"{os.path.realpath(path)} instead")
                continue
            path = os.path.realpath(path)
        if not os.path.lexists(path):
            if cli:
                warnings.append(f"-x {path} does not exist; nothing to hide")
            continue
        if not _shows_host(_nearest(visible, path), path):
            if cli:
                warnings.append(f"-x {path} isn't visible in the sandbox; nothing to hide")
            continue
        src = hidden_dir if os.path.isdir(path) and not os.path.islink(path) else hidden_file
        out.append(Mount(dst=path, kind="ro", src=src, layer=h.layer, origin=h.origin, hidden=True))
    _fail(errors)
    return out


def _highest_per_path(entries):
    best = {}
    for e in entries:
        key = os.path.normpath(e.dst)
        if key not in best or e.layer > best[key].layer:
            best[key] = e
    return [e for e in entries if best[os.path.normpath(e.dst)] is e]


def _nothing_inside_hides(entries):
    errors = []
    for h in (e for e in entries if e.hidden):
        for e in entries:
            if is_within(e.dst, h.dst):
                errors.append(f"{e.dst} ({_who(e)}) is inside the hidden {h.dst} ({_who(h)}); "
                              f"mount {h.dst} itself to override the hide")
    _fail(errors)


def _missing_sources(entries, own_roots, warnings):
    kept, errors = [], []
    for e in entries:
        if e.src is None or os.path.exists(e.src):
            kept.append(e)
        elif _under(e.src, own_roots):
            kept.append(e)  # Agent Box's own: created before launch
        elif e.optional:
            pass
        elif e.kind == "rw":
            errors.append(f"{e.src} ({_who(e)}) does not exist")
        else:
            warnings.append(f"{e.src} ({_who(e)}) does not exist; skipping it")
    _fail(errors)
    return kept


def _missing_mountpoints(entries, own_roots, create):
    errors = []
    for e in entries:
        parent = _nearest([a for a in entries if a.dst != e.dst], e.dst)
        if parent is None or parent.kind not in ("rw", "ro"):
            continue
        mp = os.path.normpath(os.path.join(parent.src, os.path.relpath(e.dst, parent.dst)))
        if os.path.lexists(mp):
            continue
        if _under(mp, own_roots):
            continue  # inside Agent Box's own dirs: the sandbox creates it
        if e.layer in (BUILTIN, SKILL):
            create.append(mp)  # always mounted, even inside a host tree
        else:
            errors.append(f"{e.dst} ({_who(e)}) needs {mp} created inside {parent.dst} "
                          f"({_who(parent)}); create it or mount something narrower")
    _fail(errors)


def sort_mounts(entries):
    """Stable sort by path components: a parent precedes its descendants."""
    return sorted(entries, key=lambda m: [p for p in os.path.normpath(m.dst).split("/") if p])


def plan(entries, own_roots, hidden_dir, hidden_file):
    """Resolve the entries into the mounts to render: refuse same-layer duplicates,
    turn hides into placeholder binds, keep the highest layer per path, refuse
    entries inside a hide, drop or refuse missing sources, and list mountpoints
    to create. Blocks are checked separately (check_blocks)."""
    warnings, create = [], []
    _same_layer_dupes(entries)
    entries = _resolve_hides(entries, hidden_dir, hidden_file, warnings)
    entries = _highest_per_path(entries)
    _nothing_inside_hides(entries)
    entries = _missing_sources(entries, own_roots, warnings)
    _missing_mountpoints(entries, own_roots, create)
    return Plan(mounts=sort_mounts(entries), create=create, warnings=warnings)


def _tilde(path, home_dir):
    if path == home_dir or is_within(path, home_dir):
        return "~" + path[len(home_dir.rstrip("/")):]
    return path


def print_tree(p, home_dir, out):
    """One line per mount, indented under its nearest ancestor entry."""
    rows, stack = [], []
    for m in p.mounts:
        while stack and not is_within(m.dst, stack[-1].dst):
            stack.pop()
        name = os.path.relpath(m.dst, stack[-1].dst) if stack else m.dst
        if m.hidden:
            kind, src = f"hide ({'dir' if m.src.endswith('-dir') else 'file'})", ""
        else:
            kind = m.kind
            src = _tilde(m.src, home_dir) if m.src and m.src != m.dst else ""
        rows.append(("  " * len(stack) + name, kind, src, LAYER_NAMES[m.layer]))
        stack.append(m)
    widths = [max((len(r[i]) for r in rows), default=0) for i in range(3)]
    for r in rows:
        print("  ".join([r[i].ljust(widths[i]) for i in range(3)] + [r[3]]).rstrip(), file=out)
    for c in p.create:
        print(f"create: {_tilde(c, home_dir)}", file=out)


def skill_mount(skills_dir):
    """The bundled skill, read-only at <HOME>/<skills_dir>/<SKILL_NAME>, in the top layer."""
    return Mount(f"{core.HOME}/{skills_dir}/{core.SKILL_NAME}", "ro", core.SKILL_SRC, SKILL, "skill")
