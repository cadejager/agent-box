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
    hidden=True), symlink (src is the link text), dev, proc.
    origin: the config file or flag it came from. For a symlink: want is the
    requested rw/ro and host the link's own host path."""
    dst: str
    kind: str
    src: Optional[str] = None
    layer: int = BUILTIN
    origin: str = ""
    optional: bool = False
    hidden: bool = False
    want: Optional[str] = None
    host: Optional[str] = None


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


def _refuses(block, paths):
    for r in paths:
        for b in _forms(block.path):
            if r == b or is_within(b, r) or (block.subtree and is_within(r, b)):
                return True
    return False


def check_blocks(requests, blocks, *, links=()):
    """Refuse every (path, origin) that is, contains, or (for a /* block) is
    inside a blocked path. Link copies only expose the link at its own path."""
    errors = []
    checks = [(path, origin, _forms(path)) for path, origin in requests]
    checks += [(m.dst, m.origin, {m.dst}) for m in links]
    for path, origin, paths in checks:
        for b in blocks:
            if _refuses(b, paths):
                errors.append(f"refusing to mount {path} ({origin}): it is or contains "
                              f"blocked {b.path}{'/*' if b.subtree else ''} ({b.origin})")
                break
    if errors:
        raise SystemExit("\n".join(f"Error: {e}" for e in errors))


@dataclass
class Plan:
    mounts: list            # sorted, ready to render
    warnings: list          # message bodies; the caller prefixes and prints them
    links: tuple = ()       # (symlink, parent bind): links to place in owned storage
    mountpoints: tuple = () # (entry, parent bind): mountpoints to create in owned storage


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


def _shows(e, sandbox_path, host_path):
    """`e` (at or above `sandbox_path`) shows the host's `host_path` there."""
    if e is None or e.kind not in ("rw", "ro") or e.hidden:
        return False
    seen = os.path.join(e.src, os.path.relpath(sandbox_path, e.dst))
    return os.path.realpath(seen) == os.path.realpath(host_path)


def _merge_links(entries):
    """Identical symlinks in one layer (two requests through one link) become one,
    rw if either asked for rw."""
    out, seen = [], {}
    for e in entries:
        key = (e.layer, e.dst, e.src)
        if e.kind != "symlink":
            out.append(e)
        elif key not in seen:
            seen[key] = len(out)
            out.append(e)
        elif e.want == "rw":
            out[seen[key]] = e
    return out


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
    """A hide protects the host object at its real path: a placeholder goes at
    every sandbox path where a visible bind shows that object (judged against the
    highest-layer bind at or above it), never at a symlink."""
    binds = [e for e in entries if e.kind != "hide"]
    visible = _highest_per_path(binds)
    out = list(binds)
    for h in (e for e in entries if e.kind == "hide"):
        cli = h.origin == "-x"
        if not os.path.lexists(h.dst):
            if cli:
                warnings.append(f"-x {h.dst} does not exist; nothing to hide")
            continue
        obj = os.path.realpath(h.dst)
        places = []
        for e in visible:
            if e.kind not in ("rw", "ro") or e.hidden:
                continue
            src = os.path.realpath(e.src)
            if obj == src or is_within(obj, src):
                pos = os.path.normpath(os.path.join(e.dst, os.path.relpath(obj, src)))
                if pos not in places and _shows(_nearest(visible, pos), pos, obj):
                    places.append(pos)
        if not places and cli:
            warnings.append(f"-x {h.dst} isn't visible in the sandbox; nothing to hide")
        src = hidden_dir if os.path.isdir(obj) else hidden_file
        out += [Mount(dst=pos, kind="ro", src=src, layer=h.layer, origin=h.origin, hidden=True)
                for pos in places]
    return out


def _check_hidden(entries, hides):
    """Refuse what reaches a hidden path (the hide's path or its real path, or
    below) without naming it: the project dir always, a symlink, and a bind that
    went through a symlink (dst differs from its real source). Naming the exact
    path in a higher layer (not the project dir) overrides the hide."""
    errors = []
    for h in hides:
        if not os.path.lexists(h.dst):
            continue
        forms = {os.path.normpath(h.dst), os.path.realpath(h.dst)}
        for e in entries:
            if e.hidden or e.kind not in ("rw", "ro", "symlink"):
                continue
            if e.kind == "symlink":
                paths = [e.dst]
            elif e.layer == PROJECT_DIR or os.path.realpath(e.src) != os.path.normpath(e.dst):
                paths = [e.dst, os.path.realpath(e.src)]
            else:
                continue
            if not any(p == f or is_within(p, f) for p in paths for f in forms):
                continue
            if e.dst in forms and e.layer > h.layer and e.layer != PROJECT_DIR:
                continue
            if e.layer == PROJECT_DIR:
                errors.append(f"{e.dst} ({_who(e)}) reaches the hidden {h.dst} ({_who(h)}); "
                              f"the project dir can't override a hide, use another dir")
            else:
                errors.append(f"{e.dst} ({_who(e)}) reaches the hidden {h.dst} ({_who(h)}); "
                              f"name {h.dst} itself in a higher layer to override the hide")
    _fail(errors)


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
        if e.kind == "symlink" or e.src is None or os.path.exists(e.src):
            kept.append(e)
        elif (e.hidden or e.layer in (BUILTIN, SANDBOX, SKILL)) and _under(e.src, own_roots):
            kept.append(e)  # Agent Box's own: created before launch
        elif e.optional:
            pass
        elif e.kind == "rw":
            errors.append(f"{e.src} ({_who(e)}) does not exist")
        else:
            warnings.append(f"{e.src} ({_who(e)}) does not exist; skipping it")
    _fail(errors)
    return kept


