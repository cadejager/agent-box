"""Create mountpoints and place symlinks under a root dir without following any
symlink on the way. Host mode (owned storage): a symlink in the way is deleted,
missing folders are created 0500, a file mountpoint 0400. Rootfs mode (podman
runs this module in the container): an entry in the way is skipped instead.

Stdlib only: it also runs as `python3 -I -c` inside the container.
"""
import errno
import os
import stat
import sys

DIR_FLAGS = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW


class Skip(Exception):
    """Rootfs mode: something is in the way; leave it."""


def _mount_id(fd):
    with open(f"/proc/self/fdinfo/{fd}", encoding="ascii") as info:
        for line in info:
            if line.startswith("mnt_id:"):
                return line.split()[1]
    raise OSError("cannot identify the container root filesystem mount")


def _writable(fd, create):
    """Run `create()` in dir `fd`, adding u+w for the duration if it lacks it."""
    mode = stat.S_IMODE(os.fstat(fd).st_mode)
    if mode & 0o200:
        return create()
    os.fchmod(fd, mode | 0o200)
    try:
        return create()
    finally:
        os.fchmod(fd, mode)


def _lstat(name, fd):
    try:
        return os.stat(name, dir_fd=fd, follow_symlinks=False)
    except FileNotFoundError:
        return None


def _clear_link(name, fd, rootfs_only):
    """A symlink at `name`: skip (rootfs) or delete it (host)."""
    if rootfs_only:
        raise Skip(name)

    def unlink():
        try:
            os.unlink(name, dir_fd=fd)
        except FileNotFoundError:
            pass  # another launch removed it
    _writable(fd, unlink)


def _mkdir(name, fd):
    try:
        _writable(fd, lambda: os.mkdir(name, 0o500, dir_fd=fd))
    except FileExistsError:
        pass  # another launch made it


def _walk(root, parents, rootfs_only):
    """An fd for root/parents..., creating missing folders 0500."""
    fd = os.open(root, DIR_FLAGS)
    mount_id = _mount_id(fd) if rootfs_only else None
    try:
        for name in parents:
            st = _lstat(name, fd)
            if st is not None and stat.S_ISLNK(st.st_mode):
                _clear_link(name, fd, rootfs_only)
                st = None
            if st is None:
                _mkdir(name, fd)
            elif rootfs_only and not stat.S_ISDIR(st.st_mode):
                raise Skip(name)
            child = os.open(name, DIR_FLAGS, dir_fd=fd)
            os.close(fd)
            fd = child
            if rootfs_only and _mount_id(fd) != mount_id:
                raise Skip(name)
        return fd
    except BaseException:
        os.close(fd)
        raise


def ensure_mountpoint(root, rel, is_dir):
    """Host mode: make root/rel a folder (0500) or an empty file (0400)."""
    *parents, name = rel.split("/")
    fd = _walk(root, parents, rootfs_only=False)
    try:
        st = _lstat(name, fd)
        if st is not None and stat.S_ISLNK(st.st_mode):
            _clear_link(name, fd, rootfs_only=False)
            st = None
        if st is None:
            if is_dir:
                _mkdir(name, fd)
            else:
                def create():
                    try:
                        os.close(os.open(name, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW,
                                         0o400, dir_fd=fd))
                    except FileExistsError:
                        pass
                _writable(fd, create)
            st = _lstat(name, fd)
            if st is None:
                raise OSError(errno.ENOENT, f"{rel} disappeared while being created")
        if stat.S_ISDIR(st.st_mode) != is_dir:
            raise OSError(errno.EEXIST, f"{rel} is in the way and of the wrong type")
    finally:
        os.close(fd)


def place(root, rel, target, *, rootfs_only=False):
    """Make root/rel a symlink to `target`. Returns False if skipped (rootfs mode
    only); in host mode a non-link in the way raises OSError."""
    *parents, name = rel.split("/")
    try:
        fd = _walk(root, parents, rootfs_only)
    except Skip:
        return False
    try:
        while True:
            st = _lstat(name, fd)
            if st is None:
                try:
                    _writable(fd, lambda: os.symlink(target, name, dir_fd=fd))
                    return True
                except FileExistsError:
                    continue  # another launch made it: look again
            if stat.S_ISLNK(st.st_mode) and os.readlink(name, dir_fd=fd) == target:
                return True
            if rootfs_only:
                return False
            if not stat.S_ISLNK(st.st_mode):
                raise OSError(errno.EEXIST, f"{rel} is in the way and isn't a symlink")
            _clear_link(name, fd, rootfs_only=False)
    except Skip:
        return False
    finally:
        os.close(fd)


def bootstrap(pairs, root="/"):
    """Rootfs mode: place each (dst, target) under `root`; warn on a skip."""
    for dst, target in pairs:
        try:
            placed = place(root, dst.lstrip("/"), target, rootfs_only=True)
        except OSError as e:
            sys.exit(f"Error: cannot place symlink {dst}: {e}")
        if not placed:
            print(f"Agent Box: warning: {dst} is in the way (an image entry or a mount); "
                  f"symlink to {target} not placed", file=sys.stderr)


if __name__ == "__main__":
    count = int(sys.argv[1])
    pairs = sys.argv[2:2 + count * 2]
    bootstrap(list(zip(pairs[::2], pairs[1::2])))
    command = sys.argv[2 + count * 2:]
    os.execvp(command[0], command)
