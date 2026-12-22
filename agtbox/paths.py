"""Host paths: lstat walks that find a symlink in a path or check or create a
mountpoint under a root without following links, and whether one path is inside
another."""
import os
import stat
from dataclasses import dataclass


def _parts(rel):
    return [p for p in rel.split("/") if p]


def _described(path, what):
    return f"{path} ({what})" if what else path


def refuse_link(path, link, what=""):
    """Exit: `path` (described by `what`) has the symlink `link` in it."""
    raise SystemExit(f"Error: {_described(path, what)} contains a symlink: {link}")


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
            raise SystemExit(f"Error: {_described(os.path.join(root, rel), what)}: "
                             f"{os.path.dirname(path)} is not a directory.") from None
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


def _check_type(path, is_dir):
    st = os.lstat(path)
    if stat.S_ISLNK(st.st_mode):
        refuse_link(path, path)
    if is_dir and not stat.S_ISDIR(st.st_mode):
        raise SystemExit(f"Error: {path} is not a directory.")
    if not is_dir and not stat.S_ISREG(st.st_mode):
        reason = "is a directory" if stat.S_ISDIR(st.st_mode) else "is not a regular file"
        raise SystemExit(f"Error: {path} {reason}.")


def ensure_mountpoint(root, rel, is_dir):
    """Create the mountpoint `root/rel` (a 0700 dir, or an empty 0400 file) and
    its missing parent dirs, refusing any symlink or wrong-type component.
    Returns the full path."""
    parent = ensure_home_dir(root, os.path.dirname(rel.strip("/")), mode=0o700)
    path = os.path.join(parent, os.path.basename(rel.rstrip("/")))
    try:
        if is_dir:
            os.mkdir(path, 0o700)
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


@dataclass(frozen=True)
class Repair:
    path: str
    action: str
    identity: tuple

    def apply(self):
        """Only touch the same object that was inspected during planning."""
        if not walk("/", self.path):
            raise SystemExit(f"Error: mountpoint disappeared: {self.path}")
        st = os.lstat(self.path)
        if (st.st_dev, st.st_ino) != self.identity or not _eligible(self.path, st, self.action):
            raise SystemExit(f"Error: mountpoint changed: {self.path}")
        if self.action == "chmod 0700":
            fd = os.open(self.path, os.O_DIRECTORY | os.O_NOFOLLOW | os.O_RDONLY)
            try:
                current = os.fstat(fd)
                if (current.st_dev, current.st_ino) != self.identity:
                    raise SystemExit(f"Error: mountpoint changed: {self.path}")
                os.fchmod(fd, 0o700)
            finally:
                os.close(fd)
        elif self.action == "replace with directory":
            os.unlink(self.path)
            os.mkdir(self.path, 0o700)
        else:
            os.rmdir(self.path)
            ensure_mountpoint(os.path.dirname(self.path), os.path.basename(self.path), False)


def _eligible(path, st, action):
    if st.st_uid != os.getuid():
        return False
    if action == "chmod 0700":
        return stat.S_ISDIR(st.st_mode) and stat.S_IMODE(st.st_mode) == 0o500
    if action == "replace with directory":
        return stat.S_ISREG(st.st_mode) and st.st_size == 0 and st.st_nlink == 1
    return stat.S_ISDIR(st.st_mode) and not os.listdir(path)


def inspect_mountpoint(root, rel, dst, is_dir, managed, repairs):
    """Return whether the leaf will exist after repairs, without changing it."""
    path = root
    leaf = os.path.join(root, rel)
    legacy = None
    for part in _parts(rel):
        path = os.path.join(path, part)
        try:
            st = os.lstat(path)
        except FileNotFoundError:
            if legacy:
                repairs[legacy.path] = legacy
            return False
        except NotADirectoryError:
            raise SystemExit(f"Error: {root} is not a directory (mountpoint for {dst}).") from None
        if stat.S_ISLNK(st.st_mode):
            refuse_link(leaf, path, f"mountpoint for {dst}")
        need_dir = path != leaf or is_dir
        identity = (st.st_dev, st.st_ino)
        matches = stat.S_ISDIR if need_dir else stat.S_ISREG
        if matches(st.st_mode):
            legacy = None
            if managed and need_dir and _eligible(path, st, "chmod 0700"):
                legacy = Repair(path, "chmod 0700", identity)
            continue
        action = "replace with directory" if need_dir else "replace with file"
        if not managed or not _eligible(path, st, action):
            raise SystemExit(f"Error: cannot {action} at {path} (mountpoint for {dst}).")
        if legacy:
            repairs[legacy.path] = legacy
        repairs[path] = Repair(path, action, identity)
        # A replacement parent will be empty. Its children can be created later.
        return path == leaf
    return True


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