def _missing_mountpoints(entries, own_roots, link_roots, warnings):
    """Mountpoints inside owned storage are listed for host-side creation; a
    missing one inside a host bind is an error (the skill is skipped instead).
    Returns (entries kept, mountpoints)."""
    errors, kept, listed = [], [], []
    for e in entries:
        parent = _nearest([a for a in entries if a.dst != e.dst], e.dst)
        if parent is None or parent.kind not in ("rw", "ro"):
            kept.append(e)
            continue
        relative = os.path.relpath(e.dst, parent.dst)
        mp = os.path.join(parent.src, relative)
        if parent.src in link_roots and e.layer not in (BUILTIN, SKILL):
            listed.append((e, parent))
        elif os.path.lexists(mp) or _under(mp, own_roots):
            pass
        elif e.layer == SKILL:
            warnings.append(f"the bundled skill isn't mounted: {mp} doesn't exist inside "
                            f"{parent.dst} ({_who(parent)})")
            continue
        else:
            errors.append(f"{e.dst} ({_who(e)}) needs {mp} created inside {parent.dst} "
                          f"({_who(parent)}); create it or mount something narrower")
        kept.append(e)
    _fail(errors)
    return kept, tuple(listed)


def _owner(path):
    try:
        return os.lstat(path).st_uid
    except OSError:
        return "?"


def _seen(e, sandbox_path):
    """The host path a bind `e` shows at `sandbox_path` (at or below its dst)."""
    return os.path.normpath(os.path.join(e.src, os.path.relpath(sandbox_path, e.dst)))


def _sandbox_realpath(binds, path):
    """`path` with every symlink the sandbox would meet followed, each read from
    the host through the bind that shows it; None after too many links."""
    parts = [p for p in path.split("/") if p]
    cur, hops = "/", 0
    while parts:
        part = parts.pop(0)
        if part in (".", ".."):
            cur = os.path.dirname(cur) if part == ".." else cur
            continue
        nxt = os.path.join(cur, part)
        cover = _nearest(binds, nxt)
        if cover is None or cover.kind not in ("rw", "ro") or cover.hidden:
            cur = nxt
            continue
        host = _seen(cover, nxt)
        if not os.path.islink(host):
            cur = nxt
            continue
        hops += 1
        if hops > 40:
            return None
        text = os.readlink(host)
        parts = [p for p in text.split("/") if p] + parts
        if os.path.isabs(text):
            cur = "/"
    return cur


def _check_link(link, binds, warnings, errors):
    """The link must reach, in the sandbox, the same existing host object it reaches
    on the host, with the mode the request asked for (ro into rw only warns); links
    on the way are followed as the sandbox would follow them."""
    text = link.src
    in_sandbox = text if os.path.isabs(text) else os.path.normpath(
        os.path.join(os.path.dirname(link.dst), text))
    on_host = os.path.realpath(os.path.join(os.path.dirname(link.host), text))
    final = _sandbox_realpath(binds, in_sandbox)
    cover = _nearest(binds, final) if final else None
    what = (f"{link.dst} ({_who(link)}) is a symlink owned by uid {_owner(link.host)} "
            f"pointing to {text}")
    visible = (cover is not None and cover.kind in ("rw", "ro") and not cover.hidden
               and os.path.exists(_seen(cover, final))
               and os.path.realpath(_seen(cover, final)) == on_host)
    if not visible:
        errors.append(f"{what}, which is not visible in the sandbox; mount {on_host} directly")
    elif link.want == "rw" and cover.kind == "ro":
        errors.append(f"{what}, which is read-only in the sandbox; mount it with -w {on_host}")
    elif link.want == "ro" and cover.kind == "rw":
        warnings.append(f"{what}, which is writable in the sandbox")


