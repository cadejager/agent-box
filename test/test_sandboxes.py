import io
import os
import select
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import types
import unittest
from pathlib import Path
from unittest import mock
from unittest.mock import mock_open

import agtbox.core
import agtbox.sandboxes.base as sandbox_base
from agtbox.context import RunContext
from agtbox.mounts import PROJECT_DIR, SANDBOX, SKILL, USER, Mount, sort_mounts
from agtbox.home import Home
from agtbox.sandboxes.base import Sandbox


def unit_home():
    return Home(root="/box", arch="aarch64", sandbox_home="/h")


def unit_ctx(harness, sandbox_entries=(), volumes=(), ro_volumes=(), **kw):
    """A RunContext on a fake home /box mounted at /h: the built-in mounts, the
    given sandbox entries, the project /app, the harness's skill, -w and -r,
    sorted as the planner would (no host checks)."""
    home = unit_home()
    paths = agtbox.core.PER_ARCH_PATHS + (harness.per_arch_paths if harness else ())
    builtin = home.mount_entries(paths) + list(sandbox_entries)
    run = builtin + [Mount("/app", "rw", "/app", PROJECT_DIR, "-a")]
    if harness is not None and harness.skills_dir:
        run.append(Mount(f"/h/{harness.skills_dir}/agent-box", "ro", agtbox.core.SKILL_SRC, SKILL))
    run += [Mount(v, "rw", v, USER, "-w") for v in volumes]
    run += [Mount(v, "ro", v, USER, "-r") for v in ro_volumes]
    kw.setdefault("env", [("HOME", "/h")])
    kw.setdefault("app_dir", "/app")
    return RunContext(harness=harness, home=home, mounts=sort_mounts(run),
                      install_mounts=sort_mounts(builtin), **kw)


class FakeSandbox(Sandbox):
    name = "fake"
    priority = 0
    @classmethod
    def is_available(cls):
        return True
    def fmt_env(self, pairs):
        return [f"E:{k}={v}" for k, v in pairs]
    def mount_entries(self):
        return []
    def fmt_mount(self, m):
        return [f"B:{m.src}>{m.dst}{':ro' if m.kind == 'ro' else ''}"]
    def build_run_argv(self, ctx, cmd=None, tty=None):
        self.last_tty = tty
        return ["fake", *self.mount_args(ctx.mounts), *(cmd or self.command(ctx))]
    def install_machine(self):
        return "x86_64"
    def install(self, ctx, script, pairs):
        pass


class Render(unittest.TestCase):
    def test_bwrap_renders_each_kind(self):
        from agtbox.sandboxes.bwrap import Bwrap
        b = Bwrap()
        self.assertEqual(b.fmt_mount(Mount("/d", "rw", "/s")), ["--bind", "/s", "/d"])
        self.assertEqual(b.fmt_mount(Mount("/d", "ro", "/s")), ["--ro-bind", "/s", "/d"])
        self.assertEqual(b.fmt_mount(Mount("/d", "ro", "/s", optional=True)),
                         ["--ro-bind-try", "/s", "/d"])
        self.assertEqual(b.fmt_mount(Mount("/dev", "dev")), ["--dev", "/dev"])
        self.assertEqual(b.fmt_mount(Mount("/proc", "proc")), ["--proc", "/proc"])

    def test_podman_renders_binds_only(self):
        from agtbox.sandboxes.podman import Podman
        p = Podman()
        self.assertEqual(p.fmt_mount(Mount("/d", "rw", "/s")), ["-v", "/s:/d"])
        self.assertEqual(p.fmt_mount(Mount("/d", "ro", "/s")), ["-v", "/s:/d:ro"])
        with self.assertRaises(ValueError):
            p.fmt_mount(Mount("/dev", "dev"))
        self.assertEqual(p.mount_entries(), [])

    def test_bwrap_sandbox_layer_has_no_machine_specific_mounts(self):
        from agtbox.sandboxes.bwrap import Bwrap
        entries = Bwrap().mount_entries()
        dsts = [m.dst for m in entries]
        for gone in ["/udsl", "/opt", "/cpe", "/uenv"]:
            self.assertNotIn(gone, dsts)
        for kept in ["/usr", "/etc", "/etc/passwd", "/etc/group", "/bin", "/lib", "/dev", "/proc"]:
            self.assertIn(kept, dsts)
        self.assertEqual({m.layer for m in entries}, {SANDBOX})
        self.assertFalse([m for m in entries if m.dst in ("/usr", "/etc") and m.optional])

    def test_argv_mounts_follow_ctx_mounts_order(self):
        from agtbox.harnesses.claude import Claude
        ctx = unit_ctx(Claude(), volumes=["/rw"], ro_volumes=["/ro"])
        out = FakeSandbox().build_run_argv(ctx, ["X"])
        self.assertEqual(out[1:-1], [f"B:{m.src}>{m.dst}{':ro' if m.kind == 'ro' else ''}"
                                     for m in ctx.mounts])

    def test_no_skill_for_bash(self):
        from agtbox.harnesses.bash import Bash
        out = FakeSandbox().build_run_argv(unit_ctx(Bash()), ["X"])
        self.assertFalse([w for w in out if "agent-box" in w and "skills" in w])


