import io
import os
import shutil
import signal
import subprocess
import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest import mock
from unittest.mock import mock_open

import agtbox.core
from agtbox.context import RunContext
from agtbox.home import Home
from agtbox.mounts import PROJECT, PROJECT_DIR, SANDBOX, SKILL, Mount, sort_mounts
from agtbox.sandboxes.base import Sandbox


def unit_home():
    return Home(base="/box", arch="aarch64", sandbox_home="/h")


def unit_ctx(harness, sandbox_entries=(), volumes=(), ro_volumes=(), **kw):
    """A RunContext on a fake home /box/aarch64 mounted at /h: the built-in mounts, the
    given sandbox entries, the project /app, the harness's skill, -w and -r,
    sorted as the planner would (no host checks)."""
    home = unit_home()
    builtin = home.mount_entries() + list(sandbox_entries)
    run = builtin + [Mount("/app", "rw", "/app", PROJECT_DIR, "-a")]
    if harness is not None and harness.skills_dir:
        run.append(Mount(f"/h/{harness.skills_dir}/agent-box", "ro", agtbox.core.SKILL_SRC, SKILL))
    run += [Mount(v, "rw", v, PROJECT, "p.json") for v in volumes]
    run += [Mount(v, "ro", v, PROJECT, "p.json") for v in ro_volumes]
    kw.setdefault("env", [("HOME", "/h")])
    kw.setdefault("project_dir", "/app")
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

    def test_bwrap_parent_dirs_only_uncovered_parents_first(self):
        from agtbox.sandboxes.bwrap import parent_dirs
        mounts = sort_mounts([Mount("/usr", "ro", "/usr"), Mount("/mnt/a/proj", "rw", "/mnt/a/proj"),
                              Mount("/h", "rw", "/box"), Mount("/h/x", "ro", "/x"),
                              Mount("/pe/proj5", "ro", "/t"), Mount("/proc", "proc")])
        self.assertEqual(parent_dirs(mounts), ["/mnt", "/mnt/a", "/pe"])

    def test_bwrap_parent_dirs_ends_at_a_double_slash_root(self):
        from agtbox.sandboxes.bwrap import parent_dirs
        self.assertEqual(parent_dirs([Mount("//mnt/a", "ro", "/x")]), ["//mnt"])

    def test_bwrap_creates_parent_dirs_0500_before_the_mounts(self):
        from agtbox.sandboxes.bwrap import Bwrap
        args = Bwrap().base_args([], [Mount("/mnt/a/proj", "rw", "/mnt/a/proj")])
        self.assertEqual(args[1:9], ["--perms", "0500", "--dir", "/mnt",
                                     "--perms", "0500", "--dir", "/mnt/a"])
        self.assertLess(args.index("/mnt/a"), args.index("--bind"))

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
        handlers = {}

        def set_handler(signum, handler):
            old = handlers.get(signum, signal.SIG_DFL)
            handlers[signum] = handler
            return old

        timeouts = []

        def wait(timeout=None):
            timeouts.append(timeout)
            if len(timeouts) == 1:
                handlers[signal.SIGTERM](signal.SIGTERM, None)  # arrives while blocked
                raise subprocess.TimeoutExpired("fake", timeout)
            return 0

        child.wait.side_effect = wait
        with mock.patch("agtbox.sandboxes.base.subprocess.Popen", return_value=child), \
             mock.patch("agtbox.sandboxes.base.signal.signal", side_effect=set_handler), \
             mock.patch.object(FakeSandbox, "build_run_argv", return_value=["fake"]):
            self.assertEqual(FakeSandbox().wait(None), 0)
        child.send_signal.assert_called_once_with(signal.SIGTERM)
        self.assertEqual(len(timeouts), 2)
        self.assertTrue(all(t is not None for t in timeouts))  # never blocks unbounded

    def test_signal_before_the_child_exists_ends_the_launch(self):
        for signum in (signal.SIGTERM, signal.SIGHUP):
            with self.subTest(signum=signum):
                self.check_signal_before_the_child_exists(signum)

    def check_signal_before_the_child_exists(self, signum):
        handlers = {}

        def set_handler(sig, handler):
            old = handlers.get(sig, signal.SIG_DFL)
            handlers[sig] = handler
            return old

        def popen(argv):
            handlers[signum](signum, None)  # lands before Popen returns
            self.fail("the sandbox started after a SIGTERM/SIGHUP")

        with mock.patch("agtbox.sandboxes.base.subprocess.Popen", side_effect=popen), \
             mock.patch("agtbox.sandboxes.base.signal.signal", side_effect=set_handler), \
             mock.patch.object(FakeSandbox, "build_run_argv", return_value=["fake"]), \
             self.assertRaises(SystemExit) as cm:
            FakeSandbox().wait(None)
        self.assertEqual(cm.exception.code, 128 + signum)
        self.assertEqual(handlers[signum], signal.SIG_DFL)  # restored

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
    def test_capture_returns_status_and_stdout_without_tty(self):
        sandbox = ScriptSandbox("print('out', end='')")
        self.assertEqual(sandbox.capture(None, ["x"]), (0, "out"))
        self.assertIs(sandbox.last_tty, False)

    def test_capture_reads_devnull(self):
        sandbox = ScriptSandbox("import sys; print(repr(sys.stdin.read()), end='')")
        self.assertEqual(sandbox.capture(None, ["x"]), (0, "''"))

    def test_capture_reports_nonzero_exit(self):
        sandbox = ScriptSandbox("import sys; print('partial'); sys.exit(3)")
        self.assertEqual(sandbox.capture(None, ["x"]), (3, "partial\n"))

    def test_capture_tolerates_invalid_utf8(self):
        sandbox = ScriptSandbox("import sys; sys.stdout.buffer.write(b'\\xff\\xfe[]')")
        code, out = sandbox.capture(None, ["x"])
        self.assertEqual(code, 0)
        self.assertIsInstance(out, str)
        self.assertTrue(out.endswith("[]"))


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
        t = lambda *w: self._triple(argv, *w)
        i_etc = t("--ro-bind", "/etc", "/etc")
        i_passwd = t("--ro-bind", f"{agtbox.core.AGENT_BOX}/passwd", "/etc/passwd")
        i_tmp = t("--bind", ctx.home.tmp_dir, "/tmp")
        i_home = t("--bind", "/box/aarch64", "/h")
        t("--bind", "/app", "/app")
        i_skill = t("--ro-bind", agtbox.core.SKILL_SRC, "/h/.claude/skills/agent-box")
        t("--bind", "/rw", "/rw")
        t("--ro-bind", "/ro", "/ro")
        self.assertGreater(i_tmp, 0)
        # a parent before anything mounted inside it
        self.assertLess(i_etc, i_passwd)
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
        self._triple(argv, "--bind", "/box/aarch64", "/h")
        self._triple(argv, "--bind", ctx.home.tmp_dir, "/tmp")
        self.assertFalse([w for w in argv if "_aarch64" in w])
        for gone in ("/app", "/rw", "/ro", agtbox.core.SKILL_SRC, "--tmpfs"):
            self.assertNotIn(gone, argv)


