from dataclasses import dataclass, field
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from agtbox.harnesses.base import Harness


@dataclass
class RunContext:
    harness: "Harness"
    binds: list
    env: list                      # list[tuple[str, str]], mutable (prepare may append)
    app_dir: str
    volumes: list = field(default_factory=list)
    ro_volumes: list = field(default_factory=list)
    extra_args: list = field(default_factory=list)