class RunSetup(unittest.TestCase):
    def _ctx(self, harness):
        return unit_ctx(harness, env=[], extra_args=["--continue"])

    def test_runs_setup_command_with_the_run_mounts(self):
        from agtbox.harnesses.opencode import Opencode
        ctx = self._ctx(Opencode())
        with mock.patch("agtbox.sandboxes.base.subprocess.run",
                        return_value=types.SimpleNamespace(returncode=0)) as run:
            FakeSandbox().run_setup(ctx)
        argv = run.call_args.args[0]
        self.assertIn(f"B:{agtbox.core.SKILL_SRC}>/h/.agents/skills/agent-box:ro", argv)
        self.assertEqual(argv[-5:], [ctx.harness.bin, "service", "set", "disabled", "true"])
        self.assertNotIn("--standalone", argv)
        self.assertNotIn("--continue", argv)

    def test_noop_without_setup_args(self):
        from agtbox.harnesses.claude import Claude
        with mock.patch("agtbox.sandboxes.base.subprocess.run") as run:
            FakeSandbox().run_setup(self._ctx(Claude()))
        run.assert_not_called()

    def test_failure_warns_and_continues(self):
        from agtbox.harnesses.opencode import Opencode
        with mock.patch("agtbox.sandboxes.base.subprocess.run",
                        return_value=types.SimpleNamespace(returncode=1)), \
             mock.patch("sys.stderr") as err:
            FakeSandbox().run_setup(self._ctx(Opencode()))
        self.assertIn("warning", "".join(c.args[0] for c in err.write.call_args_list))


class Wait(unittest.TestCase):
    def test_forwards_signals_and_restores_handlers_after_child_exits(self):
        child = mock.MagicMock()
        child.__enter__.return_value = child
        previous = {s: signal.getsignal(s)
                    for s in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP)}
        handlers = {}

        def set_handler(signum, handler):
            old = handlers.get(signum, previous[signum])
            handlers[signum] = handler
            return old

        def wait(timeout=None):
            handlers[signal.SIGTERM](signal.SIGTERM, None)
            handlers[signal.SIGHUP](signal.SIGHUP, None)
            return -signal.SIGTERM

        child.wait.side_effect = wait
        with mock.patch("agtbox.sandboxes.base.subprocess.Popen", return_value=child), \
             mock.patch("agtbox.sandboxes.base.signal.signal", side_effect=set_handler), \
             mock.patch.object(FakeSandbox, "build_run_argv", return_value=["fake"]):
            self.assertEqual(FakeSandbox().wait(None), 128 + signal.SIGTERM)
        self.assertEqual(child.send_signal.call_args_list,
                         [mock.call(signal.SIGTERM), mock.call(signal.SIGHUP)])
        self.assertEqual(handlers, previous)

    def test_ctrl_c_is_not_forwarded(self):
        child = mock.MagicMock()
        child.__enter__.return_value = child
        handlers = {}

        def set_handler(signum, handler):
            old = handlers.get(signum, signal.SIG_DFL)
            handlers[signum] = handler
            return old

        installed = {}

        def wait(timeout=None):
            installed[signal.SIGINT] = handlers[signal.SIGINT]
            handlers[signal.SIGINT](signal.SIGINT, None)
            return 0

        child.wait.side_effect = wait
        with mock.patch("agtbox.sandboxes.base.subprocess.Popen", return_value=child), \
             mock.patch("agtbox.sandboxes.base.signal.signal", side_effect=set_handler), \
             mock.patch.object(FakeSandbox, "build_run_argv", return_value=["fake"]):
            self.assertEqual(FakeSandbox().wait(None), 0)
        child.send_signal.assert_not_called()
        for handler in installed.values():
            # SIG_IGN would be inherited across exec and make the harness ignore Ctrl-C.
            self.assertTrue(callable(handler))

    def test_polls_so_a_signal_during_the_wait_is_forwarded_promptly(self):
        child = mock.MagicMock()
        child.__enter__.return_value = child
        guard = sandbox_base.SignalGuard()
        timeouts = []

        def wait(timeout=None):
            timeouts.append(timeout)
            if len(timeouts) == 1:
                guard._forward(signal.SIGTERM, None)  # arrives while blocked
                raise subprocess.TimeoutExpired("fake", timeout)
            return 0

        child.wait.side_effect = wait
        with mock.patch("agtbox.sandboxes.base.subprocess.Popen", return_value=child), \
             mock.patch.object(FakeSandbox, "build_run_argv", return_value=["fake"]):
            self.assertEqual(FakeSandbox().wait(None, guard=guard), 0)
        child.send_signal.assert_called_once_with(signal.SIGTERM)
        self.assertEqual(len(timeouts), 2)
        self.assertTrue(all(t is not None for t in timeouts))  # never blocks unbounded

    def test_spawn_failure_restores_signal_handlers(self):
        signals = (signal.SIGINT, signal.SIGTERM, signal.SIGHUP)
        before = [signal.getsignal(s) for s in signals]
        with mock.patch("agtbox.sandboxes.base.subprocess.Popen", side_effect=OSError("spawn")), \
             mock.patch.object(FakeSandbox, "build_run_argv", return_value=["fake"]), \
             self.assertRaisesRegex(OSError, "spawn"):
            FakeSandbox().wait(None)
        self.assertEqual([signal.getsignal(s) for s in signals], before)


