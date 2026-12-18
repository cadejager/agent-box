import hashlib
import os
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

from agtbox import core
from agtbox.sandboxes.base import Sandbox

PROJ_DIR = str(Path(__file__).resolve().parents[2])   # .../agtbox/sandboxes/podman.py -> repo root


# Return incomplete blocks for validation too, stopping before the next certificate.
CERT = re.compile(rb"-----BEGIN CERTIFICATE-----\s.*?"
                  rb"(?:-----END CERTIFICATE-----|(?=-----BEGIN CERTIFICATE-----)|\Z)", re.DOTALL)


def ca_cert(block):
    """One PEM block as canonical PEM; None if it isn't a valid CA certificate."""
    import ssl  # not at the top: some Python builds lack it, and only this needs it
    try:
        der = ssl.PEM_cert_to_DER_cert(block.decode("ascii"))
        store = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        store.load_verify_locations(cadata=der)
    except (ValueError, ssl.SSLError):
        return None
    if store.get_ca_certs(binary_form=True) != [der]:
        return None
    return ssl.DER_cert_to_PEM_cert(der)


def stage_certs(dst):
    """Write every CA certificate in ~/.local/share/certs/*.crt (symlinks
    followed, several per file allowed) to a file of its own in the new dir `dst`,
    and nothing else from those files. Warn about whatever is skipped."""
    dst.mkdir()
    src = Path(core.HOME) / ".local/share/certs"

    def skip(what, why):
        print(f"Agent Box: warning: skipping {what}: {why}.", file=sys.stderr)

    if not os.path.lexists(src):
        return
    try:
        paths = sorted(p for p in src.iterdir() if not p.name.startswith("."))
    except OSError as e:
        skip(src, e.strerror)
        return
    for path in paths:
        if path.suffix != ".crt":
            skip(path, "only .crt files are used")
            continue
        if not path.is_file():
            skip(path, "not a file")
            continue
        try:
            blocks = CERT.findall(path.read_bytes())
        except OSError as e:
            skip(path, e.strerror)
            continue
        if not blocks:
            skip(path, "no PEM certificate in it")
        for n, block in enumerate(blocks, 1):
            pem = ca_cert(block)
            if pem is None:
                skip(f"certificate {n} in {path}", "not a valid CA certificate")
                continue
            (dst / f"{hashlib.sha256(pem.encode()).hexdigest()}.crt").write_text(pem)


class Podman(Sandbox):
    name = "podman"  # also the command
    priority = 10
    image = core.IMAGE
    pull_flag = "--pull=always"
    run_flags = ("--security-opt", "label=disable")
    line_breaks = "\n\r"  # what ends a line in an env file

    def env_data(self, pairs):
        for name, value in pairs:
            if any(c in value for c in self.line_breaks):
                raise SystemExit(f"Error: the env variable {name} has a line break in its value, "
                                 f"which {self.name} can't pass. Remove the line break, or use bwrap.")
        return b"".join(os.fsencode(f"{name}={value}\n") for name, value in pairs)

    def env_args(self, fd):
        return ["--env-file", f"/dev/fd/{fd}"]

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
        print(f"Agent Box: updating the {self.image} image...", file=sys.stderr)
        self._build(self.pull_flag)

    def build_image(self):
        if self.image_exists():
            return
        print(f"Agent Box: building the {self.image} image (one-time)...", file=sys.stderr)
        self._build()

    def image_exists(self):
        return subprocess.run([self.name, "image", "exists", self.image], check=False).returncode == 0

    def _build(self, *args):
        with tempfile.TemporaryDirectory() as context:
            recipe = Path(context) / "Containerfile"
            shutil.copyfile(Path(PROJ_DIR) / "container/Containerfile", recipe)
            stage_certs(Path(context) / "certs")
            subprocess.run([self.name, "build", *args, "-t", self.image, "-f",
                            str(recipe), context], check=True)

    def build_run_argv(self, ctx, cmd=None, tty=None):
        """tty=None: allocate a TTY (-t) only when attached to one; False: never."""
        if tty is None:
            tty = sys.stdin.isatty() and sys.stdout.isatty()
        args = ["-i", *(["-t"] if tty else []), *self.mount_args(ctx.mounts), "-w", ctx.project_dir]
        return self._run_argv(args, cmd or self.command(ctx))

    def _run_argv(self, args, cmd):
        return [self.name, "run", "--rm", *self.run_flags, *args, "--", self.image, *cmd]

    def install_machine(self):
        """The image's arch, which runs the toolchain (not the host's)."""
        return subprocess.run(self._run_argv([], ["uname", "-m"]),
                              check=True, stdout=subprocess.PIPE, text=True).stdout.strip()

    def install(self, ctx, script, pairs):
        argv = self._run_argv(self.mount_args(ctx.install_mounts), ["/usr/bin/bash", "-c", script])
        with self.with_env(argv, pairs) as (argv, fd):
            subprocess.run(argv, pass_fds=(fd,), check=True)