class MicroVMArgv(unittest.TestCase):
    def test_krun_is_used_for_launch_install_and_arch_probe(self):
        from agtbox.harnesses.bash import Bash
        from agtbox.sandboxes.krun import Krun

        sandbox = Krun()
        ctx = unit_ctx(Bash(), volumes=["/extra"])
        launch = sandbox.build_run_argv(ctx, tty=True)
        with mock.patch("agtbox.sandboxes.podman.subprocess.run") as run:
            sandbox.install(ctx, "SCRIPT", ctx.env)
            install = run.call_args.args[0]
            sandbox.install_machine()
            probe = run.call_args.args[0]
        for argv in (launch, install, probe):
            self.assertEqual(argv[:3], ["podman", "--remote=false", "run"])
            self.assertIn("--runtime=krun", argv)
        self.assertIn("-t", launch)
        self.assertIn("/extra:/extra", launch)
        self.assertNotIn("/extra:/extra", install)
        self.assertEqual(probe[-2:], ["uname", "-m"])

    def test_container_renders_mounts_and_masks_for_a_nonroot_guest(self):
        from agtbox.harnesses.bash import Bash
        from agtbox.sandboxes.container import Container

        ctx = unit_ctx(Bash())
        ctx.mounts += [Mount("/app/data", "ro", "/source"),
                       Mount("/app/private", "ro", "/placeholder", hidden=True)]
        with mock.patch("agtbox.sandboxes.container.os.getuid", return_value=501), \
             mock.patch("agtbox.sandboxes.container.os.getgid", return_value=20):
            argv = Container().build_run_argv(ctx, ["bash", "-c", "true"], tty=False)
        self.assertEqual(argv[:3], ["container", "run", "--rm"])
        self.assertEqual(argv[argv.index("--user") + 1], "501:20")
        self.assertLess(argv.index("/app:/app"), argv.index("/source:/app/data:ro"))
        self.assertEqual(argv[argv.index("--masked-path") + 1], "/app/private")
        self.assertNotIn("/placeholder:/app/private:ro", argv)
        self.assertNotIn("--security-opt", argv)
        self.assertNotIn("-t", argv)
        self.assertEqual(argv[-4:], ["localhost/agent-box:latest", "bash", "-c", "true"])

    def test_automatic_order_prefers_bwrap_then_container_then_podman(self):
        from agtbox.cli import resolve_sandbox
        from agtbox.discovery import discover_sandboxes
        from agtbox.sandboxes.bwrap import Bwrap
        from agtbox.sandboxes.container import Container
        from agtbox.sandboxes.krun import Krun
        from agtbox.sandboxes.podman import Podman

        sandboxes = discover_sandboxes()
        with mock.patch.object(Container, "is_available", return_value=True) as container, \
             mock.patch.object(Krun, "is_available", return_value=True), \
             mock.patch.object(Bwrap, "is_available", return_value=True) as bwrap, \
             mock.patch.object(Podman, "is_available", return_value=True):
            self.assertIs(type(resolve_sandbox(None, sandboxes)), Bwrap)
            container.assert_not_called()
            bwrap.return_value = False
            self.assertIs(type(resolve_sandbox(None, sandboxes)), Container)
            container.return_value = False
            self.assertIs(type(resolve_sandbox(None, sandboxes)), Podman)
            self.assertIsInstance(resolve_sandbox("krun", sandboxes), Krun)

    def test_container_requires_a_supported_cli_and_running_service(self):
        from agtbox.sandboxes import container

        for version, status, available in (
            ("1.2.9", 0, False),
            ("1.3.0", 0, True),
            ("1.10.0", 1, False),
            ("1.10.0", 0, True),
        ):
            with self.subTest(version=version, status=status), \
                 mock.patch.object(container.sys, "platform", "darwin"), \
                 mock.patch.object(container.core, "ARCH", "aarch64"), \
                 mock.patch.object(container.shutil, "which", return_value="/opt/homebrew/bin/container"), \
                 mock.patch.object(container.subprocess, "run", side_effect=[
                     subprocess.CompletedProcess([], 0, f"container CLI version {version} (build: release)"),
                     subprocess.CompletedProcess([], status),
                 ]):
                self.assertEqual(container.Container.is_available(), available)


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
        self.assertIn("/box/aarch64:/h", argv)
        self.assertIn(f"{unit_home().tmp_dir}:/tmp", argv)
        self.assertFalse([w for w in argv if "_aarch64" in w])
        self.assertIn("/ro:/ro:ro", argv)
        self.assertIn("agent-box", argv)
        self.assertEqual(argv[-2:], ["--session", "Y"])
        self.assertNotIn("--clearenv", argv)

    def test_mount_order(self):
        from agtbox.sandboxes.podman import Podman
        with mock.patch("agtbox.sandboxes.podman.sys.stdin.isatty", return_value=False):
            argv = Podman().build_run_argv(self._ctx())
        home = argv.index("/box/aarch64:/h")
        inside = [f"{agtbox.core.SKILL_SRC}:/h/.agents/skills/agent-box:ro"]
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
        self.assertIn("/box/aarch64:/h", argv)
        self.assertIn(f"{ctx.home.tmp_dir}:/tmp", argv)
        self.assertFalse([w for w in argv if "_aarch64" in w])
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

    def test_derive_tz_appends_to_ctx_env(self):
        from unittest import mock

        from agtbox.sandboxes.podman import Podman
        ctx = self._ctx()
        with mock.patch("agtbox.sandboxes.podman.os.readlink",
                        return_value="../usr/share/zoneinfo/America/New_York"):
            Podman().derive_tz(ctx)
        self.assertIn(("TZ", "America/New_York"), ctx.env)

    def test_derive_tz_keeps_a_configured_tz(self):
        from unittest import mock

        from agtbox.sandboxes.podman import Podman
        ctx = self._ctx()
        ctx.env.append(("TZ", "UTC"))
        with mock.patch("agtbox.sandboxes.podman.os.readlink",
                        return_value="../usr/share/zoneinfo/America/New_York"):
            Podman().derive_tz(ctx)
        self.assertEqual([v for k, v in ctx.env if k == "TZ"], ["UTC"])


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
        home = mock.patch("agtbox.core.HOME", str(self.tmp))
        home.start()
        self.addCleanup(home.stop)

    def test_copies_crt_skips_dotfiles_and_dirs(self):
        from agtbox.sandboxes.podman import Podman
        src = self.tmp / ".local/share/certs"
        (src / "sub").mkdir(parents=True)
        (src / "company.crt").write_text("x")
        (src / ".hidden.crt").write_text("x")
        (src / "sub/nested.crt").write_text("x")
        Podman().refresh_certs()
        self.assertEqual(sorted(p.name for p in self.dst.iterdir()), ["company.crt"])

    def test_missing_source_is_fine(self):
        from agtbox.sandboxes.podman import Podman
        Podman().refresh_certs()   # no ~/.local/share/certs: must not raise
        self.assertTrue(self.dst.is_dir())
        self.assertEqual(list(self.dst.iterdir()), [])


