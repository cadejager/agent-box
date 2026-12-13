"""Core constants, the Bind type, env tables, and host-side source setup."""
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
HOST_ONLY = (f"{AGENT_BOX}/opencode", f"{AGENT_BOX}/passwd", f"{AGENT_BOX}/group")
# Home-relative paths stored per arch (<path>_<arch> on the host) and mounted over <path>.
PER_ARCH_PATHS = (".local/bin", ".local/lib", ".local/include", ".local/share/uv", ".cache")
STAMP = f"{HOME}/.local/lib/agent-box.stamp"
AGENT_TOOLS = f"{HOME}/.local/share/agent-box/{ARCH}"
AGENT_CONFIG = f"{HOME}/.config/agent-box"
AGENT_STATE = f"{HOME}/.local/state/agent-box"
AGENT_CACHE = f"{HOME}/.cache/agent-box"
IMAGE = "agent-box"
# Skill shipped with the launcher, bound read-only into each harness's skills dir
# so it sits beside (never replaces) the skills already there.
SKILL_NAME = "agent-box"
SKILL_SRC = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                         "skills", SKILL_NAME)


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


def _check_one(path):
    forms = {path, os.path.realpath(path)}
    homes = {HOME, os.path.realpath(HOME)}
    host_only = set(HOST_ONLY) | {os.path.realpath(h) for h in HOST_ONLY}
    if any(_is_ancestor_or_equal(f, h) for f in forms for h in homes):
        _refuse(path, "it is or contains your home directory.")
    if any(_is_ancestor_or_equal(f, h) for f in forms for h in host_only):
        _refuse(path, "it is or contains Agent Box's host-only files.")


def check_mount_paths(paths):
    """Exit 1 if any path is, or contains, the real home or Agent Box's host-only files."""
    for p in paths:
        _check_one(p)


def check_home_path(home, sandbox_name):
    """Same checks for an Agent Box home; on macOS+podman it must also sit inside $HOME."""
    _check_one(home)
    if sys.platform == "darwin" and sandbox_name == "podman":
        if not any(_is_ancestor_or_equal(h, home) and os.path.normpath(h) != os.path.normpath(home)
                   for h in {HOME, os.path.realpath(HOME)}):
            _refuse(home, "with podman on macOS it must be inside your home directory.")


def skill_bind(skills_dir):
    """A read-only Bind of the bundled skill at <skills_dir>/<SKILL_NAME>."""
    return Bind(SKILL_SRC, f"{skills_dir}/{SKILL_NAME}", "ro")


def claude_binds():
    """Claude Code's config and login. Shared by every harness that can run it."""
    return [
        Bind(f"{AGENT_CONFIG}/claude", f"{HOME}/.claude"),
        Bind(f"{AGENT_CONFIG}/claude.json", f"{HOME}/.claude.json", "file"),
    ]


@dataclass
class Bind:
    """A host->sandbox mount. kind: 'dir'/'file' both emit a bind arg (file is
    seeded '{}' if absent or empty); 'ro' is a read-only bind of an existing
    host path (never created); 'seed' emits NO bind arg -- it is written inside an
    already-bound dir (see core.ensure_sources)."""
    src: str
    dst: str
    kind: str = "dir"


AGENT_ENV = [
    f"HOME={HOME}",
    f"PATH={AGENT_TOOLS}/bin:{AGENT_TOOLS}/node/bin:/usr/bin:/bin",
    f"npm_config_prefix={AGENT_TOOLS}",
    f"npm_config_cache={AGENT_CACHE}/npm",
    f"PYTHONUSERBASE={AGENT_TOOLS}",
    f"PIP_CACHE_DIR={AGENT_CACHE}/pip",
    "PIP_BREAK_SYSTEM_PACKAGES=1",
    f"UV_CACHE_DIR={AGENT_CACHE}/uv",
    f"UV_TOOL_DIR={AGENT_TOOLS}/uv/tools",
    f"UV_TOOL_BIN_DIR={AGENT_TOOLS}/bin",
    f"UV_PYTHON_INSTALL_DIR={AGENT_TOOLS}/uv/python",
    f"UV_PYTHON_BIN_DIR={AGENT_TOOLS}/bin",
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


SHARED_BINDS = [
    Bind(f"{AGENT_CONFIG}/git", f"{HOME}/.config/git"),
    Bind(f"{AGENT_CONFIG}/gh", f"{HOME}/.config/gh"),
    Bind(f"{AGENT_CONFIG}/glab", f"{HOME}/.config/glab-cli"),
    Bind(f"{AGENT_CONFIG}/ssh", f"{HOME}/.ssh"),
    Bind(f"{AGENT_CONFIG}/git/config", f"{HOME}/.config/git/config", "seed"),
]


def ensure_sources(binds):
    """Create host-side bind sources so a fresh user can launch. `binds` is the
    full merged list (shared + harness). dir/file -> create the dir; file -> seed
    '{}' if absent or empty; ro -> must already exist (else exit with a clear error); seed -> create an empty file inside its (already-created) dir.
    NB: synthetic passwd/group identity files are NOT generated here -- they are a
    bwrap-only concern, generated in Bwrap.prepare."""
    for d in (AGENT_TOOLS, f"{AGENT_CACHE}/npm", f"{AGENT_CACHE}/pip", f"{AGENT_CACHE}/uv"):
        os.makedirs(d, exist_ok=True)
    for b in binds:
        if b.kind == "dir":
            os.makedirs(b.src, exist_ok=True)
        elif b.kind == "file":
            os.makedirs(os.path.dirname(b.src), exist_ok=True)
            if not os.path.exists(b.src) or os.path.getsize(b.src) == 0:
                with open(b.src, "w") as fh:
                    fh.write("{}")
        elif b.kind == "ro":
            if not os.path.exists(b.src):
                print(f"Error: bundled read-only bind source is missing: {b.src}",
                      file=sys.stderr)
                sys.exit(1)
        elif b.kind == "seed":
            os.makedirs(os.path.dirname(b.src), exist_ok=True)
            if not os.path.exists(b.src):
                open(b.src, "w").close()
    os.chmod(f"{AGENT_CONFIG}/ssh", 0o700)  # ssh refuses group/world-accessible ~/.ssh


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
