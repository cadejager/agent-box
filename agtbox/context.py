from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Optional

if TYPE_CHECKING:
    from agtbox.harnesses.base import Harness
    from agtbox.home import Home


@dataclass
class RunContext:
    harness: "Harness"
    env: list                      # list[tuple[str, str]], mutable (prepare may append)
    app_dir: str
    home: "Optional[Home]" = None
    mounts: list = field(default_factory=list)          # planned Mounts for a run, sorted
    install_mounts: list = field(default_factory=list)  # built-in + sandbox layers only
    extra_args: list = field(default_factory=list)
    opencode_db: str = ""          # config.resolve_opencode_db: "", "shared", "per-project"
