import os
import shutil
import subprocess
import sys
from pathlib import Path

from agtbox import core, symlinks
from agtbox.sandboxes.base import Sandbox

PROJ_DIR = str(Path(__file__).resolve().parents[2])   # .../agtbox/sandboxes/podman.py -> repo root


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

    def build_run_argv(self, ctx, cmd=None, tty=None):
        """tty=None: allocate a TTY (-t) only when attached to one; False: never."""
        if tty is None:
            tty = sys.stdin.isatty() and sys.stdout.isatty()
        pd = ["run", "-i", *(["-t"] if tty else []), "--rm", "--security-opt", "label=disable"]
        pd += self.fmt_env(ctx.env)
        pd += self.mount_args(m for m in ctx.mounts if m.kind != "symlink") + ["-w", ctx.app_dir]
        command = cmd or self.command(ctx)
        links = [(m.dst, m.src) for m in ctx.mounts if m.kind == "symlink"]
        if links:
            script = Path(symlinks.__file__).read_text(encoding="utf-8")
            command = ["/usr/bin/python3", "-I", "-c", script, str(len(links)),
                       *(arg for link in links for arg in link), *command]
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
