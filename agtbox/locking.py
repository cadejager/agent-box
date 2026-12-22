"""Filesystem detection and the project launch lock."""
import json
import os
import shlex
import socket
import subprocess
import sys
import time
from contextlib import contextmanager


def filesystem_type(path):
    """The filesystem type of an existing `path` on Linux; None when detection
    fails or the host isn't Linux."""
    if not sys.platform.startswith("linux"):
        return None
    command = ["stat", "-f", "-c", "%T", "--", os.path.realpath(path)]
    try:
        output = subprocess.run(command, check=True, capture_output=True,
                                text=True, timeout=5).stdout.strip().lower()
    except (OSError, subprocess.SubprocessError):
        return None
    return output if output and not output.startswith("unknown") else None


def read_owner(path, limit=4096):
    """The lock's text, for the contention message only: never follows a symlink,
    blocks on a FIFO or reads more than `limit` bytes."""
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    try:
        return os.read(fd, limit).decode("utf-8")
    finally:
        os.close(fd)


@contextmanager
def launch_lock(path, project):
    """Hold an exclusive-create lock file at `path` (a Path) for the block's
    lifetime; removed on exit unless someone replaced it. Exits with the owner's
    details if it is already held."""
    try:
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    except FileExistsError:
        try:
            owner = json.loads(read_owner(path))
            details = (f"host {owner['host']}, launcher PID {owner['pid']}, "
                       f"since {owner['started']}, project {owner['project']}")
        except (OSError, ValueError, KeyError, TypeError):
            details = "owner information unavailable"
        raise SystemExit(
            "Agent Box: this project is already locked by another launch.\n"
            f"Owner: {details}\nLock file: {path}\n"
            "If the original run has stopped or its node is down, remove the lock "
            "and retry:\n"
            f"  rm -- {shlex.quote(str(path))}") from None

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