class BuildImage(unittest.TestCase):
    def setUp(self):
        from agtbox.sandboxes import podman
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self.addCleanup(setattr, podman, "PROJ_DIR", podman.PROJ_DIR)
        podman.PROJ_DIR = str(self.tmp)                 # refresh_certs writes here, not the repo
        home = mock.patch("agtbox.core.HOME", str(self.tmp / "nohome"))  # no certs
        home.start()
        self.addCleanup(home.stop)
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

    def test_rebuild_pulls_the_base_and_keeps_the_image(self):
        from agtbox.sandboxes.podman import Podman
        cmds = self._calls(Podman().rebuild, image_present=True)
        build = (f"podman build --pull=always -t agent-box -f {self.tmp}/container/Containerfile "
                 f"{self.tmp}/container")
        self.assertEqual([c for c in cmds if c.startswith("podman build")], [build])
        self.assertFalse(any("image rm" in c for c in cmds))

    def test_rebuild_then_prepare_builds_once(self):
        from agtbox.sandboxes.podman import Podman
        p = Podman()
        cmds = self._calls(lambda: (p.rebuild(), p.build_image()), image_present=True)
        self.assertEqual(sum(c.startswith("podman build") for c in cmds), 1)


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
            olds[name] = open(box / name)  # noqa: SIM115 -- held open across the call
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
