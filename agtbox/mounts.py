"""The mount planner: one list of entries from every layer, checked against the
block list, resolved (layer precedence, missing paths) and sorted parent before
child. Sandboxes only render the result."""
import os
from dataclasses import dataclass, field
from typing import Optional

from agtbox import core, paths

BUILTIN, SANDBOX, HOST, PROJECT_DIR, PROJECT, SKILL = range(1, 7)
LAYER_NAMES = {BUILTIN: "built-in", SANDBOX: "sandbox", HOST: "host",
               PROJECT_DIR: "project dir", PROJECT: "project", SKILL: "skill"}


@dataclass(frozen=True)
class Mount:
    """One mount. kind: rw, ro, dev or proc. origin: the config file or flag it
    came from."""
    dst: str
    kind: str
    src: Optional[str] = None
    layer: int = BUILTIN
    origin: str = ""
    optional: bool = False
    prepared: bool = False  # preparation provides the source even on first run


@dataclass(frozen=True)
class Block:
    path: str
    subtree: bool
    origin: str


def is_within(path, parent):
    """Sandbox `path` is strictly below `parent`, compared by components."""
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


def _refuses(block, path):
    return paths.at_or_inside(block.path, path) or (
        block.subtree and paths.at_or_inside(path, block.path))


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
    core.refuse(errors)


@dataclass
class Plan:
    mounts: list        # sorted, ready to render
    create: list        # (root, rel, is_dir) mountpoints to create before launch
    warnings: list      # message bodies; the caller prefixes and prints them
    overrides: dict = field(default_factory=dict)  # dst -> the highest entry it replaced
    repairs: list = field(default_factory=list)

    def prepare_mountpoints(self):
        for repair in self.repairs:
            repair.apply()
        for entry in self.create:
            paths.ensure_mountpoint(*entry)


def _who(m):
    return f"{m.origin or LAYER_NAMES[m.layer]}, {LAYER_NAMES[m.layer]} layer"


def _under(path, roots):
    return any(path == r or is_within(path, r) for r in roots)


def nearest(entries, dst):
    """The entry at `dst`, else the closest entry strictly above it."""
    best = None
    for e in entries:
        if (e.dst == dst or is_within(dst, e.dst)) and (best is None or len(e.dst) > len(best.dst)):
            best = e
    return best


def _same_layer_dupes(entries):
    """Refuse a dst given twice in one layer."""
    seen, errors = {}, []
    for e in entries:
        key = (e.layer, os.path.normpath(e.dst))
        if key in seen:
            where = (seen[key].origin if seen[key].origin == e.origin
                     else f"{seen[key].origin} and {e.origin}")
            errors.append(f"{e.dst} is given twice in the {LAYER_NAMES[e.layer]} layer ({where})")
        else:
            seen[key] = e
    core.refuse(errors)


def _highest_per_path(entries, overrides):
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
    overrides.update(losers)
    return [e for e in entries if best[os.path.normpath(e.dst)] is e]


def _check_sources(entries, warnings):
    """Entries whose source exists. A missing rw source is refused; a missing ro
    one is dropped with a warning, an optional one silently."""
    kept, errors = [], []
    for e in entries:
        if e.prepared or e.src is None or os.path.exists(e.src):
            kept.append(e)
        elif e.optional:
            continue
        elif e.kind == "rw":
            errors.append(f"{e.src} ({_who(e)}) does not exist")
        else:
            warnings.append(f"{e.src} ({_who(e)}) does not exist; not mounting {e.dst}")
    core.refuse(errors)
    return kept


def _no_ro_inside_rw(entries):
    """Refuse a host/project ro entry whose host path is at or inside a rw one's:
    the sandbox could change it there."""
    rw = [e for e in entries if e.kind == "rw"]
    core.refuse([f"{e.src} ({_who(e)}) is read-only but inside {w.src}, "
                 f"mounted read-write ({_who(w)})"
                 for e in entries if e.kind == "ro" and e.layer in (HOST, PROJECT)
                 for w in rw if paths.at_or_inside(e.src, w.src)])


