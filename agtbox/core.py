"""Core constants, env tables, and host-side helpers."""
import hashlib
import os
import re
import secrets
import sys

HOME = os.environ.get("HOME")
if not HOME:
    print("Error: HOME is not set.", file=sys.stderr)
    sys.exit(1)


def normalize_arch(machine):
    """macOS reports arm64 where Linux says aarch64; anything else is unchanged."""
    return "aarch64" if machine == "arm64" else machine


def normpath(path):
    """os.path.normpath, with a leading // collapsed to / as well."""
    path = os.path.normpath(path)
    return "/" + path.lstrip("/") if path.startswith("//") else path


def tilde(path, home_dir):
    """`path` as `~` or `~/...` when it is `home_dir` or under it."""
    if path == home_dir:
        return "~"
    prefix = home_dir.rstrip("/") + "/"
    return "~/" + path[len(prefix):] if path.startswith(prefix) else path


def expand_tilde(path, home_dir):
    """`~` or `~/...` as a path under `home_dir`; anything else is unchanged."""
    if path == "~":
        return home_dir
    return home_dir.rstrip("/") + path[1:] if path.startswith("~/") else path


def refuse(errors):
    """Exit listing every error; does nothing when there are none."""
    if errors:
        raise SystemExit("\n".join(f"Error: {e}" for e in errors))


def path_id(path, sep):
    """`<sanitized basename of realpath><sep><12 hex of sha256(realpath)>`."""
    real = os.path.realpath(path)
    base = re.sub(r"[^A-Za-z0-9._-]", "_", os.path.basename(real)) or "root"
    return f"{base}{sep}{hashlib.sha256(os.fsencode(real)).hexdigest()[:12]}"


ARCH = normalize_arch(os.uname().machine)
AGENT_BOX = f"{HOME}/.agent-box"
DEFAULT_HOME = f"{AGENT_BOX}/home"
STAMP = f"{HOME}/.local/lib/agent-box.stamp"  # sandbox path: in the home
IMAGE = "agent-box"
# The bundled skill, mounted read-only into the launched harness's skills dir.
SKILL_NAME = "agent-box"
SKILL_SRC = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                         "skills", SKILL_NAME)


def ensure_agent_box():
    """Create the host-only ~/.agent-box and make it 0700 even if it existed."""
    os.makedirs(AGENT_BOX, mode=0o700, exist_ok=True)
    os.chmod(AGENT_BOX, 0o700)
    return AGENT_BOX


def replace_file(directory, name, text, mode=0o644):
    """Write `directory/name` via a fresh temp file + rename: readers see the old
    or the new file, never a partial one. O_EXCL|O_NOFOLLOW never opens a planted
    file or symlink, and the rename replaces a planted `name` itself."""
    tmp = os.path.join(directory, f".{name}.{secrets.token_hex(8)}.tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, mode)
    try:
        os.fchmod(fd, mode)  # defeat umask
        with os.fdopen(fd, "w") as out:
            out.write(text)
        os.replace(tmp, os.path.join(directory, name))
    except BaseException:
        try:
            os.unlink(tmp)
        except FileNotFoundError:
            pass
        raise


AGENT_ENV = [
    f"HOME={HOME}",
    f"PATH={HOME}/.local/bin:/usr/bin:/bin",
    "PIP_BREAK_SYSTEM_PACKAGES=1",
]
# Names a config `env` entry may not set: AGENT_ENV's and npm's global prefix.
ENV_PROTECTED = frozenset({"HOME", "PATH", "PIP_BREAK_SYSTEM_PACKAGES",
                           "npm_config_prefix", "NPM_CONFIG_PREFIX"})
ENV_RESERVED_PREFIX = "AGT_"  # the install's own inputs (install.agt_env)
ENV_NAME = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")


def arch_names(machine):
    """The per-tool spellings of the CPU arch, keyed by the placeholder that uses
    them."""
    if machine == "aarch64":
        return {"narch": "arm64", "goarch": "arm64", "uvarch": "aarch64"}
    if machine == "x86_64":
        return {"narch": "x64", "goarch": "amd64", "uvarch": "x86_64"}
    print(f"Error: unsupported architecture '{machine}'.", file=sys.stderr)
    sys.exit(1)


def _kv(entry):
    key, _, val = entry.partition("=")
    return key, val


def project_dir(path):
    """The project dir: `path`, else the current directory, resolved."""
    try:
        return os.path.realpath(path or os.getcwd())
    except FileNotFoundError:
        raise SystemExit("Error: the current directory no longer exists.") from None


def resolve_env(files):
    """The env as (key, value) pairs: AGENT_ENV, then the config files' `env`
    entries (lowest file first; for one name the highest entry wins).
    `NAME=VALUE` is always set; a bare `NAME` only when set and non-empty on the host."""
    entries = {}
    for entry in (e for f in files for e in f.env):
        entries[entry.partition("=")[0]] = entry
    pairs = [_kv(e) for e in AGENT_ENV]
    for name, entry in entries.items():
        if "=" in entry:
            pairs.append(_kv(entry))
        elif os.environ.get(name):
            pairs.append((name, os.environ[name]))
    return pairs