class ScriptSandbox(FakeSandbox):
    """Runs a Python snippet instead of a real sandbox."""
    def __init__(self, script):
        self.script = script
        self.last_tty = "unset"

    def build_run_argv(self, ctx, cmd=None, tty=None):
        self.last_tty = tty
        return [sys.executable, "-c", self.script]


class Capture(unittest.TestCase):
    def test_capture_pipes_stdin_and_returns_stdout_without_tty(self):
        sandbox = ScriptSandbox("import sys; print(sys.stdin.read().upper(), end='')")
        self.assertEqual(sandbox.capture(None, ["x"], stdin="hello"), (0, "HELLO"))
        self.assertIs(sandbox.last_tty, False)

    def test_capture_without_stdin_reads_devnull(self):
        sandbox = ScriptSandbox("import sys; print(repr(sys.stdin.read()), end='')")
        self.assertEqual(sandbox.capture(None, ["x"]), (0, "''"))

    def test_capture_reports_nonzero_exit(self):
        sandbox = ScriptSandbox("import sys; print('partial'); sys.exit(3)")
        self.assertEqual(sandbox.capture(None, ["x"]), (3, "partial\n"))

    def test_capture_timeout_kills_child(self):
        sandbox = ScriptSandbox("import time; time.sleep(30)")
        start = time.monotonic()
        self.assertEqual(sandbox.capture(None, ["x"], timeout=0.5), (124, ""))
        self.assertLess(time.monotonic() - start, 10)

    def test_capture_timeout_does_not_wait_for_pipe_held_outside_session(self):
        pidfile = tempfile.mktemp()
        script = (
            "import subprocess, sys, time\n"
            "g = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(30)'],"
            " start_new_session=True)\n"
            f"open({pidfile!r}, 'w').write(str(g.pid))\n"
            "time.sleep(30)\n")

        def cleanup():
            try:
                os.kill(int(Path(pidfile).read_text()), signal.SIGKILL)
            except (OSError, ValueError):
                pass
            if os.path.exists(pidfile):
                os.unlink(pidfile)
        self.addCleanup(cleanup)
        sandbox = ScriptSandbox(script)
        start = time.monotonic()
        self.assertEqual(sandbox.capture(None, ["x"], timeout=1), (124, ""))
        self.assertLess(time.monotonic() - start, 10)

    def test_capture_tolerates_invalid_utf8(self):
        sandbox = ScriptSandbox("import sys; sys.stdout.buffer.write(b'\\xff\\xfe[]')")
        code, out = sandbox.capture(None, ["x"])
        self.assertEqual(code, 0)
        self.assertIsInstance(out, str)
        self.assertTrue(out.endswith("[]"))

    def test_capture_runs_in_its_own_session(self):
        sandbox = ScriptSandbox("import os; print(os.getsid(0) == os.getpid(), end='')")
        self.assertEqual(sandbox.capture(None, ["x"]), (0, "True"))

    def test_capture_uses_capture_argv(self):
        sandbox = ScriptSandbox("print('real', end='')")
        sandbox.capture_argv = lambda ctx, cmd: [sys.executable, "-c", "print('hook', end='')"]
        self.assertEqual(sandbox.capture(None, ["x"]), (0, "hook"))

    def test_timeout_runs_the_sandbox_cleanup_with_the_argv(self):
        sandbox = ScriptSandbox("import time; time.sleep(30)")
        seen = []
        sandbox.cleanup_after_timeout = seen.append
        self.assertEqual(sandbox.capture(None, ["x"], timeout=0.5), (124, ""))
        self.assertEqual(seen, [[sys.executable, "-c", "import time; time.sleep(30)"]])

    def test_no_cleanup_when_the_command_finishes(self):
        sandbox = ScriptSandbox("import sys; sys.exit(2)")
        seen = []
        sandbox.cleanup_after_timeout = seen.append
        self.assertEqual(sandbox.capture(None, ["x"], timeout=10), (2, ""))
        self.assertEqual(seen, [])


