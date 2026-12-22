import os
import signal
import sys
from pathlib import Path

from agtbox import core, mounts, paths
from agtbox.harnesses.base import Harness
from agtbox.locking import filesystem_type, launch_lock

# GNU `stat -f -c %T` names of filesystems another node can write at once.
NETWORK_FSTYPES = frozenset({
    "nfs", "lustre", "gpfs", "cifs", "smb2", "smb3", "ceph", "fuse",
    "fhgfs", "panfs", "afs", "k-afs", "snfs",  # BeeGFS, Panasas, AFS, kAFS, StorNext
})
DATA_DIR = ".local/share/opencode"  # home-relative


def storage_dir(ctx, dst):
    """Locate a directory through the final bind table, including nested binds."""
    bind = mounts.nearest(ctx.mounts, dst)
    if bind is None or bind.kind != "rw":
        raise SystemExit(f"Error: OpenCode needs a writable directory at {dst}.")
    if bind.src != ctx.home.root or bind.dst != ctx.home.sandbox_home:
        for name, value in ctx.env:
            if name in ("XDG_DATA_HOME", "OPENCODE_DB") and value:
                raise SystemExit(f"Error: remove {name} when mapping OpenCode data. "
                                 "Map the directory to ~/.local/share/opencode instead.")
        # Setup and install may have changed an agent-writable source since planning.
        if not paths.walk("/", bind.src, "OpenCode data") or not os.path.isdir(bind.src):
            raise SystemExit(f"Error: OpenCode needs a directory at {bind.src}.")
    return Path(paths.ensure_home_dir(bind.src, os.path.relpath(dst, bind.dst)))


def check_database(ctx, dst, directory, name):
    """The database and SQLite sidecars must stay together in the selected bind."""
    names = {name + suffix for suffix in (".db", ".db-wal", ".db-shm", ".db-journal",
                                         ".lock", ".path")}
    for entry in ctx.mounts:
        parent, leaf = os.path.split(entry.dst)
        if parent == dst and leaf in names:
            raise SystemExit(f"Error: map {dst} as a directory instead of {entry.dst}.")
    for leaf in names:
        if leaf.endswith((".lock", ".path")):
            continue  # launch_lock and replace_file handle these without following links
        paths.walk(directory, leaf, "OpenCode database")


def print_status(message):
    """Best-effort stderr output: after a terminal hangup a write can fail (EIO)."""
    try:
        print(message, file=sys.stderr, flush=True)
    except OSError:
        pass


class Opencode(Harness):
    name = "opencode"
    packages = ("@opencode/cli",)
    default_args = ("--standalone",)
    setup_args = ("service", "set", "disabled", "true")
    skills_dir = ".agents/skills"

    def run(self, sandbox, ctx):
        """The shared database, unless the data dir is on a network filesystem:
        then a per-project database, with a lock held until OpenCode exits."""
        dst = os.path.join(ctx.home.sandbox_home, DATA_DIR)
        data = storage_dir(ctx, dst)
        if filesystem_type(data) not in NETWORK_FSTYPES:
            check_database(ctx, dst, data, "opencode")
            return super().run(sandbox, ctx)

        projects_dst = f"{dst}/projects"
        projects = storage_dir(ctx, projects_dst)
        pid = core.path_id(ctx.project_dir, "-")
        check_database(ctx, projects_dst, projects, pid)
        lock = projects / f"{pid}.lock"

        def stop(signum, frame):  # before Sandbox.wait forwards signals: release the lock
            raise SystemExit(128 + signum)

        previous = {s: signal.signal(s, stop) for s in (signal.SIGTERM, signal.SIGHUP)}
        try:
            with launch_lock(lock, ctx.project_dir):
                core.replace_file(projects, f"{pid}.path", os.path.realpath(ctx.project_dir) + "\n")
                ctx.env[:] = [(k, v) for k, v in ctx.env if k != "OPENCODE_DB"]
                ctx.env.append(("OPENCODE_DB", f"projects/{pid}.db"))
                print_status(f"Agent Box: OpenCode database: {projects / f'{pid}.db'}\n"
                             f"Agent Box: OpenCode launch lock: {lock}")
                sandbox.run_setup(ctx)
                code = sandbox.wait(ctx)
        finally:
            for signum, handler in previous.items():
                signal.signal(signum, handler)
        raise SystemExit(code)
