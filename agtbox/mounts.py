"""The mount planner: one list of entries from every layer, checked against the
block list, resolved (hides, layer precedence, missing paths) and sorted parent
before child. Sandboxes only render the result."""
import os
import sys
import unicodedata
from dataclasses import dataclass, field
from typing import Optional

from agtbox import core, paths

BUILTIN, SANDBOX, HOST, PROJECT_DIR, PROJECT, SKILL = range(1, 7)
CASE_INSENSITIVE = sys.platform == "darwin"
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


def _key(part):
    """A host path component as compared: on macOS, ignoring case and Unicode form."""
    if not CASE_INSENSITIVE:
        return part
    return unicodedata.normalize("NFD", unicodedata.normalize("NFD", part).casefold())


def rel_under(path, root):
    """The host `path`'s components below `root` ([] when they are the same path),
    or None when it is not at or under `root`."""
    p = [x for x in os.path.normpath(path).split("/") if x]
    r = [x for x in os.path.normpath(root).split("/") if x]
    if len(p) < len(r) or [_key(x) for x in p[:len(r)]] != [_key(x) for x in r]:
        return None
    return p[len(r):]


def blocks_from(files):
    out = []
    for f in files:
        for b in f.block:
            if b.endswith("/*"):
                out.append(Block(b[:-2] or "/", True, f.path))
            else:
                out.append(Block(b, False, f.path))
    return out


def _refuses(block, path):
    r, b = os.path.realpath(path), os.path.realpath(block.path)
    return rel_under(b, r) is not None or (block.subtree and bool(rel_under(r, b)))


def check_blocks(requests, blocks):
    """Refuse every host (path, origin) that is, contains, or (for a /* block) is
    inside a blocked path; both sides are compared resolved."""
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
    """Refuse a dst given twice in one layer; a hide (a host path) is compared
    only with other hides."""
    seen, errors = {}, []
    for e in entries:
        key = (e.layer, e.kind == "hide", os.path.normpath(e.dst))
        if key in seen:
            where = (seen[key].origin if seen[key].origin == e.origin
                     else f"{seen[key].origin} and {e.origin}")
            errors.append(f"{e.dst} is given twice in the {LAYER_NAMES[e.layer]} layer ({where})")
        else:
            seen[key] = e
    _fail(errors)


def _resolve_hides(entries, hidden_dir, hidden_file):
    """A hide names a host object: a placeholder goes wherever a visible bind shows
    it (bind.dst + its path below bind.src), unless a deeper bind shows something
    else there. Built-in hides are realpath'd; a missing or unseen hide is skipped."""
    binds = [e for e in entries if e.kind != "hide"]
    visible = [b for b in _highest_per_path(binds) if b.kind in ("rw", "ro") and not b.hidden]
    out, placed = list(binds), set()
    for h in (e for e in entries if e.kind == "hide"):
        path = _hide_path(h)
        if not os.path.lexists(path):
            continue
        src = hidden_dir if os.path.isdir(path) and not os.path.islink(path) else hidden_file
        for b in visible:
            rel = rel_under(path, b.src)
            if rel is None:
                continue
            place = os.path.normpath(os.path.join(b.dst, *rel))
            if _nearest(visible, place) is b and (place, h.layer) not in placed:
                placed.add((place, h.layer))  # two hides of one object: one placeholder
                out.append(Mount(dst=place, kind="ro", src=src, layer=h.layer,
                                 origin=h.origin, hidden=True))
    return out


def _hide_path(h):
    """A hide's host path: built-in hides realpath'd, the others as configured."""
    return os.path.realpath(h.dst) if h.layer == BUILTIN else os.path.normpath(h.dst)


def _highest_per_path(entries, overrides=None):
    """Keep the highest layer per dst (a hide beats a bind in its own layer);
    record in `overrides` the highest entry each winner replaced."""
    best, losers = {}, {}
    for e in entries:
        key = os.path.normpath(e.dst)
        if key not in best or e.layer > best[key].layer or (
                e.layer == best[key].layer and e.hidden and not best[key].hidden):
            if key in best:
                losers[key] = best[key]
            best[key] = e
        elif key not in losers or e.layer > losers[key].layer:
            losers[key] = e
    if overrides is not None:
        overrides.update(losers)
    return [e for e in entries if best[os.path.normpath(e.dst)] is e]


