import os
import shutil
import socket
import subprocess
import sys
from pathlib import Path

from agtbox import core
from agtbox.sandboxes.base import Sandbox

PROJ_DIR = str(Path(__file__).resolve().parents[2])   # .../agtbox/sandboxes/podman.py -> repo root
RELAY_SRC = f"{PROJ_DIR}/container/port-relay.py"      # bind-mounted into the container for port-declaring harnesses
RELAY_DST = "/usr/local/lib/agent-box-port-relay.py"   # parent /usr/local/lib exists in the image
RELAY_OFFSET = 10000     # relay listen port = declared port + offset (11455/11457), container-only


def _can_bind(port):
    """True if a host port is free to bind on 127.0.0.1 (a hint; podman's bind is authoritative)."""
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            s.bind(("127.0.0.1", port))
        return True
    except OSError:
        return False


class Podman(Sandbox):
    name = "podman"
    priority = 10

    def fmt_env(self, pairs):
        out = []
        for k, v in pairs:
            out += ["-e", f"{k}={v}"]
        return out

    def mount_entries(self):
        return []  # the image is the rootfs: no system mounts

    def fmt_mount(self, m):
        if m.kind == "rw":
            return ["-v", f"{m.src}:{m.dst}"]
        if m.kind == "ro":
            return ["-v", f"{m.src}:{m.dst}:ro"]
        raise ValueError(f"podman can't render a {m.kind} mount ({m.dst})")

    def prepare(self, ctx):
        self.build_image()
        self.derive_tz(ctx)

    def derive_tz(self, ctx):
        """Pass the host's zone as TZ unless one is configured."""
        if any(k == "TZ" for k, _ in ctx.env):
            return
        try:
            link = os.readlink("/etc/localtime")
        except OSError:
            return
        _, sep, zone = link.partition("/zoneinfo/")
        if sep and zone:
            ctx.env.append(("TZ", zone))

    def rebuild(self):
        """Update the image: fetch the base image's current version (only new
        layers download); unchanged build steps come from the build cache."""
        print(f"Agent Box: updating the {core.IMAGE} image...", file=sys.stderr)
        self._build("--pull=always")

    def build_image(self):
        if subprocess.run(["podman", "image", "exists", core.IMAGE], check=False).returncode == 0:
            return
        print(f"Agent Box: building the {core.IMAGE} image (one-time)...", file=sys.stderr)
        self._build()

    def _build(self, *args):
        self.refresh_certs()
        subprocess.run(["podman", "build", *args, "-t", core.IMAGE, "-f",
                        f"{PROJ_DIR}/container/Containerfile", f"{PROJ_DIR}/container"], check=True)

    def refresh_certs(self):
        """Copy the files in ~/.local/share/certs (if any; dotfiles and dirs
        skipped) into container/certs/, which the image build adds to its trust store."""
        src = f"{core.HOME}/.local/share/certs"
        dst = f"{PROJ_DIR}/container/certs"
        shutil.rmtree(dst, ignore_errors=True)
        os.makedirs(dst, exist_ok=True)
        try:
            names = os.listdir(src)
        except OSError:
            return
        for name in names:
            path = os.path.join(src, name)
            if not name.startswith(".") and os.path.isfile(path):
                try:
                    shutil.copy2(path, dst)
                except OSError:
                    pass

    def publish_plan(self, ctx):
        """[(host_port, relay_port)] for the harness's declared ports that probe free on the host.

        codex binds its login callback to the container's loopback, which published ports cannot
        reach (they target the container's interface), so the host port maps onto an in-container
        relay that bridges to loopback (RELAY_OFFSET)."""
        plan = []
        for port in getattr(ctx.harness, "ports", ()):
            if not (1 <= port <= 65535 - RELAY_OFFSET):
                print(f"Agent Box: warning: port {port} is too large to relay; not publishing.", file=sys.stderr)
                continue
            if _can_bind(port):
                plan.append((port, port + RELAY_OFFSET))
            else:
                print(f"Agent Box: warning: 127.0.0.1:{port} is in use; not publishing it — "
                      "browser login will not work (the codex callback URL is fixed to 127.0.0.1:1455).",
                      file=sys.stderr)
        return plan

    def build_run_argv(self, ctx, cmd=None, tty=None):
        """tty=None: allocate a TTY (-t) only when attached to one; False: never."""
        if tty is None:
            tty = sys.stdin.isatty() and sys.stdout.isatty()
        pd = ["run", "-i", *(["-t"] if tty else []), "--rm", "--security-opt", "label=disable"]
        plan = self.publish_plan(ctx) if cmd is None else []
        for host, relay in plan:
            pd += ["-p", f"127.0.0.1:{host}:{relay}"]
        if plan:
            pd += ["-v", f"{RELAY_SRC}:{RELAY_DST}:ro"]
        pd += self.fmt_env(ctx.env)
        pd += self.mount_args(ctx.mounts) + ["-w", ctx.app_dir]
        command = list(cmd or self.command(ctx))
        if plan:
            pairs = " ".join(f"{relay}:{host}" for host, relay in plan)
            script = f'python3 {RELAY_DST} {pairs} & exec "$@"'
            command = ["/bin/bash", "-c", script, "agent-box", *command]
        return ["podman", *pd, "--", core.IMAGE, *command]

    def install_machine(self):
        """The image's arch, which runs the toolchain (not the host's)."""
        return subprocess.run(["podman", "run", "--rm", core.IMAGE, "uname", "-m"],
                              check=True, capture_output=True, text=True).stdout.strip()

    def install(self, ctx, script, pairs):
        pd = ["run", "--rm", "--security-opt", "label=disable",
              *self.mount_args(ctx.install_mounts)]
        pd += self.fmt_env(pairs)
        subprocess.run(["podman", *pd, "--", core.IMAGE, "/usr/bin/bash", "-c", script], check=True)
