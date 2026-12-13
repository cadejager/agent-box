import os
import shutil
import subprocess
import sys
import uuid
from pathlib import Path
from agtbox import core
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

    def fmt_bind(self, src, dst, ro):
        return ["-v", f"{src}:{dst}:ro" if ro else f"{src}:{dst}"]

    def prepare(self, ctx):
        self.build_image()
        self.derive_tz(ctx)

    def derive_tz(self, ctx):
        try:
            link = os.readlink("/etc/localtime")
        except OSError:
            return
        _, sep, zone = link.partition("/zoneinfo/")
        if sep and zone:
            ctx.env.append(("TZ", zone))

    def rebuild(self):
        # --force so a -b rebuild can't silently no-op: without it, if `image rm`
        # fails (e.g. the image is referenced by a stopped container) build_image()
        # would then see the image still present and skip the rebuild the user asked
        # for. An absent image is the only expected failure and is harmless.
        subprocess.run(["podman", "image", "rm", "--force", core.IMAGE],
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

    def build_image(self):
        if subprocess.run(["podman", "image", "exists", core.IMAGE]).returncode == 0:
            return
        print(f"Agent Box: building the {core.IMAGE} image (one-time)...", file=sys.stderr)
        self.refresh_certs()
        subprocess.run(["podman", "build", "-t", core.IMAGE, "-f",
                        f"{PROJ_DIR}/container/Containerfile", f"{PROJ_DIR}/container"], check=True)

    def refresh_certs(self):
        """Copy the host's company CA certs into container/certs/ so the image build can
        bake them into its trust store -- needed behind a TLS-intercepting proxy, since
        the podman image starts from a fresh Debian trust store that lacks them. Source
        defaults to ~/.local/share/certs, overridable via AGENT_CERTS_DIR; missing/empty
        is fine (the cp is best-effort). podman engine only -- bwrap reuses the host's
        /etc trust store via its --ro-bind /etc, so it needs no cert logic."""
        src = os.environ.get("AGENT_CERTS_DIR") or f"{core.HOME}/.local/share/certs"
        dst = f"{PROJ_DIR}/container/certs"
        shutil.rmtree(dst, ignore_errors=True)
        os.makedirs(dst, exist_ok=True)
        # Best-effort `cp "${src}"/* "${dst}/"`: missing/empty source is fine.
        try:
            for name in os.listdir(src):
                # Match bash `cp "${src}"/* "${dst}/"`: no dotglob (skip dotfiles) and
                # a non-recursive cp (skip dirs) -- certs are flat *.crt files.
                if name.startswith("."):
                    continue
                s = os.path.join(src, name)
                if not os.path.isfile(s):
                    continue
                try:
                    shutil.copy2(s, dst)
                except OSError:
                    pass
        except OSError:
            pass

    def build_run_argv(self, ctx, cmd=None, tty=None):
        # -t (allocate a TTY) only when actually attached to one, so an interactive
        # TUI works in a real terminal AND `agtbox bash -- -c ...` works in a pipe/CI
        # (podman -it in a non-TTY dies "the input device is not a TTY"). -i always.
        # tty=False forces no TTY: captured commands pipe stdin/stdout, and a TTY
        # would merge stderr into stdout and turn newlines into CRLF.
        if tty is None:
            tty = sys.stdin.isatty() and sys.stdout.isatty()
        pd = ["run", "-i", *(["-t"] if tty else []), "--rm", "--security-opt", "label=disable"]
        pd += self.env_args(ctx)
        # Same order as bwrap: home, per-arch siblings, project, skill, -w, -r.
        pd += self._home_mounts(ctx.home)
        pd += self.arch_args(ctx)
        pd += ["-v", f"{ctx.app_dir}:{ctx.app_dir}", "-w", ctx.app_dir]
        pd += self.bind_args(ctx)
        return ["podman", *pd, "--", core.IMAGE, *(cmd or self.command(ctx))]

    def capture_argv(self, ctx, cmd):
        # A unique name so a timeout can remove the container: killing the podman
        # client leaves conmon running it, and the command is PID 1, which
        # ignores the SIGTERM podman would forward.
        argv = self.build_run_argv(ctx, cmd, tty=False)
        return argv[:2] + ["--name", f"agtbox-capture-{uuid.uuid4().hex[:16]}"] + argv[2:]

    def cleanup_after_timeout(self, argv):
        name = argv[argv.index("--name") + 1]
        # --time 0 kills at once instead of waiting 10 s for a SIGTERM PID 1
        # ignores; --ignore because the client may have died before creating it.
        try:
            rm = subprocess.run(["podman", "rm", "--force", "--ignore", "--time", "0", name],
                                stdout=subprocess.DEVNULL, stderr=subprocess.PIPE,
                                text=True, timeout=30)
            if rm.returncode == 0:
                return
            reason = (rm.stderr or "").strip() or f"exit {rm.returncode}"
        except (OSError, subprocess.TimeoutExpired) as e:
            reason = str(e)
        try:
            print(f"Agent Box: warning: couldn't remove timed-out container {name} "
                  f"({reason}); run `podman rm -f {name}`.", file=sys.stderr)
        except OSError:
            pass

    def _home_mounts(self, home):
        # The home at $HOME and its /tmp dir, shared by run and install so they can't drift.
        return ["-v", f"{home.root}:{core.HOME}", "-v", f"{home.tmp_dir}:/tmp"]

    def install_machine(self):
        # Arch comes from the IMAGE, not the host: a macOS host differs from the
        # Linux container that actually runs the toolchain.
        return subprocess.run(["podman", "run", "--rm", core.IMAGE, "uname", "-m"],
                              check=True, capture_output=True, text=True).stdout.strip()

    def install(self, ctx, script, pairs):
        # `pairs` is the fully-resolved install env from ensure_tools (same for every
        # sandbox), so there is no env assembly here. Home + per-arch binds only.
        pd = ["run", "--rm", "--security-opt", "label=disable",
              *self._home_mounts(ctx.home), *self.arch_args(ctx)]
        pd += self.fmt_env(pairs)
        subprocess.run(["podman", *pd, "--", core.IMAGE, "/usr/bin/bash", "-c", script], check=True)