def _nothing_inside_hides(entries):
    """Drop a hide inside another hide; refuse any other entry inside one."""
    hides = [e for e in entries if e.hidden]
    entries = [e for e in entries
               if not (e.hidden and any(is_within(e.dst, h.dst) for h in hides))]
    errors = []
    for h in (e for e in entries if e.hidden):
        for e in entries:
            if is_within(e.dst, h.dst):
                errors.append(f"{e.dst} ({_who(e)}) is inside the hidden {h.dst} ({_who(h)}); "
                              f"mount {h.dst} itself to override the hide")
    _fail(errors)
    return entries


def _missing(e, own_roots):
    """A source that doesn't exist and isn't Agent Box's own (created before launch)."""
    return e.src is not None and not os.path.exists(e.src) and not _under(e.src, own_roots)


def _missing_sources(entries, own_roots, warnings):
    """Drop optional entries whose source is missing, and ro ones (with a warning)
    unless they would replace a lower entry at their dst; the rest are refused
    later, if they win their path."""
    kept = []
    for e in entries:
        if not _missing(e, own_roots) or (not e.optional and (
                e.kind == "rw" or _replaces_lower(e, entries, own_roots))):
            kept.append(e)
        elif not e.optional:
            warnings.append(f"{e.src} ({_who(e)}) does not exist; skipping it")
    return kept


def _replaces_lower(e, entries, own_roots):
    """A bind from a lower layer, with a source, is at `e`'s dst (dropping `e`
    would expose it)."""
    key = os.path.normpath(e.dst)
    return any(o.kind != "hide" and o.layer < e.layer and os.path.normpath(o.dst) == key
               and not _missing(o, own_roots) for o in entries)


def _missing_winning_sources(entries, own_roots):
    _fail([f"{e.src} ({_who(e)}) does not exist"
           for e in entries if not e.hidden and _missing(e, own_roots)])


def _missing_mountpoints(entries, own_roots, hidden_dir, create):
    """Each mount's mountpoint on the host, inside its nearest parent bind, walked
    with lstat (no symlinks; a sandbox mount inside another sandbox mount is not
    walked).
    Missing parts are created in Agent Box's own storage, or for built-in/skill
    entries, whatever the parent's kind; anywhere else they are an error."""
    errors = []
    for e in entries:
        parent = _nearest([a for a in entries if a.dst != e.dst], e.dst)
        if parent is None or parent.kind not in ("rw", "ro") or (
                e.layer == SANDBOX and parent.layer == SANDBOX):
            continue
        rel = os.path.relpath(e.dst, parent.dst)
        mp = os.path.normpath(os.path.join(parent.src, rel))
        if e.hidden:
            is_dir = e.src == hidden_dir
        else:  # a missing source here is Agent Box's own, created as a dir
            is_dir = e.src is None or not os.path.exists(e.src) or os.path.isdir(e.src)
        if paths.walk(parent.src, rel, f"mountpoint for {e.dst}"):
            continue
        if _under(mp, own_roots) or e.layer in (BUILTIN, SKILL):
            create.append((parent.src, rel, is_dir))
            continue
        errors.append(f"{e.dst} ({_who(e)}) needs {mp} created inside {parent.dst} "
                      f"({_who(parent)}); create it or mount something narrower")
    _fail(errors)


def sort_mounts(entries):
    """Stable sort by path components: a parent precedes its descendants."""
    return sorted(entries, key=lambda m: [p for p in os.path.normpath(m.dst).split("/") if p])


def plan(entries, own_roots, hidden_dir, hidden_file):
    """Resolve the entries into the mounts to render: refuse same-layer duplicates,
    drop missing optional/ro sources (not a ro one over a lower entry), turn hides
    into placeholder binds, keep the highest layer per path, refuse a winning entry
    with a missing source and entries inside a hide, and list mountpoints to create. Blocks are checked
    separately (check_blocks)."""
    warnings, create, overrides = [], [], {}
    _same_layer_dupes(entries)
    entries = _missing_sources(entries, own_roots, warnings)
    entries = _resolve_hides(entries, hidden_dir, hidden_file)
    entries = _highest_per_path(entries, overrides)
    _missing_winning_sources(entries, own_roots)
    entries = _nothing_inside_hides(entries)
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
