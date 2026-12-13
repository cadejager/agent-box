import json
import os
import secrets
import shlex
import sys
from pathlib import Path

from agtbox.harnesses.base import Harness
from agtbox.home import ensure_home_dir
from agtbox.locking import LockHeld, filesystem_type, launch_lock
from agtbox.opencode_store import (ensure_master_dir, master_lock_path,
                                   merge_credentials, parse_credentials,
                                   project_id, read_master, write_master)
from agtbox.sandboxes.base import SignalGuard

# Linux `stat -f -c %T` names, plus macOS `/sbin/mount` names.
NETWORK_FSTYPES = frozenset({
    "nfs", "nfs4", "lustre", "gpfs", "cifs", "smb2", "smb3", "smbfs", "ceph",
    "afpfs", "webdav",
})
# Host-only test hook: 1 forces the network path, 0 the local one.
NETFS_OVERRIDE = "AGTBOX_OPENCODE_NETFS"
CREDENTIAL_TIMEOUT = 60
DATA_DIR = ".local/share/opencode"  # home-relative


def replace_file(directory, name, text):
    """Write `directory/name` via a fresh temp file + rename. `directory` is in the
    agent-writable home (validated, not a symlink): O_EXCL|O_NOFOLLOW never opens
    a planted file or symlink, and the rename replaces a planted `name` itself."""
    tmp = os.path.join(directory, f".{name}.{secrets.token_hex(8)}.tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o644)
    try:
        with os.fdopen(fd, "w") as out:
            out.write(text)
        os.replace(tmp, os.path.join(directory, name))
    except BaseException:
        try:
            os.unlink(tmp)
        except FileNotFoundError:
            pass
        raise


def print_status(message):
    """Best-effort stderr output: after a terminal hangup a write can fail (EIO)."""
    try:
        print(message, file=sys.stderr, flush=True)
    except OSError:
        pass


def warn(message):
    print_status(f"Agent Box: warning: {message}")


def lock_held_exit(err):
    """The project-lock contention message; its wording is kept stable."""
    return SystemExit(
        "Agent Box: OpenCode is already locked by another launch.\n"
        f"Owner: {err.details}\nLock file: {err.path}\n"
        "If the original run has stopped or its node is down, remove the lock "
        "and retry:\n"
        f"  rm -- {shlex.quote(str(err.path))}")


def uses_network_path(data):
    """Per-project databases on network storage (or when detection fails)."""
    override = os.environ.get(NETFS_OVERRIDE)
    if override in ("0", "1"):
        return override == "1"
    if override is not None:
        warn(f"{NETFS_OVERRIDE}={override!r} is not 0 or 1; detecting the "
             "filesystem type instead.")
    fstype = filesystem_type(data)
    if fstype is None:
        print_status(f"Agent Box: cannot determine filesystem type for {data}; "
                     "using per-project OpenCode databases.")
        return True
    return fstype in NETWORK_FSTYPES


class Opencode(Harness):
    name = "opencode"
    packages = ("@opencode/cli",)
    obsolete_packages = ("opencode-ai",)
    default_args = ("--standalone",)
    setup_args = ("service", "set", "disabled", "true")

    skills_dir = ".agents/skills"

    def run(self, sandbox, ctx):
        # Inspect the data dir, not the project: that is where the database lives.
        # Create it first: detection on a missing path would fail (a fresh home).
        # The home is agent-writable: never follow a planted symlink out of it.
        data = Path(ensure_home_dir(ctx.home.root, DATA_DIR))
        if not uses_network_path(data):
            return super().run(sandbox, ctx)

        # One database and one lock per project, side by side in the data dir.
        # OpenCode does not create the database's parent directory.
        # Validated (no symlinked component), so the lock (O_EXCL: refuses any
        # existing name, symlinks included) and the unlinks of names inside it
        # (unlink never follows the final component) stay in the home.
        projects = Path(ensure_home_dir(ctx.home.root, f"{DATA_DIR}/projects"))
        pid = project_id(ctx.app_dir)
        lock = projects / f"{pid}.lock"
        try:
            with SignalGuard() as guard, launch_lock(lock, ctx.app_dir):
                code = self._locked_run(sandbox, ctx, projects, pid, guard)
        except LockHeld as err:
            raise lock_held_exit(err) from None
        raise SystemExit(code)

    def _locked_run(self, sandbox, ctx, projects, pid, guard):
        db = projects / f"{pid}.db"
        replace_file(projects, f"{pid}.path", os.path.realpath(ctx.app_dir) + "\n")
        is_new = not db.exists()  # before any command runs: `auth export` creates it
        ctx.env.append(("OPENCODE_DB", f"projects/{pid}.db"))
        print_status(f"Agent Box: OpenCode database: {db}\n"
                     f"Agent Box: OpenCode launch lock: {projects / f'{pid}.lock'}")
        sandbox.run_setup(ctx)
        if is_new:
            self._seed(sandbox, ctx, db, guard)
        # exec would discard the host-side cleanup. Wait for the sandbox instead,
        # preserving its terminal and exit status.
        code = sandbox.wait(ctx, guard=guard)
        if db.exists():  # absent if OpenCode failed before creating it
            self._push_back(sandbox, ctx, guard)
        return code

    def _seed(self, sandbox, ctx, db, guard):
        """Give a brand-new project database the master credentials."""
        try:
            credentials = read_master(ctx.home.id)
        except (OSError, ValueError) as err:
            warn(f"cannot read OpenCode master credentials ({err}); starting "
                 "without them.")
            return
        if not credentials:
            return
        try:
            code, _ = sandbox.capture(ctx, [self.bin, "auth", "import", "--standalone"],
                                      stdin=json.dumps(credentials),
                                      timeout=CREDENTIAL_TIMEOUT, guard=guard)
            failure = f"exit {code}" if code != 0 else None
        except OSError as err:
            failure = str(err)
        if failure:
            warn(f"`opencode auth import` failed ({failure}); this project starts "
                 "without saved credentials; log in here once to fix it.")
            # The harness has not run and the lock is held: these files can only
            # hold what the failed import just created. The harness then creates a
            # fresh database, so this project is not seeded again later.
            for suffix in ("", "-wal", "-shm"):
                Path(f"{db}{suffix}").unlink(missing_ok=True)

    def _push_back(self, sandbox, ctx, guard):
        """Fold this project's credentials into the master."""
        try:
            code, out = sandbox.capture(ctx, [self.bin, "auth", "export", "--standalone"],
                                        timeout=CREDENTIAL_TIMEOUT, guard=guard)
        except OSError as err:
            warn(f"`opencode auth export` failed ({err}); this session's "
                 "credentials were not saved for new projects.")
            return
        if code != 0:
            warn(f"`opencode auth export` failed (exit {code}); this session's "
                 "credentials were not saved for new projects.")
            return
        try:
            exported = parse_credentials(out)
        except ValueError as err:
            warn(f"`opencode auth export` printed unexpected output ({err}); this "
                 "session's credentials were not saved for new projects.")
            return
        if not exported:
            return
        try:
            home_id = ctx.home.id
            ensure_master_dir(home_id)
            with launch_lock(master_lock_path(home_id), ctx.app_dir):
                write_master(home_id, merge_credentials(read_master(home_id) or [], exported))
        except LockHeld as err:
            warn("OpenCode master credentials are locked by another launch; this "
                 "session's credential changes were not saved to them.\n"
                 f"Owner: {err.details}\n"
                 "If that launch has stopped or its node is down, remove the lock:\n"
                 f"  rm -- {shlex.quote(str(err.path))}")
        except (OSError, ValueError) as err:
            warn(f"cannot update OpenCode master credentials ({err}); they were "
                 "left unchanged.")