def _plan_links(entries, link_roots, warnings):
    """Place links in the sandbox root, or in owned storage; drop a link a bind
    already shows. Every link is checked (_check_link), placed or dropped."""
    rendered, stored, errors = [], [], []
    binds = [e for e in entries if e.kind != "symlink"]
    for link in (e for e in entries if e.kind == "symlink"):
        if any(is_within(e.dst, link.dst) for e in entries):
            errors.append(f"{link.dst} ({_who(link)}) has mounts beneath it; "
                          "mount those paths at their real locations")
            continue
        _check_link(link, binds, warnings, errors)
        parent = _nearest(binds, link.dst)
        if parent is None:
            rendered.append(link)
        elif _shows(parent, link.dst, link.host):
            continue  # the parent bind already contains exactly this link
        elif parent.kind == "rw" and parent.layer == BUILTIN and parent.src in link_roots:
            stored.append((link, parent))
        else:
            errors.append(f"{link.dst} ({_who(link)}) would require writing a symlink "
                          f"inside {parent.dst} ({_who(parent)})")
    _fail(errors)
    return rendered, tuple(stored)


def sort_mounts(entries):
    """Stable sort by path components: a parent precedes its descendants."""
    return sorted(entries, key=lambda m: [p for p in os.path.normpath(m.dst).split("/") if p])


def plan(entries, own_roots, hidden_dir, hidden_file, *, link_roots=()):
    """Resolve the entries into the mounts to render: refuse same-layer duplicates,
    turn hides into placeholder binds, keep the highest layer per path, refuse
    entries inside a hide, drop or refuse missing sources, and list mountpoints
    to create. Blocks are checked separately (check_blocks)."""
    warnings = []
    entries = _merge_links(entries)
    _same_layer_dupes(entries)
    protected = {e.dst for e in entries if e.layer == BUILTIN and e.src in link_roots}
    _fail([f"{e.dst} ({_who(e)}) cannot replace an Agent Box storage mount with a symlink"
           for e in entries if e.kind == "symlink" and e.dst in protected])
    bound = {e.dst for e in entries if e.kind != "symlink"}
    entries = [e for e in entries if e.kind != "symlink" or e.dst not in bound]
    hides = [e for e in entries if e.kind == "hide"]
    entries = _resolve_hides(entries, hidden_dir, hidden_file, warnings)
    entries = _highest_per_path(entries)
    _check_hidden(entries, hides)
    _nothing_inside_hides(entries)
    entries = _missing_sources(entries, own_roots, warnings)
    links, stored = _plan_links(entries, link_roots, warnings)
    binds = [e for e in entries if e.kind != "symlink"]
    binds, mountpoints = _missing_mountpoints(binds, own_roots, link_roots, warnings)
    return Plan(mounts=sort_mounts(binds + links), warnings=warnings, links=stored,
                mountpoints=mountpoints)


def _tilde(path, home_dir):
    if path == home_dir or is_within(path, home_dir):
        return "~" + path[len(home_dir.rstrip("/")):]
    return path


def print_tree(p, home_dir, out):
    """One line per mount, indented under its nearest ancestor entry."""
    rows, stack = [], []
    stored = [link for link, _ in p.links]
    for m in sort_mounts(p.mounts + stored):
        while stack and not is_within(m.dst, stack[-1].dst):
            stack.pop()
        name = os.path.relpath(m.dst, stack[-1].dst) if stack else m.dst
        if m.hidden:
            kind, src = f"hide ({'dir' if m.src.endswith('-dir') else 'file'})", ""
        elif m.kind == "symlink":
            kind, src = m.kind, repr(m.src)
        else:
            kind = m.kind
            src = _tilde(m.src, home_dir) if m.src and m.src != m.dst else ""
        rows.append(("  " * len(stack) + name, kind, src, LAYER_NAMES[m.layer]))
        stack.append(m)
    widths = [max((len(r[i]) for r in rows), default=0) for i in range(3)]
    for r in rows:
        print("  ".join([r[i].ljust(widths[i]) for i in range(3)] + [r[3]]).rstrip(), file=out)
    seen = set()
    for e, parent in p.mountpoints:
        for dst, is_dir in _to_create(e, parent):
            if dst not in seen:
                seen.add(dst)
                print(f"create: {_tilde(dst, home_dir)} ({'0500' if is_dir else '0400'})", file=out)


def _to_create(e, parent):
    """(sandbox path, is a dir) for each missing component from below `parent`
    down to `e`'s mountpoint, judged on the host."""
    out, dst = [], parent.dst
    parts = os.path.relpath(e.dst, parent.dst).split("/")
    for i, part in enumerate(parts):
        dst = os.path.join(dst, part)
        host = os.path.join(parent.src, *parts[:i + 1])
        if os.path.lexists(host) and not os.path.islink(host):
            continue
        last = i == len(parts) - 1
        out.append((dst, os.path.isdir(e.src) if last else True))
    return out


def skill_mount(skills_dir):
    """The bundled skill, read-only at <HOME>/<skills_dir>/<SKILL_NAME>, in the top layer."""
    return Mount(f"{core.HOME}/{skills_dir}/{core.SKILL_NAME}", "ro", core.SKILL_SRC, SKILL, "skill")
