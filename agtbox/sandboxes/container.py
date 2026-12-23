"""Run the sandbox in an Apple Container microVM on macOS."""

import ipaddress
import os
import re
import shutil
import signal
import subprocess
import sys
import time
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

    @staticmethod
    def _dns_args():
        address = os.environ.get("AGTBOX_CONTAINER_DNS")
        if not address:
            return []
        try:
            ipaddress.ip_address(address)
        except ValueError:
            raise SystemExit("Error: AGTBOX_CONTAINER_DNS must be a DNS server IP address.") from None
        return ["--dns", address]

    def _build(self, *args):
        super()._build(*args, *self._dns_args(), "--build-arg", f"AGTBOX_UID={os.getuid()}",
                       "--build-arg", f"AGTBOX_GID={os.getgid()}",
                       "--build-arg", f"AGTBOX_HOME={core.HOME}")

    def _run_argv(self, args, cmd):
        ram = os.sysconf("SC_PHYS_PAGES") * os.sysconf("SC_PAGE_SIZE")
        name = f"agent-box-{uuid.uuid4().hex[:12]}"
        flags = ["--name", name, "--memory", f"{ram // 2 >> 20}M", *self._dns_args()]
        # macOS 15 only supports implicit attachment to the default network.
        network = os.environ.get("AGTBOX_CONTAINER_NETWORK")
        if network:
            if network.startswith("-") or network.strip() != network:
                raise SystemExit("Error: invalid AGTBOX_CONTAINER_NETWORK name.")
            flags.extend(["--network", network])
        return super()._run_argv([*flags, *args], cmd)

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
        with self.with_env(self.build_run_argv(ctx), ctx.env) as (argv, fd):
            return self._execute(argv, pass_fds=(fd,), interactive=True).returncode

    def _execute(self, argv, *, check=False, interactive=False, **kwargs):
        """The service owns the VM. Losing the client alone can leave it running."""
        name = argv[argv.index("--name") + 1]
        pending = None

        def request_stop(signum, frame):
            nonlocal pending
            pending = pending or signum

        # Interactive Ctrl-C goes through the terminal to the harness.
        handlers = {signal.SIGHUP: request_stop, signal.SIGTERM: request_stop,
                    signal.SIGINT: (lambda *_: None) if interactive else request_stop}
        previous = {sig: signal.signal(sig, fn) for sig, fn in handlers.items()}
        try:
            with subprocess.Popen(argv, **kwargs) as child:
                deadline = None
                try:
                    while True:
                        try:
                            stdout, stderr = child.communicate(timeout=0.25)
                            break
                        except subprocess.TimeoutExpired:
                            # Retry while the client is alive, outside the
                            # signal handler: the VM may not be up yet.
                            if pending:
                                if deadline is None:
                                    deadline = time.monotonic() + 30
                                elif time.monotonic() >= deadline:
                                    raise SystemExit(128 + pending)
                                self._remove(name)
                finally:
                    if child.poll() is None:
                        child.kill()
                        child.wait()
                    if pending or child.returncode:
                        self._cleanup(name, interrupted=bool(pending or child.returncode < 0))
        finally:
            for sig, fn in previous.items():
                signal.signal(sig, fn)

        if pending:
            # A setup or skeleton-copy failure normally just warns. On a
            # termination request we must not proceed to start another VM.
            raise SystemExit(128 + pending)
        code = child.returncode
        result = subprocess.CompletedProcess(argv, code if code >= 0 else 128 - code, stdout, stderr)
        if check:
            result.check_returncode()
        return result

    def _control(self, command, name):
        try:
            return subprocess.run([self.name, command, name], check=False, start_new_session=True,
                                  stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                  stderr=subprocess.DEVNULL, timeout=15).returncode
        except (OSError, subprocess.TimeoutExpired):
            return None

    def _remove(self, name):
        """Stop and remove the VM; return whether it is gone. While a VM boots, `stop`
        succeeds without effect, but `delete` waits for the boot and then ends it."""
        self._control("stop", name)
        self._control("delete", name)
        return self._control("inspect", name) not in (0, None)

    def _cleanup(self, name, interrupted):
        """Remove the VM, retrying for up to 10 s. After an interruption, look for at
        least 1 s: the service may still be creating it."""
        start = time.monotonic()
        while True:
            gone = self._remove(name)
            waited = time.monotonic() - start
            if gone and (waited >= 1 or not interrupted):
                return
            if waited >= 10:
                print(f"Agent Box: could not confirm shutdown. Check `container inspect {name}`.",
                      file=sys.stderr)
                return
            time.sleep(0.25)
