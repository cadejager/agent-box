import os
import shutil
import signal
import subprocess
import sys
from abc import ABC, abstractmethod


class Sandbox(ABC):
    name = ""
    priority = 0

    @classmethod
    def is_available(cls):
        return bool(shutil.which(cls.name))

    @abstractmethod
    def fmt_env(self, pairs): ...
    @abstractmethod
    def mount_entries(self):
        """The sandbox layer: this sandbox's own system mounts (agtbox.mounts.Mount)."""
    @abstractmethod
    def fmt_mount(self, m):
        """argv for one planned Mount."""
    @abstractmethod
    def build_run_argv(self, ctx, cmd=None, tty=None): ...
    @abstractmethod
    def install_machine(self): ...
    @abstractmethod
    def install(self, ctx, script, pairs):
        """Run the install script with ctx.install_mounts -- no project, skill
        or user mounts."""

    def command(self, ctx):
        return [ctx.harness.bin, *ctx.harness.default_args, *ctx.extra_args]

    def prepare(self, ctx):
        pass

    def rebuild(self):
        pass

    def mount_args(self, mounts):
        """Render a planned (already sorted) mount list, in order."""
        args = []
        for m in mounts:
            args += self.fmt_mount(m)
        return args

    def env_args(self, ctx):
        return self.fmt_env(ctx.env)

    def run(self, ctx):
        argv = self.build_run_argv(ctx)
        os.execvp(argv[0], argv)

    def wait(self, ctx):
        """Run without exec so the caller can clean up; returns the exit status.

        SIGTERM/SIGHUP are forwarded to the sandbox (a terminal hangup can signal
        only the launcher as session leader); one arriving before the sandbox
        starts ends the launch with 128 + signum. SIGINT gets a Python no-op: terminal
        Ctrl-C already reaches the foreground process group, and unlike SIG_IGN a
        Python handler resets on exec, so the sandbox keeps default Ctrl-C handling.
        """
        child = None

        def forward(signum, frame):
            if child is None:  # not started yet: end the launch instead
                raise SystemExit(128 + signum)
            child.send_signal(signum)

        handlers = {signal.SIGTERM: forward, signal.SIGHUP: forward,
                    signal.SIGINT: lambda signum, frame: None}
        previous = {s: signal.signal(s, h) for s, h in handlers.items()}
        try:
            with subprocess.Popen(self.build_run_argv(ctx)) as child:
                # Poll: a signal landing just before a blocking waitpid would
                # defer its Python handler (the forward) until the child exits.
                while True:
                    try:
                        code = child.wait(timeout=0.5)
                        break
                    except subprocess.TimeoutExpired:
                        pass
        finally:
            for signum, handler in previous.items():
                signal.signal(signum, handler)
        return code if code >= 0 else 128 - code

    def capture(self, ctx, cmd):
        """Run `cmd` in the sandbox without a TTY; return (returncode, stdout).
        stdin is /dev/null; stderr passes through."""
        done = subprocess.run(self.build_run_argv(ctx, cmd, tty=False),
                              stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                              encoding="utf-8", errors="replace", check=False)
        return done.returncode, done.stdout

    def run_setup(self, ctx):
        if not ctx.harness.setup_args:
            return
        argv = self.build_run_argv(ctx, [ctx.harness.bin, *ctx.harness.setup_args])
        if subprocess.run(argv, check=False).returncode != 0:
            print(f"Agent Box: warning: `{ctx.harness.name} {' '.join(ctx.harness.setup_args)}` "
                  "failed; launching anyway.", file=sys.stderr)
