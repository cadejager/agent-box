"""lstat walks over host paths: find a symlink in a path, and check or create a
mountpoint under a root without following links."""
import os
import stat



def _parts(rel):
    return [p for p in rel.split("/") if p]


def ensure_home_dir(root, rel, mode=0o777):
    """Walk the home-relative `rel` from `root` one component at a time with lstat,
    creating missing ones (`mode` on creation, umask applies). Refuse any component
    that is a symlink or not a directory."""
    path = root
    for part in [p for p in rel.split("/") if p]:
        path = os.path.join(path, part)
        try:
            st = os.lstat(path)
        except FileNotFoundError:
            try:
                os.mkdir(path, mode)
            except FileExistsError:
                pass  # created concurrently: validated below like any other
            st = os.lstat(path)
        if stat.S_ISLNK(st.st_mode):
            raise SystemExit(f"Error: {path} is a symlink; refusing to use it.")
        if not stat.S_ISDIR(st.st_mode):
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


def mountpoint_exists(root, rel):
    """Walk `rel` under `root` with lstat: False at the first missing component,
    True if all of it exists. Refuses a symlink component and a parent component
    that is not a directory. `root` itself is not checked."""
    path = root
    parts = _parts(rel)
    for i, part in enumerate(parts):
        path = os.path.join(path, part)
        try:
            st = os.lstat(path)
        except FileNotFoundError:
            return False
        if stat.S_ISLNK(st.st_mode):
            raise SystemExit(f"Error: {path} is a symlink; refusing to use it.")
        if i < len(parts) - 1 and not stat.S_ISDIR(st.st_mode):
            raise SystemExit(f"Error: {path} is not a directory.")
    return True


def _check_type(path, is_dir):
    st = os.lstat(path)
    if stat.S_ISLNK(st.st_mode):
        raise SystemExit(f"Error: {path} is a symlink; refusing to use it.")
    if is_dir and not stat.S_ISDIR(st.st_mode):
        raise SystemExit(f"Error: {path} is not a directory.")
    if not is_dir and stat.S_ISDIR(st.st_mode):
        raise SystemExit(f"Error: {path} is a directory.")


def ensure_mountpoint(root, rel, is_dir):
    """Create the mountpoint `root/rel` (a dir, or an empty 0600 file) and its
    missing parent dirs, refusing any symlink or wrong-type component. Returns
    the full path."""
    parent = ensure_home_dir(root, os.path.dirname(rel.strip("/")))
    path = os.path.join(parent, os.path.basename(rel.rstrip("/")))
    try:
        if is_dir:
            os.mkdir(path, 0o755)
        else:
            fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
            os.fchmod(fd, 0o600)
            os.close(fd)
    except FileExistsError:
        pass  # existing (or created concurrently): validated below
    _check_type(path, is_dir)
    return path