def _missing_mountpoints(entries, own_roots, create, repairs):
    """Each mount's mountpoint on the host, inside its nearest parent bind, walked
    with lstat (no symlinks; a sandbox mount inside another sandbox mount is not
    walked).
    Missing parts are created in Agent Box's own storage, or for built-in/skill
    entries, whatever the parent's kind; anywhere else they are an error."""
    errors = []
    for e in entries:
        parent = nearest([a for a in entries if a.dst != e.dst], e.dst)
        if parent is None or parent.kind not in ("rw", "ro") or (
                e.layer == SANDBOX and parent.layer == SANDBOX):
            continue
        rel = os.path.relpath(e.dst, parent.dst)
        mp = os.path.normpath(os.path.join(parent.src, rel))
        is_dir = e.src is None or os.path.isdir(e.src) or (e.prepared and e.kind == "rw")
        managed = _under(parent.src, own_roots)
        if paths.inspect_mountpoint(parent.src, rel, e.dst, is_dir, managed, repairs):
            continue
        if managed or e.layer in (BUILTIN, SKILL):
            create.append((parent.src, rel, is_dir))
            continue
        errors.append(f"{e.dst} ({_who(e)}) needs {mp} created inside {parent.dst} "
                      f"({_who(parent)}); create it or mount something narrower")
    core.refuse(errors)


def sort_mounts(entries):
    """Stable sort by path components: a parent precedes its descendants."""
    return sorted(entries, key=lambda m: [p for p in os.path.normpath(m.dst).split("/") if p])


def plan(entries, own_roots):
    """Resolve the entries into the mounts to render: refuse same-layer duplicates,
    keep the highest layer per path, check the sources of what is left, refuse
    ro inside rw, and list mountpoints to create. Blocks are checked separately
    (check_blocks)."""
    warnings, create, overrides = [], [], {}
    _same_layer_dupes(entries)
    entries = _highest_per_path(entries, overrides)
    entries = _check_sources(entries, warnings)
    _no_ro_inside_rw(entries)
    repairs = {}
    _missing_mountpoints(entries, own_roots, create, repairs)
    return Plan(mounts=sort_mounts(entries), create=create, warnings=warnings,
                overrides=overrides, repairs=[repairs[k] for k in sorted(repairs)])


def print_tree(p, home_dir, out):
    """One line per mount, indented under its nearest ancestor entry."""
    rows, stack = [], []
    for m in p.mounts:
        while stack and not is_within(m.dst, stack[-1].dst):
            stack.pop()
        name = os.path.relpath(m.dst, stack[-1].dst) if stack else m.dst
        src = core.tilde(m.src, home_dir) if m.src and m.src != m.dst else ""
        layer = LAYER_NAMES[m.layer]
        old = p.overrides.get(os.path.normpath(m.dst))
        if old is not None:
            layer += f"  [overrides {LAYER_NAMES[old.layer]} {old.kind}]"
        rows.append(("  " * len(stack) + name, m.kind, src, layer))
        stack.append(m)
    widths = [max((len(r[i]) for r in rows), default=0) for i in range(3)]
    for r in rows:
        print("  ".join([r[i].ljust(widths[i]) for i in range(3)] + [r[3]]).rstrip(), file=out)
    for repair in p.repairs:
        print(f"{repair.action}: {core.tilde(repair.path, home_dir)}", file=out)
    for root, rel, is_dir in p.create:
        path = os.path.join(root, rel)
        print(f"create: {core.tilde(path, home_dir)} ({'dir' if is_dir else 'file'})", file=out)


def skill_mount(skills_dir):
    """The bundled skill, read-only at <HOME>/<skills_dir>/<SKILL_NAME>, in the top layer."""
    return Mount(f"{core.HOME}/{skills_dir}/{core.SKILL_NAME}", "ro", core.SKILL_SRC, SKILL, "skill")
