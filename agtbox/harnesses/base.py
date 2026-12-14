from abc import ABC

from agtbox import core


class Harness(ABC):
    """One AI coding CLI. Subclasses set `name` and override what they need."""
    name = ""
    packages = ()       # npm packages installed globally into ~/.local
    default_args = ()   # passed before the user's args
    setup_args = ()     # `bin *setup_args` runs in the sandbox before every launch
    skills_dir = ""     # home-relative dir the bundled skill is mounted into ("" = none)
    ports = ()       # ints: ports inside the sandbox the host should reach (podman publishes them; bwrap shares the network)

    @property
    def bin(self):
        return f"{core.HOME}/.local/bin/{self.name}"

    def run(self, sandbox, ctx):
        """Run setup, then exec the harness."""
        sandbox.run_setup(ctx)
        sandbox.run(ctx)
