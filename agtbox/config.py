"""The JSON config layers: built-in (config.json in the repo), host
(~/.agent-box/config.json) and project (~/.agent-box/config/<dir>_<hash>.json).
All three have the same shape; see SKELETON."""
import json
import os
import tempfile
from dataclasses import dataclass, field
from typing import Optional

from agtbox import core
from agtbox.home import ensure_private_tree

BUILTIN_PATH = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                            "config.json")
SKELETON = {"home": "", "block": [], "mounts": {"rw": [], "ro": [], "hide": []}, "env": []}
TOP_KEYS = ("home", "block", "mounts", "env")
MOUNT_KEYS = ("rw", "ro", "hide")


@dataclass
class ConfigFile:
    path: str
    home: Optional[str] = None
    block: list = field(default_factory=list)
    rw: list = field(default_factory=list)
    ro: list = field(default_factory=list)
    hide: list = field(default_factory=list)
    env: list = field(default_factory=list)


def _fail(path, msg):
    raise SystemExit(f"Error: {path}: {msg}")


def _expand(value, path, key, home_dir):
    """Absolute, `~` or `~/...` only; `~` expands to home_dir."""
    if not isinstance(value, str):
        _fail(path, f"{key}: expected a path string, got {json.dumps(value)}")
    if value == "~":
        return home_dir
    if value.startswith("~/"):
        return home_dir.rstrip("/") + value[1:]
    if not value.startswith("/"):
        _fail(path, f"{key}: {value!r} must be an absolute path or start with ~/")
    return value


def _paths(value, path, key, home_dir):
    if not isinstance(value, list):
        _fail(path, f"{key}: expected a list of paths")
    return [_expand(v, path, key, home_dir) for v in value]


def _env(value, path):
    """`NAME` (pass the host's value when set) or `NAME=VALUE` (always set)."""
    if not isinstance(value, list):
        _fail(path, 'env: expected a list of "NAME" or "NAME=VALUE" strings')
    seen = set()
    for entry in value:
        if not isinstance(entry, str):
            _fail(path, f"env: expected a string, got {json.dumps(entry)}")
        if "\0" in entry:  # exec would fail with a traceback, not this message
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


def parse(text, path, home_dir):
    try:
        data = json.loads(text)
    except ValueError as e:
        _fail(path, f"not valid JSON ({e})")
    if not isinstance(data, dict):
        _fail(path, "expected a JSON object")
    for k in data:
        if k not in TOP_KEYS:
            _fail(path, f"unknown key {k!r} (known: {', '.join(TOP_KEYS)})")
    c = ConfigFile(path=path)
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
    for k in MOUNT_KEYS:
        setattr(c, k, _paths(mounts.get(k, []), path, f"mounts.{k}", home_dir))
    c.env = _env(data.get("env", []), path)
    return c


def _write_skeleton(path):
    """Create `path` as the skeleton, never visible half-written: write a temp
    file, then hard-link it into place (fails if the name exists, so a
    concurrent launch that got there first wins)."""
    fd, tmp = tempfile.mkstemp(dir=os.path.dirname(path), prefix=".skeleton-")
    try:
        with os.fdopen(fd, "w") as f:
            f.write(json.dumps(SKELETON, indent=2) + "\n")
        try:
            os.link(tmp, path)
        except FileExistsError:
            pass
    finally:
        os.unlink(tmp)


def load(path, home_dir, create):
    if not os.path.lexists(path):
        if not create:
            return ConfigFile(path=path)
        _write_skeleton(path)
    try:
        with open(path) as f:
            text = f.read()
    except OSError as e:
        _fail(path, f"can't read it ({e.strerror})")
    return parse(text, path, home_dir)


def project_path(app_dir, agent_box):
    return f"{agent_box}/config/{core.path_id(app_dir, '_')}.json"


def load_layers(app_dir, home_dir, agent_box, create):
    """(built-in, host, project). The built-in file must exist; host and project
    files are created as skeletons when `create`."""
    if not os.path.isfile(BUILTIN_PATH):
        raise SystemExit(f"Error: the built-in config {BUILTIN_PATH} is missing.")
    builtin = load(BUILTIN_PATH, home_dir, create=False)
    if create:
        ensure_private_tree(agent_box, ["config"])
    host = load(f"{agent_box}/config.json", home_dir, create)
    project = load(project_path(app_dir, agent_box), home_dir, create)
    return builtin, host, project


def resolve_home(files, cli_home):
    """Pass 1: -H, else the highest layer that sets `home`."""
    home = cli_home
    if home is None:
        for f in files:
            if f.home is not None:
                home = f.home
    return os.path.realpath(home)
