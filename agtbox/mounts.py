"""The mount planner: one list of entries from every layer, checked against the
block list, resolved (hides, layer precedence, missing paths) and sorted parent
before child. Sandboxes only render the result."""
import os
from dataclasses import dataclass, field
from typing import Optional

from agtbox import core, paths

BUILTIN, SANDBOX, HOST, PROJECT_DIR, PROJECT, SKILL = range(1, 7)
LAYER_NAMES = {BUILTIN: "built-in", SANDBOX: "sandbox", HOST: "host",
               PROJECT_DIR: "project dir", PROJECT: "project", SKILL: "skill"}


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
    create: list        # (root, rel, is_dir) mountpoints to create before launch
    warnings: list      # message bodies; the caller prefixes and prints them
    overrides: dict = field(default_factory=dict)  # dst -> the highest entry it replaced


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


def _resolve_hides(entries, hidden_dir, hidden_file):
    """A hide names a host object: a placeholder goes wherever a visible bind shows
    it (bind.dst + its path below bind.src), unless a deeper bind shows something
    else there. Built-in hides are realpath'd; a missing or unseen hide is skipped."""
    binds = [e for e in entries if e.kind != "hide"]
    visible = [b for b in _highest_per_path(binds) if b.kind in ("rw", "ro") and not b.hidden]
    out = list(binds)
    for h in (e for e in entries if e.kind == "hide"):
        path = _hide_path(h)
        if not os.path.lexists(path):
            continue
        src = hidden_dir if os.path.isdir(path) and not os.path.islink(path) else hidden_file
        for b in visible:
            if path != b.src and not is_within(path, b.src):
                continue
            place = os.path.normpath(os.path.join(b.dst, os.path.relpath(path, b.src)))
            if _nearest(visible, place) is b:
                out.append(Mount(dst=place, kind="ro", src=src, layer=h.layer,
                                 origin=h.origin, hidden=True))
    return out


def _hide_path(h):
    """A hide's host path: built-in hides realpath'd, the others as configured."""
    return os.path.realpath(h.dst) if h.layer == BUILTIN else os.path.normpath(h.dst)


def _mapped_into_hides(entries):
    """Refuse a host/project bind that shows a hidden host path, or something
    inside one, under another name (dst != src)."""
    hides = [(_hide_path(h), h) for h in entries if h.kind == "hide"]
    errors = []
    for e in entries:
        if e.layer not in (HOST, PROJECT) or e.kind not in ("rw", "ro") or e.dst == e.src:
            continue
        for path, h in hides:
            if e.src == path or is_within(e.src, path):
                errors.append(f"{e.dst} ({_who(e)}) shows {e.src}, which is hidden by {h.dst} "
                              f"({_who(h)}); mount {path} at its own path to override the hide")
                break
    _fail(errors)


def _highest_per_path(entries, overrides=None):
    """Keep the highest layer per dst; record in `overrides` the highest entry
    each winner replaced."""
    best, losers = {}, {}
    for e in entries:
        key = os.path.normpath(e.dst)
        if key not in best or e.layer > best[key].layer:
            if key in best:
                losers[key] = best[key]
            best[key] = e
        elif key not in losers or e.layer > losers[key].layer:
            losers[key] = e
    if overrides is not None:
        overrides.update(losers)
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


def _missing_mountpoints(entries, own_roots, hidden_dir, create):
    """Each mount's mountpoint on the host, inside its nearest parent bind. Under a
    rw parent the path is walked with lstat (no symlinks); missing parts are
    created in Agent Box's own storage, or for built-in/skill entries, and are an
    error anywhere else."""
    errors = []
    for e in entries:
        parent = _nearest([a for a in entries if a.dst != e.dst], e.dst)
        if parent is None or parent.kind not in ("rw", "ro"):
            continue
        rel = os.path.relpath(e.dst, parent.dst)
        mp = os.path.normpath(os.path.join(parent.src, rel))
        if e.hidden:
            is_dir = e.src == hidden_dir
        else:  # a missing source here is Agent Box's own, created as a dir
            is_dir = e.src is None or not os.path.exists(e.src) or os.path.isdir(e.src)
        if parent.kind == "rw":
            if paths.mountpoint_exists(parent.src, rel):
                continue
            if _under(mp, own_roots) or e.layer in (BUILTIN, SKILL):
                create.append((parent.src, rel, is_dir))
                continue
        else:
            if os.path.lexists(mp) or _under(mp, own_roots):
                continue
            if e.layer in (BUILTIN, SKILL):
                create.append((parent.src, rel, is_dir))
                continue
        errors.append(f"{e.dst} ({_who(e)}) needs {mp} created inside {parent.dst} "
                      f"({_who(parent)}); create it or mount something narrower")
    _fail(errors)


def sort_mounts(entries):
    """Stable sort by path components: a parent precedes its descendants."""
    return sorted(entries, key=lambda m: [p for p in os.path.normpath(m.dst).split("/") if p])


def plan(entries, own_roots, hidden_dir, hidden_file):
    """Resolve the entries into the mounts to render: refuse same-layer duplicates
    and binds that show a hidden path under another name, drop or refuse missing
    sources, turn hides into placeholder binds, keep the highest layer per path,
    refuse entries inside a hide, and list mountpoints to create. Blocks are
    checked separately (check_blocks)."""
    warnings, create, overrides = [], [], {}
    _same_layer_dupes(entries)
    _mapped_into_hides(entries)
    entries = _missing_sources(entries, own_roots, warnings)
    entries = _resolve_hides(entries, hidden_dir, hidden_file)
    entries = _highest_per_path(entries, overrides)
    _nothing_inside_hides(entries)
    _missing_mountpoints(entries, own_roots, hidden_dir, create)
    return Plan(mounts=sort_mounts(entries), create=create, warnings=warnings,
                overrides=overrides)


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
        layer = LAYER_NAMES[m.layer]
        old = p.overrides.get(os.path.normpath(m.dst))
        if old is not None:
            layer += f"  [overrides {LAYER_NAMES[old.layer]} {'hide' if old.hidden else old.kind}]"
        rows.append(("  " * len(stack) + name, kind, src, layer))
        stack.append(m)
    widths = [max((len(r[i]) for r in rows), default=0) for i in range(3)]
    for r in rows:
        print("  ".join([r[i].ljust(widths[i]) for i in range(3)] + [r[3]]).rstrip(), file=out)
    for root, rel, is_dir in p.create:
        path = os.path.join(root, rel)
        print(f"create: {_tilde(path, home_dir)} ({'dir' if is_dir else 'file'})", file=out)


def skill_mount(skills_dir):
    """The bundled skill, read-only at <HOME>/<skills_dir>/<SKILL_NAME>, in the top layer."""
    return Mount(f"{core.HOME}/{skills_dir}/{core.SKILL_NAME}", "ro", core.SKILL_SRC, SKILL, "skill")
