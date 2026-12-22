import os
import signal
import sys
from pathlib import Path

from agtbox import core
from agtbox.harnesses.base import Harness
from agtbox.home import ensure_home_dir
from agtbox.locking import filesystem_type, launch_lock

# GNU `stat -f -c %T` names of filesystems another node can write at once.
NETWORK_FSTYPES = frozenset({
    "nfs", "lustre", "gpfs", "cifs", "smb2", "smb3", "ceph", "fuse",
    "fhgfs", "panfs", "afs", "k-afs", "snfs",  # BeeGFS, Panasas, AFS, kAFS, StorNext
})
DATA_DIR = ".local/share/opencode"  # home-relative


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
        data = Path(ensure_home_dir(ctx.home.root, DATA_DIR))
        if filesystem_type(data) not in NETWORK_FSTYPES:
            return super().run(sandbox, ctx)

        projects = Path(ensure_home_dir(ctx.home.root, f"{DATA_DIR}/projects"))
        pid = core.path_id(ctx.project_dir, "-")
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
