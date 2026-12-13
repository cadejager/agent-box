from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Optional

if TYPE_CHECKING:
    from agtbox.core import Bind
    from agtbox.harnesses.base import Harness
    from agtbox.home import Home


@dataclass
class RunContext:
    harness: "Harness"
    env: list                      # list[tuple[str, str]], mutable (prepare may append)
    app_dir: str
    home: "Optional[Home]" = None
    arch_binds: list = field(default_factory=list)   # per-arch Binds, global + harness
    skill: "Optional[Bind]" = None                     # the bundled skill, if any
    volumes: list = field(default_factory=list)
    ro_volumes: list = field(default_factory=list)
    extra_args: list = field(default_factory=list)
