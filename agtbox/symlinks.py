"""Place symlinks without following destination parents or replacing entries.

Podman also runs this module in the container to place links in its rootfs.
"""
import os
import sys


def _mount_id(fd):
    with open(f"/proc/self/fdinfo/{fd}", encoding="ascii") as info:
        for line in info:
            if line.startswith("mnt_id:"):
                return line.split()[1]
    raise OSError("cannot identify the container root filesystem mount")


def place(root, relative_path, target, *, rootfs_only=False):
    """Place a link with a normalized path relative to root, or reuse an identical link."""
    flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
    fd = os.open(root, flags)
    try:
        mount_id = _mount_id(fd) if rootfs_only else None
        *parents, name = relative_path.split("/")
        for parent in parents:
            try:
                child = os.open(parent, flags, dir_fd=fd)
            except FileNotFoundError:
                try:
                    os.mkdir(parent, dir_fd=fd)
                except FileExistsError:
                    pass  # another launch may have made it
                child = os.open(parent, flags, dir_fd=fd)
            os.close(fd)
            fd = child
            if rootfs_only and _mount_id(fd) != mount_id:
                raise OSError("destination is inside a container mount")
        try:
            os.symlink(target, name, dir_fd=fd)
        except FileExistsError:
            if os.readlink(name, dir_fd=fd) != target:
                raise
    finally:
        os.close(fd)


if __name__ == "__main__":
    count = int(sys.argv[1])
    pairs = sys.argv[2:2 + count * 2]
    for dst, target in zip(pairs[::2], pairs[1::2]):
        try:
            place("/", dst.lstrip("/"), target, rootfs_only=True)
        except OSError as e:
            sys.exit(f"Error: cannot place symlink {dst}: {e}")
    command = sys.argv[2 + count * 2:]
    os.execvp(command[0], command)
