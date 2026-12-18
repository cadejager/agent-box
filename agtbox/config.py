"""The JSON config layers: built-in (config.json in the repo), host
(~/.agent-box/config.json) and project (~/.agent-box/config/<dir>_<hash>.json).
All three have the same shape; see SKELETON."""
import json
import os
import tempfile
from dataclasses import dataclass, field
from typing import Optional

from agtbox import core

BUILTIN_PATH = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                            "config.json")
SKELETON = {"home": "", "block": [], "mounts": {"rw": [], "ro": [], "hide": []}, "env": []}
TOP_KEYS = tuple(SKELETON)
MOUNT_KEYS = tuple(SKELETON["mounts"])


@dataclass
class ConfigFile:
    """One parsed layer. rw/ro: (dst, src) pairs; kind: builtin, host or project."""
    path: str
    home: Optional[str] = None
    block: list = field(default_factory=list)
    rw: list = field(default_factory=list)
    ro: list = field(default_factory=list)
    hide: list = field(default_factory=list)
    env: list = field(default_factory=list)
    kind: str = "host"
    exists: bool = False


def _fail(path, msg):
    raise SystemExit(f"Error: {path}: {msg}")


def _expand(value, path, key, home_dir, tilde=True):
    """Absolute, or (when `tilde`) `~` or `~/...`, which expand to home_dir."""
    if not isinstance(value, str):
        _fail(path, f"{key}: expected a path string, got {json.dumps(value)}")
    if tilde and value == "~":
        return home_dir
    if tilde and value.startswith("~/"):
        return core.normpath(home_dir.rstrip("/") + value[1:])
    if not value.startswith("/"):
        if tilde:
            _fail(path, f"{key}: {value!r} must be an absolute path or start with ~/")
        _fail(path, f"{key}: {value!r} must be an absolute path")
    return core.normpath(value)


def _paths(value, path, key, home_dir, tilde=True):
    if not isinstance(value, list):
        _fail(path, f"{key}: expected a list of paths")
    return [_expand(v, path, key, home_dir, tilde) for v in value]


def _entries(value, path, key, home_dir, tilde_src):
    """`{"dst": ..., "src": ...}` mappings, as (dst, src) pairs."""
    if not isinstance(value, list):
        _fail(path, f'{key}: expected a list of {{"dst": ..., "src": ...}} entries')
    out = []
    for e in value:
        if isinstance(e, str):
            _fail(path, f'{key}: {json.dumps(e)} is an old-format entry; entries are now '
                        f'{{"dst": ..., "src": ...}}. Edit or remove {path}, then run agtbox.py config.')
        if not isinstance(e, dict) or set(e) != {"dst", "src"}:
            _fail(path, f'{key}: expected {{"dst": ..., "src": ...}}, got {json.dumps(e)}')
        out.append((_expand(e["dst"], path, f"{key}: dst", home_dir),
                    _expand(e["src"], path, f"{key}: src", home_dir, tilde_src)))
    return out


def _env(value, path):
    """`NAME` (pass the host's value when set) or `NAME=VALUE` (always set)."""
    if not isinstance(value, list):
        _fail(path, 'env: expected a list of "NAME" or "NAME=VALUE" strings')
    seen = set()
    for entry in value:
        if not isinstance(entry, str):
            _fail(path, f"env: expected a string, got {json.dumps(entry)}")
        if "\0" in entry:
            _fail(path, f"env: {entry!r} contains a null byte")
        name = entry.partition("=")[0]
        if not core.ENV_NAME.fullmatch(name):
            _fail(path, f"env: {entry!r}: {name!r} is not a valid variable name")
        if name in core.ENV_PROTECTED or name.startswith(core.ENV_RESERVED_PREFIX):
            _fail(path, f"env: {name} is reserved for Agent Box and can't be changed")
        if name in seen:
            _fail(path, f"env: {name} is listed twice")
        seen.add(name)
    return value


def parse(text, path, home_dir, kind="host"):
    try:
        data = json.loads(text)
    except ValueError as e:
        _fail(path, f"not valid JSON ({e})")
    if not isinstance(data, dict):
        _fail(path, "expected a JSON object")
    for k in data:
        if k not in TOP_KEYS:
            _fail(path, f"unknown key {k!r} (known: {', '.join(TOP_KEYS)})")
    c = ConfigFile(path=path, kind=kind, exists=True)
    builtin = kind == "builtin"
    home = data.get("home", "")
    if not isinstance(home, str):
        _fail(path, f"home: expected a path string, got {json.dumps(home)}")
    c.home = _expand(home, path, "home", home_dir, kind != "project") if home else None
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
    c.rw = _entries(mounts.get("rw", []), path, "mounts.rw", home_dir, builtin)
    c.ro = _entries(mounts.get("ro", []), path, "mounts.ro", home_dir, builtin)
    c.hide = _paths(mounts.get("hide", []), path, "mounts.hide", home_dir, builtin)
    c.env = _env(data.get("env", []), path)
    return c


def to_text(data):
    return json.dumps(data, indent=2) + "\n"


def write_new(path, data):
    """Create `path` (mode 0600) holding `data`, never visible half-written: a
    temp file hard-linked into place. FileExistsError if `path` exists."""
    fd, tmp = tempfile.mkstemp(dir=os.path.dirname(path), prefix=".new-")
    try:
        with os.fdopen(fd, "w") as f:
            f.write(to_text(data))
        os.link(tmp, path)
    finally:
        os.unlink(tmp)


def load(path, home_dir, kind):
    """A missing file reads as an empty layer (exists=False); nothing is created."""
    if not os.path.lexists(path):
        return ConfigFile(path=path, kind=kind)
    try:
        with open(path) as f:
            text = f.read()
    except OSError as e:
        _fail(path, f"can't read it ({e.strerror})")
    return parse(text, path, home_dir, kind)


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
