import base64
import json
import os
import shutil
import ssl
import stat
import subprocess
import sys
import tempfile
from pathlib import Path

from agtbox import core
from agtbox.sandboxes.base import Sandbox

PROJ_DIR = str(Path(__file__).resolve().parents[2])   # .../agtbox/sandboxes/podman.py -> repo root


GUEST_EXEC = """import base64, json, os, sys
os.environ.update(json.loads(base64.b64decode(os.environ.pop("AGT_ENV"))))
os.execv(sys.argv[1], sys.argv[1:])
"""


class Podman(Sandbox):
    name = "podman"
    priority = 10

    def attach_env(self, argv, pairs, stream):
        # Podman env files are line-oriented. Decode inside the guest so even
        # multiline values survive and guest settings never affect host Podman.
        payload = base64.b64encode(json.dumps(pairs).encode())
        stream.write(b"AGT_ENV=" + payload + b"\n")
        pos = argv.index("--") + 2  # after image
        return [*argv[:2], "--env-file", stream.name, *argv[2:pos],
                "/usr/bin/python3", "-I", "-S", "-c", GUEST_EXEC, *argv[pos:]], {}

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
        with tempfile.TemporaryDirectory() as context:
            recipe = Path(context) / "Containerfile"
            shutil.copyfile(Path(PROJ_DIR) / "container/Containerfile", recipe)
            self.refresh_certs(Path(context) / "certs")
            subprocess.run(["podman", "build", *args, "-t", core.IMAGE, "-f",
                            str(recipe), context], check=True)

    @staticmethod
    def _ca_pem(path):
        """Return just one canonical PEM CA, rejecting bundles and extra data."""
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        with os.fdopen(fd, "rb") as f:
            if not stat.S_ISREG(os.fstat(fd).st_mode):
                raise ValueError
            lines = f.read().strip().splitlines()
        if (len(lines) < 3 or lines[0] != b"-----BEGIN CERTIFICATE-----"
                or lines[-1] != b"-----END CERTIFICATE-----"):
            raise ValueError
        der = base64.b64decode(b"".join(lines[1:-1]), validate=True)
        store = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        store.load_verify_locations(cadata=der)
        if store.get_ca_certs(binary_form=True) != [der]:
            raise ValueError
        return ssl.DER_cert_to_PEM_cert(der)

    def refresh_certs(self, dst):
        """Stage only visible regular .crt files into a fresh build context."""
        dst.mkdir()
        src = Path(core.HOME) / ".local/share/certs"
        try:
            if src.is_symlink():
                return
            candidates = list(src.iterdir())
        except FileNotFoundError:
            return
        except OSError as exc:
            raise SystemExit(f"Error: cannot read {src}: {exc.strerror}") from None
        for path in candidates:
            if path.name.startswith(".") or path.suffix != ".crt":
                continue
            try:
                if not stat.S_ISREG(path.lstat().st_mode):
                    continue
                pem = self._ca_pem(path)
            except (OSError, ValueError):
                raise SystemExit(f"Error: cannot load {path}, expected one readable PEM CA certificate.") from None
            (dst / path.name).write_text(pem, encoding="ascii")

    def build_run_argv(self, ctx, cmd=None, tty=None):
        """tty=None: allocate a TTY (-t) only when attached to one; False: never."""
        if tty is None:
            tty = sys.stdin.isatty() and sys.stdout.isatty()
        pd = ["run", "-i", *(["-t"] if tty else []), "--rm", "--security-opt", "label=disable"]
        pd += self.mount_args(ctx.mounts) + ["-w", ctx.project_dir]
        return ["podman", *pd, "--", core.IMAGE, *(cmd or self.command(ctx))]

    def install_machine(self):
        """The image's arch, which runs the toolchain (not the host's)."""
        return subprocess.run(["podman", "run", "--rm", core.IMAGE, "uname", "-m"],
                              check=True, capture_output=True, text=True).stdout.strip()

    def install(self, ctx, script, pairs):
        pd = ["run", "--rm", "--security-opt", "label=disable",
              *self.mount_args(ctx.install_mounts)]
        argv = ["podman", *pd, "--", core.IMAGE, "/usr/bin/bash", "-c", script]
        with self.invocation(argv, pairs) as (args, opts):
            subprocess.run(args, check=True, **opts)
