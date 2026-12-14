"""Filesystem detection and shared launch ownership; no host-local PID checks."""
import json
import os
import socket
import subprocess
import sys
import time
from contextlib import contextmanager


def filesystem_type(path):
    """Return the backing filesystem type on Linux, or None when detection fails
    or the host isn't Linux.

    The caller creates the directory first, including triggering automounts.
    `stat -f` follows its backing mount; resolve symlinks first.
    """
    if not sys.platform.startswith("linux"):
        return None
    command = ["stat", "-f", "-c", "%T", "--", os.path.realpath(path)]
    try:
        output = subprocess.run(command, check=True, capture_output=True,
                                text=True, timeout=5).stdout.strip().lower()
    except (OSError, subprocess.SubprocessError):
        return None
    return output if output and not output.startswith("unknown") else None


class LockHeld(Exception):
    """Another owner holds a launch lock. Callers decide whether that is fatal."""

    def __init__(self, path, details):
        super().__init__(f"{path} is held: {details}")
        self.path = path
        self.details = details


def read_owner(path, limit=4096):
    """The lock's text, for the contention message only. The lock sits in the
    agent-writable home: don't follow a symlink, block on a FIFO or read more
    than `limit` bytes."""
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    try:
        return os.read(fd, limit).decode("utf-8")
    finally:
        os.close(fd)


@contextmanager
def launch_lock(path, project):
    """An exclusive-create lock file, usable on NFSv3+ as well as local disks.

    Never guess that another host is dead. A crashed launcher leaves a lock for
    manual recovery. Keep the inode open so cleanup can recognize a replacement
    lock after somebody explicitly removes ours.
    """
    try:
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    except FileExistsError:
        try:
            owner = json.loads(read_owner(path))
            details = (f"host {owner['host']}, launcher PID {owner['pid']}, "
                       f"since {owner['started']}, project {owner['project']}")
        except (OSError, ValueError, KeyError, TypeError):
            details = "owner information unavailable"
        raise LockHeld(path, details) from None

    with os.fdopen(fd, "w") as owner:
        try:
            json.dump({"host": socket.gethostname(), "pid": os.getpid(),
                       "started": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
                       "project": project}, owner)
            owner.write("\n")
            owner.flush()
            yield
        finally:
            try:
                current = path.stat()
                held = os.fstat(owner.fileno())
                if (current.st_dev, current.st_ino) == (held.st_dev, held.st_ino):
                    path.unlink()
            except FileNotFoundError:
                pass
