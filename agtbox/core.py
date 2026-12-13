"""Core constants, the Bind type, env tables, and host-side path checks."""
import hashlib
import os
import re
import sys
from dataclasses import dataclass

HOME = os.environ.get("HOME")
if not HOME:
    print("Error: HOME is not set.", file=sys.stderr)
    sys.exit(1)



def normalize_arch(machine):
    """macOS reports arm64 where Linux says aarch64; anything else is unchanged."""
    return "aarch64" if machine == "arm64" else machine


def path_id(path, sep):
    """`<sanitized basename of realpath><sep><12 hex of sha256(realpath)>`."""
    real = os.path.realpath(path)
    base = re.sub(r"[^A-Za-z0-9._-]", "_", os.path.basename(real)) or "root"
    return f"{base}{sep}{hashlib.sha256(os.fsencode(real)).hexdigest()[:12]}"


ARCH = normalize_arch(os.uname().machine)
AGENT_BOX = f"{HOME}/.agent-box"
DEFAULT_HOME = f"{AGENT_BOX}/home"
# Host-only Agent Box files: never mounted into a sandbox.
# Home-relative paths stored per arch (<path>_<arch> on the host) and mounted over <path>.
PER_ARCH_PATHS = (".local/bin", ".local/lib", ".local/include", ".local/share/uv", ".cache")
STAMP = f"{HOME}/.local/lib/agent-box.stamp"
IMAGE = "agent-box"
# Skill shipped with the launcher, mounted read-only into the launched harness's
# skills dir so it sits beside (never replaces) the skills already there.
SKILL_NAME = "agent-box"
SKILL_SRC = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                         "skills", SKILL_NAME)


def ensure_agent_box():
    """Create the host-only ~/.agent-box and make it 0700 even if it existed
    (makedirs' mode is umask-dependent and leaves an existing dir alone)."""
    os.makedirs(AGENT_BOX, mode=0o700, exist_ok=True)
    os.chmod(AGENT_BOX, 0o700)
    return AGENT_BOX


def _is_ancestor_or_equal(path, target):
    """True when `path` equals `target` or is a parent of it, by path components."""
    a = os.path.normpath(path).split(os.sep)
    b = os.path.normpath(target).split(os.sep)
    a = [x for x in a if x]
    b = [x for x in b if x]
    return b[:len(a)] == a


def _refuse(path, reason):
    print(f"Error: refusing to mount {path}: {reason}", file=sys.stderr)
    sys.exit(1)


def _check_one(path, home_ok=False):
    """Refuse a path that is or contains the real home, or that is, contains or
    (unless `home_ok`: an Agent Box home may live there) is inside ~/.agent-box."""
    forms = {path, os.path.realpath(path)}
    homes = {HOME, os.path.realpath(HOME)}
    boxes = {AGENT_BOX, os.path.realpath(AGENT_BOX)}
    if any(_is_ancestor_or_equal(f, h) for f in forms for h in homes):
        _refuse(path, "it is or contains your home directory.")
    if any(_is_ancestor_or_equal(f, b) for f in forms for b in boxes):
        _refuse(path, "it is or contains Agent Box's host-only ~/.agent-box.")
    if not home_ok and any(_is_ancestor_or_equal(b, f) for f in forms for b in boxes):
        _refuse(path, "it is inside Agent Box's host-only ~/.agent-box.")


def check_mount_paths(paths):
    """Exit 1 if any path is, or contains, the real home, or is, contains or is
    inside ~/.agent-box."""
    for p in paths:
        _check_one(p)


def check_home_path(home, sandbox_name):
    """The same for an Agent Box home, which may sit inside ~/.agent-box; on
    macOS+podman it must also sit inside $HOME."""
    _check_one(home, home_ok=True)
    if sys.platform == "darwin" and sandbox_name == "podman":
        if not any(_is_ancestor_or_equal(h, home) and os.path.normpath(h) != os.path.normpath(home)
                   for h in {HOME, os.path.realpath(HOME)}):
            _refuse(home, "with podman on macOS it must be inside your home directory.")


