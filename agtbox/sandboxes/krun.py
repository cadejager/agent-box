"""Run the Podman sandbox in a libkrun microVM on Linux."""

import os
import shutil
import sys

from agtbox.sandboxes.podman import Podman


class Krun(Podman):
    name = "krun"
    priority = None
    engine = ("podman", "--remote=false")
    requirements = "Requires Linux, local Podman, the krun OCI runtime and access to /dev/kvm."

    @classmethod
    def is_available(cls):
        return (sys.platform == "linux" and bool(shutil.which("podman"))
                and bool(shutil.which("krun")) and os.access("/dev/kvm", os.R_OK | os.W_OK))

    def _run_argv(self, args, command):
        return super()._run_argv(["--runtime=krun", *args], command)
