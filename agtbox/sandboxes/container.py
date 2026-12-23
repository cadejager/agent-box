"""Run the sandbox in an Apple Container microVM on macOS."""

import os
import re
import shutil
import subprocess
import sys
import uuid

from agtbox import core, paths
from agtbox.sandboxes.podman import Podman


class Container(Podman):
    name = "container"
    priority = None  # experimental, explicit selection only
    image = f"localhost/{core.IMAGE}:latest"
    pull_flag = "--pull"
    run_flags = ("--init", "--cap-drop", "ALL", "--user", f"{os.getuid()}:{os.getgid()}")
    line_breaks = "\n\v\f\r\x85\u2028\u2029"
    vm = None  # the name of the VM `wait` runs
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

    def _run_argv(self, args, cmd):
        ram = os.sysconf("SC_PHYS_PAGES") * os.sysconf("SC_PAGE_SIZE")
        name = ["--name", self.vm] if self.vm else []
        return super()._run_argv([*name, "--memory", f"{ram // 2 >> 20}M", *args], cmd)

    def check_mounts(self, mounts):
        """Apple Container shares a file's whole folder, once and with one mode. It
        drops any other mount of that folder, so refuse the combinations it breaks."""
        files = [m for m in mounts if m.src and os.path.isfile(m.src)]
        for f in files:
            folder = os.path.dirname(f.src)
            for m in mounts:
                if not m.src or (m in files and m.kind == f.kind):
                    continue
                other = os.path.dirname(m.src) if m in files else m.src
                if other == folder or paths.samefile(other, folder):
                    raise SystemExit(f"Error: Apple Container can't mount the file {f.src} ({f.kind}) as well as "
                                     f"{m.src} ({m.kind}). Mount only the folder, or use -s podman.")

    def run(self, ctx):
        raise SystemExit(self.wait(ctx))

    def wait(self, ctx):
        """The VM runs in a service, not under the `container` command, so stop it
        by name on a signal or if that command fails."""
        self.vm = f"agent-box-{uuid.uuid4().hex[:12]}"
        code = super().wait(ctx)
        if code:
            self.stop_vm().wait()
        return code

    def end(self, child, signum):
        self.stop_vm()

    def stop_vm(self):
        """Start stopping the VM, in a session of its own so a hangup can't end it."""
        return subprocess.Popen([self.name, "stop", self.vm], start_new_session=True,
                                stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
