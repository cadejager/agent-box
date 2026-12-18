"""Run the sandbox in an Apple Container microVM on macOS."""

import os
import re
import shutil
import subprocess
import sys

from agtbox import core
from agtbox.sandboxes.podman import Podman


class Container(Podman):
    name = "container"
    priority = 15
    image = f"localhost/{core.IMAGE}:latest"
    pull_flag = "--pull"
    run_flags = ("--init", "--cap-drop", "ALL", "--user", f"{os.getuid()}:{os.getgid()}")
    line_breaks = "\n\v\f\r\x85\u2028\u2029"
    requirements = "Requires Apple silicon, Apple Container 1.3+, and `container system start`."

    @classmethod
    def is_available(cls):
        if sys.platform != "darwin" or core.ARCH != "aarch64" or not shutil.which("container"):
            return False
        try:
            version = subprocess.run([cls.name, "--version"], check=False, timeout=5,
                                     stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                     encoding="utf-8", errors="replace")
            release = re.match(r"container CLI version (\d+)\.(\d+)\.", version.stdout)
            if version.returncode or not release or tuple(map(int, release.groups())) < (1, 3):
                return False
            status = subprocess.run([cls.name, "system", "status"], check=False, timeout=5,
                                    stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        except (OSError, subprocess.TimeoutExpired):
            return False
        return status.returncode == 0

    def image_exists(self):
        return subprocess.run([self.name, "image", "inspect", self.image], check=False,
                              stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL).returncode == 0

    def _build(self, *args):
        super()._build(*args, "--build-arg", f"AGTBOX_UID={os.getuid()}",
                       "--build-arg", f"AGTBOX_GID={os.getgid()}",
                       "--build-arg", f"AGTBOX_HOME={core.HOME}")
