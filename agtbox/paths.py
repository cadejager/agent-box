"""Host paths: lstat walks that find a symlink in a path or check or create a
mountpoint under a root without following links, and whether one path is inside
another."""
import os
import stat


def _parts(rel):
    return [p for p in rel.split("/") if p]


def refuse_link(path, link, what=""):
    """Exit: `path` (described by `what`) has the symlink `link` in it."""
    raise SystemExit(f"Error: {path}{f' ({what})' if what else ''} contains a symlink: {link}")


def walk(root, rel, what="", create=False, mode=0o777):
    """Walk `rel` below `root` one component at a time with lstat, refusing a
    symlink (`what` describes the path in the error) or a component under a
    non-directory. A missing component is created as a dir (`mode`, umask
    applies) when `create`; otherwise the walk stops there and returns False.
    True when all of `rel` exists. `root` itself is not checked."""
    path = root
    for part in _parts(rel):
        path = os.path.join(path, part)
        try:
            st = os.lstat(path)
        except NotADirectoryError:
            raise SystemExit(f"Error: {os.path.dirname(path)} is not a directory.") from None
        except FileNotFoundError:
            if not create:
                return False
            try:
                os.mkdir(path, mode)
            except FileExistsError:
                pass  # created concurrently: validated below like any other
            st = os.lstat(path)
        if stat.S_ISLNK(st.st_mode):
            refuse_link(os.path.join(root, rel), path, what)
    return True


def ensure_home_dir(root, rel, mode=0o777):
    """`walk` creating `rel` under `root`; the last component must be a directory too."""
    walk(root, rel, create=True, mode=mode)
    path = os.path.join(root, *_parts(rel))
    if not os.path.isdir(path):
        raise SystemExit(f"Error: {path} is not a directory.")
    return path


def first_symlink(path):
    """The first component of the absolute `path`, from `/`, that is a symlink;
    None if there is none. Stops (None) at a missing component or one under a
    non-directory. Creates nothing."""
    cur = "/"
    for part in _parts(os.path.normpath(path)):
        cur = os.path.join(cur, part)
        try:
            st = os.lstat(cur)
        except (FileNotFoundError, NotADirectoryError):
            return None
        if stat.S_ISLNK(st.st_mode):
            return cur
    return None


def _check_type(path, is_dir):
    st = os.lstat(path)
    if stat.S_ISLNK(st.st_mode):
        refuse_link(path, path)
    if is_dir and not stat.S_ISDIR(st.st_mode):
        raise SystemExit(f"Error: {path} is not a directory.")
    if not is_dir and stat.S_ISDIR(st.st_mode):
        raise SystemExit(f"Error: {path} is a directory.")


def ensure_mountpoint(root, rel, is_dir):
    """Create the mountpoint `root/rel` (a 0500 dir, or an empty 0400 file) and
    its missing parent dirs, refusing any symlink or wrong-type component.
    Returns the full path."""
    parent = ensure_home_dir(root, os.path.dirname(rel.strip("/")))
    path = os.path.join(parent, os.path.basename(rel.rstrip("/")))
    try:
        if is_dir:
            os.mkdir(path, 0o500)
        else:
            fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o400)
            os.fchmod(fd, 0o400)
            os.close(fd)
    except FileExistsError:
        pass  # existing (or created concurrently): validated below
    except PermissionError:
        raise SystemExit(f"Error: can't create the mountpoint {path}: {parent} "
                         f"is not writable.") from None
    _check_type(path, is_dir)
    return path


def _samefile(a, b):
    try:
        return os.path.samefile(a, b)
    except OSError:
        return False


def at_or_inside(path, parent):
    """Host `path` is `parent` or below it. Both are resolved; `path` and each dir
    above it are compared with `parent` by name (it may not exist) and as files."""
    path, parent = os.path.realpath(path), os.path.realpath(parent)
    while path != parent and not _samefile(path, parent):
        if path == "/":
            return False
        path = os.path.dirname(path)
    return True
