"""The mount planner: one list of entries from every layer, checked against the
block list, resolved (hides, layer precedence, missing paths) and sorted parent
before child. Sandboxes only render the result."""
import os
from dataclasses import dataclass
from typing import Optional

BUILTIN, SANDBOX, HOST, PROJECT_DIR, PROJECT, USER, SKILL = range(1, 8)
LAYER_NAMES = {BUILTIN: "built-in", SANDBOX: "sandbox", HOST: "host",
               PROJECT_DIR: "project dir", PROJECT: "project", USER: "user", SKILL: "skill"}


@dataclass(frozen=True)
class Mount:
    """One mount. kind: rw, ro, hide (planned into a ro bind of a placeholder,
    hidden=True), dev, proc. origin: the config file or flag it came from."""
    dst: str
    kind: str
    src: Optional[str] = None
    layer: int = BUILTIN
    origin: str = ""
    optional: bool = False
    hidden: bool = False


@dataclass(frozen=True)
class Block:
    path: str
    subtree: bool
    origin: str


def is_within(path, parent):
    """`path` is strictly below `parent`, compared by components."""
    path, parent = os.path.normpath(path), os.path.normpath(parent)
    if path == parent:
        return False
    return path.startswith(parent.rstrip("/") + "/")


def blocks_from(files):
    out = []
    for f in files:
        for b in f.block:
            if b.endswith("/*"):
                out.append(Block(b[:-2] or "/", True, f.path))
            else:
                out.append(Block(b, False, f.path))
    return out


def _forms(path):
    return {os.path.normpath(path), os.path.realpath(path)}


def _refuses(block, path):
    for r in _forms(path):
        for b in _forms(block.path):
            if r == b or is_within(b, r) or (block.subtree and is_within(r, b)):
                return True
    return False


def check_blocks(requests, blocks):
    """Refuse every (path, origin) that is, contains, or (for a /* block) is
    inside a blocked path."""
    errors = []
    for path, origin in requests:
        for b in blocks:
            if _refuses(b, path):
                errors.append(f"refusing to mount {path} ({origin}): it is or contains "
                              f"blocked {b.path}{'/*' if b.subtree else ''} ({b.origin})")
                break
    if errors:
        raise SystemExit("\n".join(f"Error: {e}" for e in errors))
