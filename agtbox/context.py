from dataclasses import dataclass, field
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from agtbox.harnesses.base import Harness
    from agtbox.home import Home


@dataclass
class RunContext:
    harness: "Harness | None"   # None for `update`
    env: list                      # list[tuple[str, str]], mutable (prepare may append)
    project_dir: str | None = None
    home: "Home | None" = None
    mounts: list = field(default_factory=list)          # planned Mounts for a run, sorted
    install_mounts: list = field(default_factory=list)  # built-in + sandbox layers only
    devices: list = field(default_factory=list)         # for a run, not the install
    extra_args: list = field(default_factory=list)
