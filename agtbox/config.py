"""The JSON config layers: built-in (config.json in the repo), host
(~/.agent-box/config.json) and project (~/.agent-box/config/<dir>_<hash>.json).
All three have the same shape; see SKELETON."""
import json
import os
from dataclasses import dataclass, field

from agtbox import core

BUILTIN_PATH = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                            "config.json")
SKELETON = {"home": "", "block": [], "mounts": {"rw": [], "ro": []}, "devices": [], "env": []}
TOP_KEYS = tuple(SKELETON)
MOUNT_KEYS = tuple(SKELETON["mounts"])


@dataclass
class ConfigFile:
    """One parsed layer. rw/ro: (dst, src) pairs; kind: builtin, host or project."""
    path: str
    home: str | None = None
    block: list = field(default_factory=list)
    rw: list = field(default_factory=list)
    ro: list = field(default_factory=list)
    devices: list = field(default_factory=list)
    env: list = field(default_factory=list)
    kind: str = "host"
    exists: bool = False


def _fail(path, msg):
    raise SystemExit(f"Error: {path}: {msg}")


def _expand(value, path, key, home_dir):
    """Absolute, `~` or `~/...`; `~` expands to home_dir."""
    if not isinstance(value, str):
        _fail(path, f"{key}: expected a path string, got {json.dumps(value)}")
    if "\0" in value:
        _fail(path, f"{key}: path contains a null byte")
    full = core.expand_tilde(value, home_dir)
    if not full.startswith("/"):
        _fail(path, f"{key}: {value!r} must be an absolute path or start with ~/")
    return core.normpath(full)


def _paths(value, path, key, home_dir):
    if not isinstance(value, list):
        _fail(path, f"{key}: expected a list of paths")
    return [_expand(v, path, key, home_dir) for v in value]


def _entries(value, path, key, home_dir):
    """`{"dst": ..., "src": ...}` mappings, as (dst, src) pairs."""
    if not isinstance(value, list):
        _fail(path, f'{key}: expected a list of {{"dst": ..., "src": ...}} entries')
    out = []
    for e in value:
        if not isinstance(e, dict) or set(e) != {"dst", "src"}:
            _fail(path, f'{key}: expected {{"dst": ..., "src": ...}}, got {json.dumps(e)}')
        out.append((_expand(e["dst"], path, f"{key}: dst", home_dir),
                    _expand(e["src"], path, f"{key}: src", home_dir)))
    return out


def _devices(value, path):
    """Values for the sandbox's own device option, kept as written."""
    if not isinstance(value, list) or not all(
            isinstance(d, str) and d and "\0" not in d for d in value):
        _fail(path, "devices: expected a list of non-empty strings without null bytes")
    return value


def _env(value, path):
    """`NAME` (pass the host's value when set) or `NAME=VALUE` (always set)."""
    if not isinstance(value, list):
        _fail(path, 'env: expected a list of "NAME" or "NAME=VALUE" strings')
    seen = set()
    for entry in value:
        if not isinstance(entry, str):
            _fail(path, f"env: expected a string, got a {type(entry).__name__}")
        name = entry.partition("=")[0]  # errors show only this: the value may be a secret
        if "\0" in entry:
            _fail(path, f"env: {name!r} contains a null byte")
        if not core.ENV_NAME.fullmatch(name):
            _fail(path, f"env: {name!r} is not a valid variable name")
        if name in core.ENV_PROTECTED or name.startswith(core.ENV_RESERVED_PREFIX):
            _fail(path, f"env: {name} is reserved for Agent Box and can't be changed")
        if name in seen:
            _fail(path, f"env: {name} is listed twice")
        seen.add(name)
    return value


def _unique_keys(pairs):
    data = {}
    for key, value in pairs:
        if key in data:
            raise ValueError(f"duplicate key {key!r}")
        data[key] = value
    return data


def _decode(text, path):
    try:
        return json.loads(text, object_pairs_hook=_unique_keys)
    except ValueError as e:
        _fail(path, f"not valid JSON ({e})")


def parse(text, path, home_dir, kind="host"):
    return validate(_decode(text, path), path, home_dir, kind)


def validate(data, path, home_dir, kind):
    if not isinstance(data, dict):
        _fail(path, "expected a JSON object")
    for k in data:
        if k not in TOP_KEYS:
            _fail(path, f"unknown key {k!r} (known: {', '.join(TOP_KEYS)})")
    c = ConfigFile(path=path, kind=kind, exists=True)
    home = data.get("home", "")
    if not isinstance(home, str):
        _fail(path, f"home: expected a path string, got {json.dumps(home)}")
    c.home = _expand(home, path, "home", home_dir) if home else None
    c.block = _paths(data.get("block", []), path, "block", home_dir)
    for b in c.block:
        if "*" in b.removesuffix("/*"):
            _fail(path, f"block: {b!r}: `*` is only allowed as a trailing /*")
    mounts = data.get("mounts", {})
    if not isinstance(mounts, dict):
        _fail(path, "mounts: expected a JSON object")
    for k in mounts:
        if k not in MOUNT_KEYS:
            _fail(path, f"mounts: unknown key {k!r} (known: {', '.join(MOUNT_KEYS)})")
    c.rw = _entries(mounts.get("rw", []), path, "mounts.rw", home_dir)
    c.ro = _entries(mounts.get("ro", []), path, "mounts.ro", home_dir)
    c.devices = _devices(data.get("devices", []), path)
    c.env = _env(data.get("env", []), path)
    return c


def to_text(data):
    return json.dumps(data, indent=2) + "\n"


def read_data(path):
    """Read the original object once, preserving spelling for config edits."""
    try:
        with open(path, encoding="utf-8") as f:
            return _decode(f.read(), path)
    except OSError as e:
        _fail(path, f"can't read it ({e.strerror})")
    except UnicodeDecodeError:
        _fail(path, "expected UTF-8")


def load(path, home_dir, kind):
    """A missing file reads as an empty layer (exists=False); nothing is created."""
    if not os.path.lexists(path):
        return ConfigFile(path=path, kind=kind)
    return validate(read_data(path), path, home_dir, kind)


def host_path(agent_box):
    return f"{agent_box}/config.json"


def project_path(project_dir, agent_box):
    return f"{agent_box}/config/{core.path_id(project_dir, '_')}.json"


def load_layers(project_dir, home_dir, agent_box):
    """(built-in, host, project). The built-in file must exist; nothing is created."""
    return (*load_base(home_dir, agent_box),
            load(project_path(project_dir, agent_box), home_dir, "project"))


def load_base(home_dir, agent_box):
    """(built-in, host). The built-in file must exist; nothing is created."""
    if not os.path.isfile(BUILTIN_PATH):
        raise SystemExit(f"Error: the built-in config {BUILTIN_PATH} is missing.")
    return load(BUILTIN_PATH, home_dir, "builtin"), load(host_path(agent_box), home_dir, "host")


def default_home(builtin, host):
    """The home base for `config`/`update`: the host's, else the built-in one, resolved."""
    return os.path.realpath(host.home or builtin.home)
