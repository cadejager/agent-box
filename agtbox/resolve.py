"""Turn a mount request into a bind or a symlink to place, walking its path one
component at a time. Trusted (root-owned, in root-only dirs) links are followed;
any other link is reproduced as a link and nothing behind it is bound."""
import os
import stat

from agtbox.mounts import Mount

MAX_LINKS = 40


def is_trusted(path, lstat=os.lstat):
    """The link is root-owned and every dir from its parent up to / is root-owned
    and writable by root only."""
    if lstat(path).st_uid != 0:
        return False
    d = os.path.dirname(path)
    while True:
        st = lstat(d)
        if st.st_uid != 0 or stat.S_IMODE(st.st_mode) & 0o022:
            return False
        if d == "/":
            return True
        d = os.path.dirname(d)


def _owner(path):
    try:
        return os.lstat(path).st_uid
    except OSError:
        return "?"


def _follow(link, trusted, links, origin):
    """The physical path a trusted link points to; every link on the way must be
    trusted. Returns (path, links followed so far)."""
    links += 1
    if links > MAX_LINKS:
        raise SystemExit(f"Error: too many symlinks at {link} ({origin})")
    text = os.readlink(link)
    host = "/" if os.path.isabs(text) else os.path.dirname(link)
    for part in text.split("/"):
        if part in ("", "."):
            continue
        if part == "..":
            host = os.path.dirname(host)
            continue
        cand = os.path.join(host, part)
        if not os.path.islink(cand):
            host = cand
        elif trusted(cand):
            host, links = _follow(cand, trusted, links, origin)
        else:
            raise SystemExit(f"Error: {link} ({origin}) goes through {cand}, a symlink owned by "
                             f"uid {_owner(cand)}; mount its target directly")
    return host, links


def resolve_request(path, kind, layer, origin, trusted=None):
    """A bind Mount(dst=path as typed, src=host path), or a symlink Mount at the
    first untrusted link (src = its text, made absolute if a trusted link moved
    its directory)."""
    trusted = trusted or is_trusted
    path = os.path.abspath(path)
    dst, host, links = "/", "/", 0
    for part in [p for p in path.split("/") if p]:
        dst = os.path.join(dst, part)
        cand = os.path.join(host, part)
        if not os.path.islink(cand):
            host = cand
            continue
        if not trusted(cand):
            text = os.readlink(cand)
            if not os.path.isabs(text) and os.path.dirname(cand) != os.path.dirname(dst):
                text = os.path.normpath(os.path.join(os.path.dirname(cand), text))
            return Mount(dst, "symlink", text, layer, origin, want=kind, host=cand)
        host, links = _follow(cand, trusted, links, origin)
    return Mount(dst, kind, host, layer, origin)
