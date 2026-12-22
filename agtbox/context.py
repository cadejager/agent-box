from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Optional

if TYPE_CHECKING:
    from agtbox.harnesses.base import Harness
    from agtbox.home import Home


@dataclass
class RunContext:
    harness: "Optional[Harness]"   # None for `update`
    env: list                      # list[tuple[str, str]], mutable (prepare may append)
    project_dir: Optional[str] = None
    home: "Optional[Home]" = None
    mounts: list = field(default_factory=list)          # planned Mounts for a run, sorted
    install_mounts: list = field(default_factory=list)  # built-in + sandbox layers only
    extra_args: list = field(default_factory=list)
