"""Core constants, env tables, and host-side helpers."""
import hashlib
import os
import re
import stat
import sys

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


HIDDEN_DIR = f"{AGENT_BOX}/hidden-dir"     # mounted ro over a hidden dir
HIDDEN_FILE = f"{AGENT_BOX}/hidden-file"   # mounted ro over a hidden file


def ensure_placeholders():
    """Create the hide placeholders if missing and force them to mode 0000:
    under bwrap a hidden path then denies every access; podman's container root
    bypasses the mode and sees them empty (and read-only)."""
    try:
        os.mkdir(HIDDEN_DIR, 0)
    except FileExistsError:
        pass
    try:
        os.close(os.open(HIDDEN_FILE, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0))
    except FileExistsError:
        pass
    for path, want_dir in ((HIDDEN_DIR, True), (HIDDEN_FILE, False)):
        st = os.lstat(path)
        if stat.S_ISLNK(st.st_mode):
            raise SystemExit(f"Error: {path} is a symlink; refusing to use it.")
        if stat.S_ISDIR(st.st_mode) != want_dir or not (want_dir or stat.S_ISREG(st.st_mode)):
            raise SystemExit(f"Error: {path} is not a {'directory' if want_dir else 'file'}.")
        if st.st_uid != os.getuid():
            raise SystemExit(f"Error: {path} is owned by another user.")
        os.chmod(path, 0)


def skill_mount(skills_dir):
    """The bundled skill, read-only at <HOME>/<skills_dir>/<SKILL_NAME>, on top of
    every other layer so it always makes it in."""
    from agtbox.mounts import SKILL, Mount
    return Mount(f"{HOME}/{skills_dir}/{SKILL_NAME}", "ro", SKILL_SRC, SKILL, "skill")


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
# Set by Agent Box itself (AGENT_ENV, OpenCode's per-project database, podman's
# TZ): a config `env` entry may not name them.
ENV_PROTECTED = frozenset({"HOME", "PATH", "PIP_BREAK_SYSTEM_PACKAGES", "OPENCODE_DB", "TZ"})
ENV_NAME = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")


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
