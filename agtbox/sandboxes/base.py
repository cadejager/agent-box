import os
import shutil
import signal
import subprocess
import sys
import tempfile
from abc import ABC, abstractmethod
from contextlib import contextmanager


class Sandbox(ABC):
    name = ""
    priority = 0
    requirements = "Install its CLI and make it available on PATH."

    @classmethod
    def is_available(cls):
        return bool(shutil.which(cls.name))

    @abstractmethod
    def env_data(self, pairs):
        """The env `pairs` as the bytes of a file this sandbox can read."""
    @abstractmethod
    def env_args(self, fd):
        """The options that read that file from the inherited descriptor `fd`."""

    @contextmanager
    def with_env(self, argv, pairs):
        """Yield (argv, fd): argv plus the options that read `pairs` from a temp
        file. The file is already deleted; only its descriptor `fd`, which the
        sandbox must inherit, leads to it."""
        with tempfile.TemporaryFile() as f:
            f.write(self.env_data(pairs))
            f.seek(0)  # also flushes
            end = argv.index("--")
            yield [*argv[:end], *self.env_args(f.fileno()), *argv[end:]], f.fileno()

    @abstractmethod
    def mount_entries(self):
        """The sandbox layer: this sandbox's own system mounts (agtbox.mounts.Mount)."""
    @abstractmethod
    def fmt_mount(self, m):
        """argv for one planned Mount."""
    def check_mounts(self, mounts):
        """Exit if this sandbox can't show the planned `mounts` as configured."""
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

    def run(self, ctx):
        with self.with_env(self.build_run_argv(ctx), ctx.env) as (argv, fd):
            os.set_inheritable(fd, True)
            # Python ignores these; exec would pass that on to the sandbox.
            for signum in (signal.SIGPIPE, signal.SIGXFSZ):
                signal.signal(signum, signal.SIG_DFL)
            os.execvp(argv[0], argv)

    def wait(self, ctx):
        """Run without exec so the caller can clean up; returns the exit status.
        SIGTERM/SIGHUP are forwarded to the sandbox (before it starts they end the
        launch with 128 + signum); SIGINT gets a no-op handler, since Ctrl-C
        already reaches the sandbox through the terminal."""
        child = None

        def forward(signum, frame):
            if child is None:  # not started yet: end the launch instead
                raise SystemExit(128 + signum)
            child.send_signal(signum)

        # A Python no-op, not SIG_IGN: the sandbox must not inherit an ignored SIGINT.
        handlers = {signal.SIGTERM: forward, signal.SIGHUP: forward,
                    signal.SIGINT: lambda signum, frame: None}
        previous = {s: signal.signal(s, h) for s, h in handlers.items()}
        try:
            with self.with_env(self.build_run_argv(ctx), ctx.env) as (argv, fd), \
                    subprocess.Popen(argv, pass_fds=(fd,)) as child:
                while True:  # poll, so a forward is never held up by a blocking wait
                    try:
                        code = child.wait(timeout=0.5)
                        break
                    except subprocess.TimeoutExpired:
                        pass
        finally:
            for signum, handler in previous.items():
                signal.signal(signum, handler)
        return code if code >= 0 else 128 - code

    def _execute(self, argv, *, check, **kwargs):
        """Run one sandbox command, including any backend-specific cleanup."""
        return subprocess.run(argv, check=check, **kwargs)

    def capture(self, ctx, cmd):
        """Run `cmd` in the sandbox without a TTY; return (returncode, stdout).
        stdin is /dev/null; stderr passes through."""
        with self.with_env(self.build_run_argv(ctx, cmd, tty=False), ctx.env) as (argv, fd):
            done = self._execute(argv, pass_fds=(fd,),
                                 stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                 encoding="utf-8", errors="replace", check=False)
        return done.returncode, done.stdout

    def run_setup(self, ctx):
        if not ctx.harness.setup_args:
            return
        argv = self.build_run_argv(ctx, [ctx.harness.bin, *ctx.harness.setup_args])
        with self.with_env(argv, ctx.env) as (argv, fd):
            code = self._execute(argv, pass_fds=(fd,), check=False).returncode
        if code != 0:
            print(f"Agent Box: warning: `{ctx.harness.name} {' '.join(ctx.harness.setup_args)}` "
                  "failed; launching anyway.", file=sys.stderr)