@dataclass
class Bind:
    """A host->sandbox mount: rw unless `ro`."""
    src: str
    dst: str
    ro: bool = False


def skill_mount(skills_dir):
    """The bundled skill, read-only at <HOME>/<skills_dir>/<SKILL_NAME>."""
    return Bind(SKILL_SRC, f"{HOME}/{skills_dir}/{SKILL_NAME}", True)


# Tools find everything at their native default paths inside the home.
AGENT_ENV = [
    f"HOME={HOME}",
    f"PATH={HOME}/.local/bin:/usr/bin:/bin",
    "PIP_BREAK_SYSTEM_PACKAGES=1",
]
# Generic (non-harness) env, applied for every harness. Harness-specific vars
# (ANTHROPIC_*, OPENAI_*, OPENCODE_*, CLAUDE_CODE_*) live on the harness plugins.
ENV_FORWARD_GENERIC = [
    "TERM", "COLORTERM", "LANG", "LANGUAGE", "LC_ALL", "LC_CTYPE",
    "HTTP_PROXY", "HTTPS_PROXY", "NO_PROXY", "http_proxy", "https_proxy", "no_proxy",
]
ENV_LITERAL_GENERIC = []


def arch_names(machine):
    """The per-tool spellings of the CPU arch, keyed by the placeholder that uses
    them. A dict rather than a tuple so a future tool with a fourth spelling adds a
    key instead of renumbering every unpack site."""
    if machine == "aarch64":
        return {"narch": "arm64", "goarch": "arm64", "uvarch": "aarch64"}
    if machine == "x86_64":
        return {"narch": "x64", "goarch": "amd64", "uvarch": "x86_64"}
    print(f"Error: unsupported architecture '{machine}'.", file=sys.stderr)
    sys.exit(1)


def _kv(entry):
    key, _, val = entry.partition("=")
    return key, val


def resolve_env(extra_forward, extra_literal):
    """Resolve the env allowlist to (key, value) pairs: AGENT_ENV + generic and
    harness literals always; generic + harness forwards only when actually set on the
    host (an unset var must not shadow mounted config)."""
    pairs = [_kv(e) for e in AGENT_ENV]
    for name in [*ENV_FORWARD_GENERIC, *extra_forward]:
        if os.environ.get(name):
            pairs.append((name, os.environ[name]))
    pairs += [_kv(e) for e in [*ENV_LITERAL_GENERIC, *extra_literal]]
    return pairs


def normalize_paths(app_dir, volumes, ro_volumes):
    """Resolve app_dir and every extra volume to an absolute path."""
    app_dir = os.path.realpath(app_dir)
    # dict.fromkeys dedups while preserving order: a repeated -w/-r (same path twice)
    # is a duplicate mount destination that podman rejects with an opaque error.
    volumes = list(dict.fromkeys(os.path.realpath(v) for v in volumes))
    ro_volumes = list(dict.fromkeys(os.path.realpath(v) for v in ro_volumes))
    # A bind source must exist or the engine fails with an opaque error -- check
    # up front and fail with a clear message instead.
    for p in [app_dir, *volumes, *ro_volumes]:
        if not os.path.exists(p):
            print(f"Error: path does not exist: {p}", file=sys.stderr)
            sys.exit(1)
    # A path given as BOTH -w (rw) and -r (ro) would be a duplicate bind target and
    # bwrap would reject it. Read-write wins -- drop it from ro_volumes and warn.
    kept = []
    for ro in ro_volumes:
        if ro in volumes:
            print(f"Warning: {ro} given as both -w (rw) and -r (ro); binding read-write.", file=sys.stderr)
        else:
            kept.append(ro)
    ro_volumes = kept
    return app_dir, volumes, ro_volumes
