from agtbox.harnesses.base import Harness


class Bash(Harness):
    """An audit shell inside the sandbox: the system bash, no toolchain binary,
    no config, no packages."""
    name = "bash"

    @property
    def bin(self):
        return "/usr/bin/bash"
