import os
import secrets
import shlex
import signal
import sys
from pathlib import Path

from agtbox import core
from agtbox.harnesses.base import Harness
from agtbox.home import ensure_home_dir
from agtbox.locking import LockHeld, filesystem_type, launch_lock

# Linux `stat -f -c %T` names of filesystems another node can write at once.
NETWORK_FSTYPES = frozenset({
    "nfs", "nfs4", "lustre", "gpfs", "cifs", "smb2", "smb3", "ceph",
    "fhgfs", "panfs", "afs",  # BeeGFS, Panasas, AFS
})
DATA_DIR = ".local/share/opencode"  # home-relative
CONFIG_DIR = ".config/opencode"     # home-relative
# Written once when missing, never updated. OpenCode accepts comments here; the
# example stays commented out (a live placeholder would list a fake model).
STARTER_CONFIG = """\
{
  "$schema": "https://opencode.ai/config.json",
  // Written once by Agent Box; edit freely, it is never overwritten.
  // To add an OpenAI-compatible server (e.g. LiteLLM), uncomment the example and
  // fill it in. Keep each key in a 0600 file and point to it with {file:...}.
  "provider": {
    // "litellm": {
    //   "npm": "@ai-sdk/openai-compatible",
    //   "name": "LiteLLM",
    //   "options": {
    //     "baseURL": "https://litellm.example.com/v1",
    //     "apiKey": "{file:~/.config/opencode/litellm.key}"
    //   },
    //   "models": {
    //     "model-name": { "name": "Model name" }
    //   }
    // }
  }
}
"""


def project_id(app_dir):
    """`<basename>-<12 hex of sha256(realpath)>`: readable, unique per path."""
    return core.path_id(app_dir, "-")


def write_starter_config(home_root):
    """Create the home's opencode.json from STARTER_CONFIG unless the name exists.
    The dir is walked without following symlinks; O_EXCL|O_NOFOLLOW never opens
    an existing file or a planted symlink."""
    try:
        directory = ensure_home_dir(home_root, CONFIG_DIR)
    except SystemExit as err:  # e.g. a symlinked ~/.config/opencode: optional, so skip
        print_status(f"Agent Box: warning: not writing a starter opencode.json ({err.code})")
        return
    try:
        fd = os.open(os.path.join(directory, "opencode.json"),
                     os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    except FileExistsError:
        return
    with os.fdopen(fd, "w") as out:
        out.write(STARTER_CONFIG)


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


def lock_held_exit(err):
    """The project-lock contention message; its wording is kept stable."""
    return SystemExit(
        "Agent Box: OpenCode is already locked by another launch.\n"
        f"Owner: {err.details}\nLock file: {err.path}\n"
        "If the original run has stopped or its node is down, remove the lock "
        "and retry:\n"
        f"  rm -- {shlex.quote(str(err.path))}")


def check_not_network(data):
    """With `opencode_db` unset, refuse a shared database on a network
    filesystem. Unknown type (detection failed, not Linux) -> no check."""
    fstype = filesystem_type(data)
    if fstype in NETWORK_FSTYPES:
        raise SystemExit(
            f"Agent Box: the OpenCode data directory {data} is on a network "
            f"filesystem ({fstype}).\n"
            "A shared OpenCode database there can be corrupted by launches on "
            "other nodes.\n"
            "Set one of these in ~/.agent-box/config.json:\n"
            '  "opencode_db": "per-project"   (one database per project; recommended)\n'
            '  "opencode_db": "shared"        (one database; only if you never run '
            "two nodes at once)")


class Opencode(Harness):
    name = "opencode"
    packages = ("@opencode/cli",)
    obsolete_packages = ("opencode-ai",)
    default_args = ("--standalone",)
    setup_args = ("service", "set", "disabled", "true")

    skills_dir = ".agents/skills"

    def run(self, sandbox, ctx):
        write_starter_config(ctx.home.root)
        # Inspect the data dir, not the project: that is where the database lives.
        # Create it first: detection on a missing path would fail (a fresh home).
        # The home is agent-writable: never follow a planted symlink out of it.
        data = Path(ensure_home_dir(ctx.home.root, DATA_DIR))
        if ctx.opencode_db == "":
            check_not_network(data)
        if ctx.opencode_db != "per-project":
            return super().run(sandbox, ctx)

        # One database and one lock per project, side by side in the data dir.
        # OpenCode does not create the database's parent directory. Validated (no
        # symlinked component), so the lock (O_EXCL: refuses any existing name,
        # symlinks included) and the .path write stay in the home.
        projects = Path(ensure_home_dir(ctx.home.root, f"{DATA_DIR}/projects"))
        pid = project_id(ctx.app_dir)
        lock = projects / f"{pid}.lock"
        # Until Sandbox.wait takes over (it forwards these to the harness), a
        # SIGTERM or terminal hangup ends the launch through the lock's cleanup
        # instead of killing the launcher and leaving the lock behind.
        def stop(signum, frame):
            raise SystemExit(128 + signum)

        previous = {s: signal.signal(s, stop) for s in (signal.SIGTERM, signal.SIGHUP)}
        try:
            with launch_lock(lock, ctx.app_dir):
                replace_file(projects, f"{pid}.path", os.path.realpath(ctx.app_dir) + "\n")
                ctx.env.append(("OPENCODE_DB", f"projects/{pid}.db"))
                print_status(f"Agent Box: OpenCode database: {projects / f'{pid}.db'}\n"
                             f"Agent Box: OpenCode launch lock: {lock}")
                sandbox.run_setup(ctx)
                # exec would leave the lock behind: wait for the sandbox instead,
                # preserving its terminal and exit status.
                code = sandbox.wait(ctx)
        except LockHeld as err:
            raise lock_held_exit(err) from None
        finally:
            for signum, handler in previous.items():
                signal.signal(signum, handler)
        raise SystemExit(code)