class Guard(unittest.TestCase):
    def test_pending_signals_go_only_to_a_child_that_takes_them(self):
        guard = sandbox_base.SignalGuard()
        guard._forward(signal.SIGTERM, None)          # no child attached: recorded
        self.assertEqual(guard.pending, [signal.SIGTERM])
        capture_child = mock.Mock()
        guard.attach(capture_child, deliver_pending=False)
        capture_child.send_signal.assert_not_called()  # earlier signals stay for the harness
        guard._forward(signal.SIGHUP, None)           # forwarded AND kept for the harness
        capture_child.send_signal.assert_called_once_with(signal.SIGHUP)
        self.assertEqual(guard.pending, [signal.SIGTERM, signal.SIGHUP])
        guard.detach()
        harness = mock.Mock()
        guard.attach(harness, deliver_pending=True)
        self.assertEqual(harness.send_signal.call_args_list,
                         [mock.call(signal.SIGTERM), mock.call(signal.SIGHUP)])
        self.assertEqual(guard.pending, [])
        guard._forward(signal.SIGTERM, None)          # to the harness only, not recorded
        self.assertEqual(harness.send_signal.call_count, 3)
        self.assertEqual(guard.pending, [])

    def _racing_guard(self):
        """A guard that receives SIGTERM right after the first role/child assignment."""
        class Racing(sandbox_base.SignalGuard):
            armed = False

            def __setattr__(self, name, value):
                super().__setattr__(name, value)
                if self.armed and name in ("child", "_child_is_harness"):
                    super().__setattr__("armed", False)
                    self._forward(signal.SIGTERM, None)
        return Racing()

    def test_signal_during_attach_reaches_harness_exactly_once(self):
        guard = self._racing_guard()
        harness = mock.Mock()
        guard.armed = True
        guard.attach(harness, deliver_pending=True)
        harness.send_signal.assert_called_once_with(signal.SIGTERM)
        self.assertEqual(guard.pending, [])

    def test_signal_during_detach_is_recorded(self):
        guard = self._racing_guard()
        harness = mock.Mock()
        guard.attach(harness, deliver_pending=True)
        guard.armed = True
        guard.detach()
        harness.send_signal.assert_not_called()
        self.assertEqual(guard.pending, [signal.SIGTERM])

    def test_wait_uses_callers_guard_without_restoring_handlers(self):
        child = mock.MagicMock()
        child.__enter__.return_value = child
        child.wait.return_value = 0
        guard = mock.Mock()
        with mock.patch("agtbox.sandboxes.base.subprocess.Popen", return_value=child), \
             mock.patch("agtbox.sandboxes.base.signal.signal") as install, \
             mock.patch.object(FakeSandbox, "build_run_argv", return_value=["fake"]):
            self.assertEqual(FakeSandbox().wait(None, guard=guard), 0)
        install.assert_not_called()
        guard.attach.assert_called_once_with(child, deliver_pending=True)
        guard.detach.assert_called_once_with()

    def _launcher(self, signal_to_send):
        script = """
import sys
from agtbox.sandboxes.base import SignalGuard
from agtbox.sandboxes.bwrap import Bwrap
child = '''
import sys, time
print("ready", file=sys.stderr, flush=True)
time.sleep(1)
print("done")
'''
sandbox = Bwrap()
sandbox.build_run_argv = lambda ctx, cmd=None, tty=None: [sys.executable, "-c", child]
with SignalGuard() as guard:
    code, out = sandbox.capture(None, ["x"], timeout=10, guard=guard)
print(code, out.strip(), flush=True)
"""
        with subprocess.Popen([sys.executable, "-c", script],
                              cwd=Path(__file__).resolve().parents[1],
                              stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                              text=True, start_new_session=True) as launcher:
            try:
                self.assertTrue(select.select([launcher.stderr], [], [], 5)[0])
                self.assertEqual(launcher.stderr.readline(), "ready\n")
                if signal_to_send == signal.SIGINT:
                    os.killpg(launcher.pid, signal.SIGINT)   # what terminal Ctrl-C does
                else:
                    launcher.send_signal(signal_to_send)
                out, err = launcher.communicate(timeout=10)
                return launcher.returncode, out, err
            finally:
                try:
                    os.killpg(launcher.pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
                launcher.wait(timeout=5)

    def test_ctrl_c_during_capture_does_not_interrupt_it(self):
        code, out, err = self._launcher(signal.SIGINT)
        self.assertEqual(code, 0, err)
        self.assertEqual(out, "0 done\n")

    def test_sigterm_during_capture_stops_child_not_launcher(self):
        code, out, err = self._launcher(signal.SIGTERM)
        self.assertEqual(code, 0, err)
        self.assertEqual(out.split()[0], str(-signal.SIGTERM))


class BwrapArgv(unittest.TestCase):
    def _ctx(self):
        from agtbox.harnesses.claude import Claude
        from agtbox.sandboxes.bwrap import Bwrap
        return unit_ctx(Claude(), sandbox_entries=Bwrap().mount_entries(),
                        env=[("HOME", "/h"), ("CLAUDE_CODE_DISABLE_EXPERIMENTAL_BETAS", "1")],
                        volumes=["/rw"], ro_volumes=["/ro"], extra_args=["--resume"])

    def test_tty_argument_is_accepted_and_ignored(self):
        from agtbox.sandboxes.bwrap import Bwrap
        self.assertEqual(Bwrap().build_run_argv(self._ctx(), ["X"], tty=False),
                         Bwrap().build_run_argv(self._ctx(), ["X"]))

    def test_run_argv_locked_down(self):
        from agtbox.sandboxes.bwrap import Bwrap
        argv = Bwrap().build_run_argv(self._ctx())
        for w in ("bwrap", "--clearenv", "/usr", "/etc", "--dev", "--proc",
                  "--die-with-parent", "--unshare-pid"):
            self.assertIn(w, argv)
        self.assertNotIn("--unshare-net", argv)       # network shared
        self.assertNotIn("--tmpfs", argv)             # the home and /tmp are host dirs
        self.assertIn("/app", argv)
        self.assertIn("--chdir", argv)
        self.assertEqual(argv[-1], "--resume")        # extra args last
        self.assertIn("--setenv", argv)

    def test_command_is_bin_then_user_args(self):
        from agtbox.sandboxes.bwrap import Bwrap
        ctx = self._ctx()
        argv = Bwrap().build_run_argv(ctx)
        self.assertEqual(argv[-3:], ["--", ctx.harness.bin, "--resume"])   # claude: no defaults
        self.assertEqual(Bwrap().build_run_argv(ctx, ["X"])[-2:], ["--", "X"])

    @staticmethod
    def _triple(argv, *words):
        for i in range(len(argv) - len(words) + 1):
            if argv[i:i + len(words)] == list(words):
                return i
        raise AssertionError(f"{words} not in {argv}")

    def test_bind_ordering_invariants(self):
        # bwrap mounts stack: a later bind shadows an earlier one. The whole
        # locked-down model rests on this order, so pin it (membership alone would
        # let an alphabetize/reorder pass CI while breaking isolation).
        from agtbox.sandboxes.bwrap import Bwrap
        ctx = self._ctx()
        argv = Bwrap().build_run_argv(ctx)
        t = lambda *w: self._triple(argv, *w)  # noqa: E731
        i_etc = t("--ro-bind", "/etc", "/etc")
        i_passwd = t("--ro-bind", f"{agtbox.core.AGENT_BOX}/passwd", "/etc/passwd")
        i_tmp = t("--bind", ctx.home.tmp_dir, "/tmp")
        i_home = t("--bind", "/box", "/h")
        i_arch = [t("--bind", f"/box/{p}_aarch64", f"/h/{p}") for p in agtbox.core.PER_ARCH_PATHS]
        t("--bind", "/app", "/app")
        i_skill = t("--ro-bind", agtbox.core.SKILL_SRC, "/h/.claude/skills/agent-box")
        t("--bind", "/rw", "/rw")
        t("--ro-bind", "/ro", "/ro")
        self.assertGreater(i_tmp, 0)
        # a parent before anything mounted inside it
        self.assertLess(i_etc, i_passwd)
        self.assertLess(i_home, min(i_arch))
        self.assertLess(i_home, i_skill)

    def test_install_mounts_home_and_arch_binds_only(self):
        from agtbox.sandboxes.bwrap import Bwrap
        ctx = self._ctx()
        captured = {}
        with mock.patch("agtbox.sandboxes.bwrap.subprocess.run",
                        side_effect=lambda argv, **kw: captured.update(argv=argv)), \
             mock.patch("agtbox.sandboxes.bwrap.ensure_identity_files"):
            Bwrap().install(ctx, "SCRIPT", [("HTTPS_PROXY", "http://p"), ("AGT_NPM_PKGS", "x")])
        argv = captured["argv"]
        self.assertEqual(argv[0], "bwrap")
        self.assertIn("HTTPS_PROXY", argv)            # forwarded proxy reaches install
        self.assertEqual(argv[-3:], ["/usr/bin/bash", "-c", "SCRIPT"])
        self._triple(argv, "--bind", "/box", "/h")
        self._triple(argv, "--bind", ctx.home.tmp_dir, "/tmp")
        for p in agtbox.core.PER_ARCH_PATHS:
            self._triple(argv, "--bind", f"/box/{p}_aarch64", f"/h/{p}")
        for gone in ("/app", "/rw", "/ro", agtbox.core.SKILL_SRC, "--tmpfs"):
            self.assertNotIn(gone, argv)


class PodmanArgv(unittest.TestCase):
    def test_tty_false_never_allocates_a_tty(self):
        from unittest import mock

        from agtbox.sandboxes.podman import Podman
        with mock.patch("agtbox.sandboxes.podman.sys.stdin.isatty", return_value=True), \
             mock.patch("agtbox.sandboxes.podman.sys.stdout.isatty", return_value=True):
            argv = Podman().build_run_argv(self._ctx(), ["X"], tty=False)
        self.assertNotIn("-t", argv)
        self.assertIn("-i", argv)

    def _ctx(self):
        from agtbox.harnesses.opencode import Opencode
        return unit_ctx(Opencode(), volumes=["/rw"], ro_volumes=["/ro"],
                        extra_args=["--session", "Y"])

    def test_run_argv(self):
        from unittest import mock

        from agtbox.sandboxes.podman import Podman
        with mock.patch("agtbox.sandboxes.podman.sys.stdin.isatty", return_value=False), \
             mock.patch("agtbox.sandboxes.podman.sys.stdout.isatty", return_value=False):
            argv = Podman().build_run_argv(self._ctx())
        for w in ("podman", "run", "-i", "--rm", "--security-opt", "label=disable"):
            self.assertIn(w, argv)
        self.assertIn("-e", argv)
        self.assertIn("HOME=/h", argv)
        self.assertIn("/box:/h", argv)
        self.assertIn(f"{unit_home().tmp_dir}:/tmp", argv)
        self.assertIn("/box/.local/bin_aarch64:/h/.local/bin", argv)
        self.assertIn("/ro:/ro:ro", argv)
        self.assertIn("agent-box", argv)
        self.assertEqual(argv[-2:], ["--session", "Y"])
        self.assertNotIn("--clearenv", argv)

    def test_mount_order(self):
        from agtbox.sandboxes.podman import Podman
        with mock.patch("agtbox.sandboxes.podman.sys.stdin.isatty", return_value=False):
            argv = Podman().build_run_argv(self._ctx())
        home = argv.index("/box:/h")
        inside = [f"/box/{p}_aarch64:/h/{p}" for p in agtbox.core.PER_ARCH_PATHS]
        inside.append(f"{agtbox.core.SKILL_SRC}:/h/.agents/skills/agent-box:ro")
        for m in inside:
            self.assertLess(home, argv.index(m))
        for m in ("/app:/app", "/rw:/rw", "/ro:/ro:ro", f"{unit_home().tmp_dir}:/tmp"):
            self.assertIn(m, argv)

    def test_install_mounts_home_and_arch_binds_only(self):
        from agtbox.sandboxes.podman import Podman
        ctx = self._ctx()
        with mock.patch("agtbox.sandboxes.podman.subprocess.run") as run:
            Podman().install(ctx, "SCRIPT", [("AGT_NPM_PKGS", "x")])
        argv = run.call_args.args[0]
        self.assertEqual(argv[-4:], ["agent-box", "/usr/bin/bash", "-c", "SCRIPT"])
        self.assertIn("/box:/h", argv)
        self.assertIn(f"{ctx.home.tmp_dir}:/tmp", argv)
        for p in agtbox.core.PER_ARCH_PATHS:
            self.assertIn(f"/box/{p}_aarch64:/h/{p}", argv)
        self.assertIn("AGT_NPM_PKGS=x", argv)
        for word in argv:
            for gone in ("/app", "/rw", "/ro", "skills/agent-box"):
                self.assertNotIn(gone, word)

    def test_default_args_precede_user_args(self):
        from unittest import mock

        from agtbox.sandboxes.podman import Podman
        ctx = self._ctx()
        with mock.patch("agtbox.sandboxes.podman.sys.stdin.isatty", return_value=False), \
             mock.patch("agtbox.sandboxes.podman.sys.stdout.isatty", return_value=False):
            argv = Podman().build_run_argv(ctx)
        self.assertEqual(argv[-4:], [ctx.harness.bin, "--standalone", "--session", "Y"])

    def test_cmd_override_replaces_command(self):
        from unittest import mock

        from agtbox.sandboxes.podman import Podman
        with mock.patch("agtbox.sandboxes.podman.sys.stdin.isatty", return_value=False), \
             mock.patch("agtbox.sandboxes.podman.sys.stdout.isatty", return_value=False):
            argv = Podman().build_run_argv(self._ctx(), ["X", "y"])
        self.assertEqual(argv[-3:], ["agent-box", "X", "y"])

    def test_tty_allocated_only_when_attached(self):
        from unittest import mock

        from agtbox.sandboxes.podman import Podman
        # attached to a terminal -> allocate a TTY (interactive TUIs)
        with mock.patch("agtbox.sandboxes.podman.sys.stdin.isatty", return_value=True), \
             mock.patch("agtbox.sandboxes.podman.sys.stdout.isatty", return_value=True):
            argv = Podman().build_run_argv(self._ctx())
        self.assertIn("-t", argv)
        self.assertIn("-i", argv)
        # not a terminal (pipe/CI) -> no -t, so `bash -- -c ...` works
        with mock.patch("agtbox.sandboxes.podman.sys.stdin.isatty", return_value=False), \
             mock.patch("agtbox.sandboxes.podman.sys.stdout.isatty", return_value=True):
            argv = Podman().build_run_argv(self._ctx())
        self.assertNotIn("-t", argv)
        self.assertIn("-i", argv)

    def test_capture_containers_get_a_unique_name(self):
        from agtbox.sandboxes.podman import Podman
        sandbox = Podman()
        first = sandbox.capture_argv(self._ctx(), ["X"])
        second = sandbox.capture_argv(self._ctx(), ["X"])
        self.assertEqual(first[:2], ["podman", "run"])
        name = first[first.index("--name") + 1]
        self.assertRegex(name, r"^agtbox-capture-[0-9a-f]{16}$")
        self.assertLess(first.index("--name"), first.index("--"))
        self.assertNotEqual(name, second[second.index("--name") + 1])
        self.assertNotIn("-t", first)
        self.assertEqual(first[-2:], ["agent-box", "X"])

    def test_harness_runs_are_not_named(self):
        from agtbox.sandboxes.podman import Podman
        with mock.patch("agtbox.sandboxes.podman.sys.stdin.isatty", return_value=True), \
             mock.patch("agtbox.sandboxes.podman.sys.stdout.isatty", return_value=True):
            argv = Podman().build_run_argv(self._ctx())
        self.assertNotIn("--name", argv)

    def test_timeout_cleanup_removes_the_named_container(self):
        from agtbox.sandboxes.podman import Podman
        sandbox = Podman()
        argv = sandbox.capture_argv(self._ctx(), ["X", "--name", "decoy"])
        name = argv[argv.index("--name") + 1]
        with mock.patch("agtbox.sandboxes.podman.subprocess.run",
                        return_value=subprocess.CompletedProcess([], 0)) as run:
            sandbox.cleanup_after_timeout(argv)
        run.assert_called_once()
        self.assertEqual(run.call_args.args[0],
                         ["podman", "rm", "--force", "--ignore", "--time", "0", name])
        self.assertIsNotNone(run.call_args.kwargs.get("timeout"))

    def test_timeout_cleanup_failure_only_warns(self):
        from agtbox.sandboxes.podman import Podman
        sandbox = Podman()
        argv = sandbox.capture_argv(self._ctx(), ["X"])
        name = argv[argv.index("--name") + 1]
        for effect in (subprocess.CompletedProcess([], 125, stderr="boom"),
                       subprocess.TimeoutExpired(["podman"], 30),
                       FileNotFoundError("podman")):
            with self.subTest(effect=effect), \
                 mock.patch("agtbox.sandboxes.podman.subprocess.run",
                            **({"return_value": effect}
                               if isinstance(effect, subprocess.CompletedProcess)
                               else {"side_effect": effect})), \
                 mock.patch("sys.stderr") as err:
                sandbox.cleanup_after_timeout(argv)
            written = "".join(c.args[0] for c in err.write.call_args_list)
            self.assertIn(f"podman rm -f {name}", written)

    def test_derive_tz_appends_to_ctx_env(self):
        from unittest import mock

        from agtbox.sandboxes.podman import Podman
        ctx = self._ctx()
        with mock.patch("agtbox.sandboxes.podman.os.readlink",
                        return_value="../usr/share/zoneinfo/America/New_York"):
            Podman().derive_tz(ctx)
        self.assertIn(("TZ", "America/New_York"), ctx.env)


# Migrated from test_agtbox.py, retargeted to Podman. Requires these imports at the
# top of test/test_sandboxes.py: `import os, shutil, tempfile, types`,
# `from pathlib import Path`, `from unittest import mock`.
class RefreshCerts(unittest.TestCase):
    def setUp(self):
        from agtbox.sandboxes import podman
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self.addCleanup(setattr, podman, "PROJ_DIR", podman.PROJ_DIR)  # never touch the real repo
        podman.PROJ_DIR = str(self.tmp / "proj")
        self.dst = self.tmp / "proj/container/certs"
        self.addCleanup(os.environ.pop, "AGENT_CERTS_DIR", None)

    def test_copies_crt_skips_dotfiles_and_dirs(self):
        from agtbox.sandboxes.podman import Podman
        src = self.tmp / "src"
        (src / "sub").mkdir(parents=True)
        (src / "company.crt").write_text("x")
        (src / ".hidden.crt").write_text("x")
        (src / "sub/nested.crt").write_text("x")
        os.environ["AGENT_CERTS_DIR"] = str(src)
        Podman().refresh_certs()
        self.assertEqual(sorted(p.name for p in self.dst.iterdir()), ["company.crt"])

    def test_missing_source_is_fine(self):
        from agtbox.sandboxes.podman import Podman
        os.environ["AGENT_CERTS_DIR"] = str(self.tmp / "nope")
        Podman().refresh_certs()   # must not raise
        self.assertTrue(self.dst.is_dir())
        self.assertEqual(list(self.dst.iterdir()), [])


class BuildImage(unittest.TestCase):
    def setUp(self):
        from agtbox.sandboxes import podman
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self.addCleanup(setattr, podman, "PROJ_DIR", podman.PROJ_DIR)
        podman.PROJ_DIR = str(self.tmp)                 # refresh_certs writes here, not the repo
        self.addCleanup(os.environ.pop, "AGENT_CERTS_DIR", None)
        os.environ["AGENT_CERTS_DIR"] = str(self.tmp / "nocerts")
        quiet = mock.patch("sys.stderr", io.StringIO())   # the one-time build notice
        quiet.start()
        self.addCleanup(quiet.stop)

    def _calls(self, fn, image_present):
        from agtbox.sandboxes import podman
        calls = []

        def fake_run(argv, **kw):
            calls.append(list(argv))
            rc = 1 if (argv[:3] == ["podman", "image", "exists"] and not image_present) else 0
            return types.SimpleNamespace(returncode=rc)

        with mock.patch.object(podman.subprocess, "run", fake_run):
            fn()
        return [" ".join(c) for c in calls]

    def test_builds_when_image_absent(self):
        from agtbox.sandboxes.podman import Podman
        cmds = self._calls(Podman().build_image, image_present=False)
        self.assertTrue(any(c.startswith("podman build") for c in cmds))

    def test_skips_build_when_present(self):
        from agtbox.sandboxes.podman import Podman
        cmds = self._calls(Podman().build_image, image_present=True)
        self.assertFalse(any(c.startswith("podman build") for c in cmds))

    def test_rebuild_removes_image_first(self):
        # rebuild logic now lives in Podman.rebuild(), not build_image().
        from agtbox.sandboxes.podman import Podman
        cmds = self._calls(Podman().rebuild, image_present=True)
        self.assertTrue(any("image rm" in c for c in cmds))


class IdentityFiles(unittest.TestCase):
    """bwrap.ensure_identity_files synthesizes passwd/group for LDAP-backed users.
    Reads core.HOME/core.AGENT_BOX and the bwrap module's os/grp -- patch those."""

    def _home(self):
        tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, tmp, ignore_errors=True)
        home = tmp / "home"
        home.mkdir()
        return home

    def test_seeded_from_host_and_append_missing_entries(self):
        from agtbox.sandboxes import bwrap
        home = self._home()
        fake_grp = type("G", (), {})
        groups = {os.getgid(): fake_grp()}
        groups[os.getgid()].gr_name = "primary"
        groups[os.getgid()].gr_gid = os.getgid()
        groups[os.getgid()].gr_mem = []
        extra_gid = os.getgid() + 1
        groups[extra_gid] = fake_grp()
        groups[extra_gid].gr_name = "extra"
        groups[extra_gid].gr_gid = extra_gid
        groups[extra_gid].gr_mem = ["someone"]

        file_data = {"/etc/passwd": "root:x:0:0::/root:/bin/bash\n", "/etc/group": "root:x:0:\n"}
        real_open = open

        def fake_open(path, mode="r", *args, **kwargs):
            if path in file_data:
                return mock_open(read_data=file_data[path])()
            return real_open(path, mode, *args, **kwargs)

        with mock.patch.object(agtbox.core, "HOME", str(home)), \
             mock.patch.object(agtbox.core, "AGENT_BOX", f"{home}/.agent-box"), \
             mock.patch.object(bwrap.os, "getuid", return_value=26158), \
             mock.patch.object(bwrap.os, "getgid", return_value=os.getgid()), \
             mock.patch.object(bwrap.os, "getgroups", return_value=[os.getgid(), extra_gid]), \
             mock.patch.dict(bwrap.os.environ, {"USER": "dejager", "HOME": str(home), "SHELL": "/bin/bash"}, clear=True), \
             mock.patch.object(bwrap.grp, "getgrgid", side_effect=lambda gid: groups[gid]), \
             mock.patch("builtins.open", side_effect=fake_open):
            bwrap.ensure_identity_files()

        passwd_out = Path(f"{home}/.agent-box/passwd").read_text()
        group_out = Path(f"{home}/.agent-box/group").read_text()
        self.assertIn("root:x:0:0::/root:/bin/bash", passwd_out)
        self.assertIn("dejager:x:26158:", passwd_out)
        self.assertEqual(passwd_out.count("dejager:x:26158:"), 1)
        self.assertIn("primary:x:", group_out)
        self.assertIn("extra:x:", group_out)
        self.assertEqual(os.stat(f"{home}/.agent-box").st_mode & 0o777, 0o700)

    def test_files_are_replaced_not_rewritten_in_place(self):
        """A concurrent launch's bind keeps a complete file: never truncate it."""
        from agtbox.sandboxes import bwrap
        home = self._home()
        box = home / ".agent-box"
        box.mkdir(mode=0o700)
        olds = {}
        for name in ("passwd", "group"):
            (box / name).write_text("old:x:1:\n")
            olds[name] = open(box / name)
            self.addCleanup(olds[name].close)
        with mock.patch.object(agtbox.core, "HOME", str(home)), \
             mock.patch.object(agtbox.core, "AGENT_BOX", str(box)):
            bwrap.ensure_identity_files()
        for name, old in olds.items():
            self.assertEqual(old.read(), "old:x:1:\n", name)
            self.assertNotEqual((box / name).read_text(), "old:x:1:\n", name)
        self.assertEqual(sorted(os.listdir(box)), ["group", "passwd"])

    def test_do_not_duplicate_existing_name_entries(self):
        from agtbox.sandboxes import bwrap
        home = self._home()
        group = type("G", (), {})()
        group.gr_name = "primary"
        group.gr_gid = 26158
        group.gr_mem = []

        file_data = {
            "/etc/passwd": "dejager:x:26158:26158::/users/dejager:/bin/bash\n",
            "/etc/group": "primary:x:26158:\n",
        }
        real_open = open

        def fake_open(path, mode="r", *args, **kwargs):
            if path in file_data:
                return mock_open(read_data=file_data[path])()
            return real_open(path, mode, *args, **kwargs)

        with mock.patch.object(agtbox.core, "HOME", str(home)), \
             mock.patch.object(agtbox.core, "AGENT_BOX", f"{home}/.agent-box"), \
             mock.patch.object(bwrap.os, "getuid", return_value=26158), \
             mock.patch.object(bwrap.os, "getgid", return_value=26158), \
             mock.patch.object(bwrap.os, "getgroups", return_value=[26158]), \
             mock.patch.dict(bwrap.os.environ, {"USER": "dejager", "HOME": str(home), "SHELL": "/bin/bash"}, clear=True), \
             mock.patch.object(bwrap.grp, "getgrgid", return_value=group), \
             mock.patch("builtins.open", side_effect=fake_open):
            bwrap.ensure_identity_files()

        passwd_out = Path(f"{home}/.agent-box/passwd").read_text()
        group_out = Path(f"{home}/.agent-box/group").read_text()
        self.assertEqual(passwd_out.count("dejager:x:26158:26158::/users/dejager:/bin/bash"), 1)
        self.assertEqual(group_out.count("primary:x:26158:"), 1)


if __name__ == "__main__":
    unittest.main()


class RoBindFormatting(unittest.TestCase):
    def test_real_sandboxes_emit_read_only_binds(self):
        from agtbox.sandboxes.bwrap import Bwrap
        from agtbox.sandboxes.podman import Podman
        self.assertEqual(Bwrap().fmt_mount(Mount("/d", "ro", "/s")), ["--ro-bind", "/s", "/d"])
        self.assertEqual(Bwrap().fmt_mount(Mount("/d", "rw", "/s")), ["--bind", "/s", "/d"])
        self.assertEqual(Podman().fmt_mount(Mount("/d", "ro", "/s")), ["-v", "/s:/d:ro"])
