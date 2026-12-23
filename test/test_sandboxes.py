import contextlib
import io
import os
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
    def env_data(self, pairs):
        return b""
    def env_args(self, fd):
        return []
    def mount_entries(self):
        return []
    def fmt_mount(self, m):
        return [f"B:{m.src}>{m.dst}{':ro' if m.kind == 'ro' else ''}"]
    def build_run_argv(self, ctx, cmd=None, tty=None):
        self.last_tty = tty
        return ["fake", *self.mount_args(ctx.mounts), "--", *(cmd or self.command(ctx))]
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
        args = Bwrap().base_args([Mount("/mnt/a/proj", "rw", "/mnt/a/proj")])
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
        self.assertEqual(out[1:-2], [f"B:{m.src}>{m.dst}{':ro' if m.kind == 'ro' else ''}"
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
             mock.patch.object(FakeSandbox, "build_run_argv", return_value=["fake", "--"]):
            self.assertEqual(FakeSandbox().wait(unit_ctx(None)), 128 + signal.SIGTERM)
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
             mock.patch.object(FakeSandbox, "build_run_argv", return_value=["fake", "--"]):
            self.assertEqual(FakeSandbox().wait(unit_ctx(None)), 0)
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
             mock.patch.object(FakeSandbox, "build_run_argv", return_value=["fake", "--"]):
            self.assertEqual(FakeSandbox().wait(unit_ctx(None)), 0)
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

        def popen(argv, **kw):
            handlers[signum](signum, None)  # lands before Popen returns
            self.fail("the sandbox started after a SIGTERM/SIGHUP")

        with mock.patch("agtbox.sandboxes.base.subprocess.Popen", side_effect=popen), \
             mock.patch("agtbox.sandboxes.base.signal.signal", side_effect=set_handler), \
             mock.patch.object(FakeSandbox, "build_run_argv", return_value=["fake", "--"]), \
             self.assertRaises(SystemExit) as cm:
            FakeSandbox().wait(unit_ctx(None))
        self.assertEqual(cm.exception.code, 128 + signum)
        self.assertEqual(handlers[signum], signal.SIG_DFL)  # restored

    def test_spawn_failure_restores_signal_handlers(self):
        signals = (signal.SIGINT, signal.SIGTERM, signal.SIGHUP)
        before = [signal.getsignal(s) for s in signals]
        with mock.patch("agtbox.sandboxes.base.subprocess.Popen", side_effect=OSError("spawn")), \
             mock.patch.object(FakeSandbox, "build_run_argv", return_value=["fake", "--"]), \
             self.assertRaisesRegex(OSError, "spawn"):
            FakeSandbox().wait(unit_ctx(None))
        self.assertEqual([signal.getsignal(s) for s in signals], before)


class ScriptSandbox(FakeSandbox):
    """Runs a Python snippet instead of a real sandbox."""
    def __init__(self, script):
        self.script = script
        self.last_tty = "unset"

    def build_run_argv(self, ctx, cmd=None, tty=None):
        self.last_tty = tty
        return [sys.executable, "-c", self.script, "--"]


class Capture(unittest.TestCase):
    def test_capture_returns_status_and_stdout_without_tty(self):
        sandbox = ScriptSandbox("print('out', end='')")
        self.assertEqual(sandbox.capture(unit_ctx(None), ["x"]), (0, "out"))
        self.assertIs(sandbox.last_tty, False)

    def test_capture_reads_devnull(self):
        sandbox = ScriptSandbox("import sys; print(repr(sys.stdin.read()), end='')")
        self.assertEqual(sandbox.capture(unit_ctx(None), ["x"]), (0, "''"))

    def test_capture_reports_nonzero_exit(self):
        sandbox = ScriptSandbox("import sys; print('partial'); sys.exit(3)")
        self.assertEqual(sandbox.capture(unit_ctx(None), ["x"]), (3, "partial\n"))

    def test_capture_tolerates_invalid_utf8(self):
        sandbox = ScriptSandbox("import sys; sys.stdout.buffer.write(b'\\xff\\xfe[]')")
        code, out = sandbox.capture(unit_ctx(None), ["x"])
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
        self.assertNotIn("--setenv", argv)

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
        self.assertIn("--args", argv)
        self.assertNotIn("http://p", argv)
        self.assertEqual(argv[-3:], ["/usr/bin/bash", "-c", "SCRIPT"])
        self._triple(argv, "--bind", "/box/aarch64", "/h")
        self._triple(argv, "--bind", ctx.home.tmp_dir, "/tmp")
        self.assertFalse([w for w in argv if "_aarch64" in w])
        for gone in ("/app", "/rw", "/ro", agtbox.core.SKILL_SRC, "--tmpfs"):
            self.assertNotIn(gone, argv)


class MicroVMArgv(unittest.TestCase):
    def test_container_is_used_for_launch_install_and_arch_probe(self):
        from agtbox.harnesses.bash import Bash
        from agtbox.sandboxes.container import Container

        sandbox = Container()
        ctx = unit_ctx(Bash(), volumes=["/extra"])
        launch = sandbox.build_run_argv(ctx, tty=True)
        with mock.patch.object(sandbox, "_execute") as run:
            sandbox.install(ctx, "SCRIPT", [("TOKEN", "sk-secret")])
            install, fd = run.call_args.args[0], run.call_args.kwargs["pass_fds"][0]
            sandbox.install_machine()
            probe = run.call_args.args[0]
            run.return_value.returncode = 0
            sandbox.capture(ctx, ["true"])
            capture = run.call_args.args[0]
            ctx.harness.setup_args = ("setup",)
            sandbox.run_setup(ctx)
            setup = run.call_args.args[0]
        names = {argv[argv.index("--name") + 1] for argv in (launch, install, probe, capture, setup)}
        self.assertEqual(len(names), 5)
        user = f"{os.getuid()}:{os.getgid()}"
        for argv in (launch, install, probe):
            self.assertEqual(argv[:3], ["container", "run", "--rm"])
            self.assertEqual(argv[argv.index("--user") + 1], user)
            self.assertNotIn("--security-opt", argv)
        self.assertIn("-t", launch)
        self.assertIn("/extra:/extra", launch)
        self.assertNotIn("/extra:/extra", install)
        self.assertEqual(install[install.index("--env-file") + 1], f"/dev/fd/{fd}")
        self.assertNotIn("sk-secret", " ".join(install))
        self.assertEqual(probe[-2:], ["uname", "-m"])

    def test_container_network_overrides_are_optional(self):
        from agtbox.sandboxes.container import Container
        from agtbox.sandboxes.podman import Podman

        sandbox = Container()
        with mock.patch.dict(os.environ, AGTBOX_CONTAINER_NETWORK="", AGTBOX_CONTAINER_DNS=""):
            argv = sandbox._run_argv([], ["true"])
            self.assertNotIn("--network", argv)
            self.assertNotIn("--dns", argv)
            os.environ.update(AGTBOX_CONTAINER_NETWORK="work", AGTBOX_CONTAINER_DNS="192.0.2.1")
            argv = sandbox._run_argv([], ["true"])
            self.assertEqual(argv[argv.index("--network") + 1], "work")
            self.assertEqual(argv[argv.index("--dns") + 1], "192.0.2.1")
            with mock.patch.object(Podman, "_build") as build:
                sandbox._build("--pull")
                self.assertEqual(build.call_args.args[:3], ("--pull", "--dns", "192.0.2.1"))
                self.assertNotIn("--network", build.call_args.args)
            os.environ["AGTBOX_CONTAINER_DNS"] = "bad"
            with self.assertRaisesRegex(SystemExit, "AGTBOX_CONTAINER_DNS"):
                sandbox._run_argv([], ["true"])

    def test_container_refuses_every_line_break_its_env_file_would_split_on(self):
        from agtbox.sandboxes.container import Container

        for c in "\n\v\f\r\x85\u2028\u2029":
            with self.subTest(c=c), self.assertRaisesRegex(SystemExit, "TOKEN has a line break") as cm:
                Container().env_data([("TOKEN", f"sk-secret{c}HOME")])
            self.assertIn("which container can't pass", str(cm.exception))
            self.assertNotIn("sk-secret", str(cm.exception))
        self.assertEqual(Container().env_data([("A", " é#\t")]), "A= é#\t\n".encode())

    def test_container_renders_mounts(self):
        from agtbox.harnesses.bash import Bash
        from agtbox.sandboxes.container import Container

        ctx = unit_ctx(Bash())
        ctx.mounts.append(Mount("/app/data", "ro", "/source"))
        argv = Container().build_run_argv(ctx, ["bash", "-c", "true"], tty=False)
        self.assertLess(argv.index("/app:/app"), argv.index("/source:/app/data:ro"))
        self.assertNotIn("-t", argv)
        self.assertEqual(argv[-4:], ["localhost/agent-box:latest", "bash", "-c", "true"])

    def test_container_gets_half_of_the_memory(self):
        from agtbox.sandboxes.container import Container

        with mock.patch("agtbox.sandboxes.container.os.sysconf",
                        side_effect={"SC_PHYS_PAGES": 1 << 20, "SC_PAGE_SIZE": 16384}.get):
            argv = Container()._run_argv([], ["true"])
        self.assertEqual(argv[argv.index("--memory") + 1], "8192M")

    def test_container_refuses_file_mounts_it_would_break(self):
        from agtbox.sandboxes.container import Container

        with tempfile.TemporaryDirectory() as t:
            for f in ("a", "b"):
                Path(t, f).touch()
            os.mkdir(f"{t}/sub")
            Path(t, "sub/c").touch()
            folder, a, b, c = (Mount(f"/{n or 'top'}", "ro", f"{t}/{n}".rstrip("/")) for n in ("", "a", "b", "sub/c"))
            writable = Mount("/b", "rw", f"{t}/b")
            for bad in ([folder, a], [a, folder], [a, writable]):
                with self.subTest(bad=bad), self.assertRaisesRegex(SystemExit, "Apple Container can't mount the file"):
                    Container().check_mounts(bad)
            missing = Mount("/m", "rw", f"{t}/missing")
            for good in ([a, b], [folder, c], [folder, missing], [Mount("/dev", "dev", ""), a]):
                with self.subTest(good=good):
                    Container().check_mounts(good)

    def test_container_vm_is_stopped_when_its_launch_is_ended(self):
        # Like Apple's client on a terminal: dies on a hangup, ignores SIGTERM,
        # and returns when the VM is gone. Like Apple's service: the boot goes on
        # without the client, `stop` does nothing until the VM runs, and `delete`
        # waits for the boot but refuses a running VM.
        stub = """#!/bin/bash
cd "$STUB"; echo "$*" >> log
case $1 in
  stop) [ -e running ] && touch gone; exit 0 ;;
  delete) [ -e gone ] || [ -e running ] && exit 1
          while [ ! -e booted ]; do sleep 0.05; done; touch gone ;;
  inspect) [ ! -e gone ] ;;
  run) trap '' TERM
       [ -n "$EXIT" ] && touch gone started && exit "$EXIT"
       if [ "$BOOT" ]; then (trap '' HUP; sleep "$BOOT"; touch booted) & touch started; else touch booted; fi
       while [ ! -e booted ]; do sleep 0.05; done
       [ -e gone ] && exit 1
       touch running started
       while [ ! -e gone ]; do sleep 0.05; done; exit 143 ;;
esac
"""
        code = ("import types; from agtbox.sandboxes.container import Container; "
                "h = types.SimpleNamespace(bin='x', default_args=()); "
                "Container().run(types.SimpleNamespace(env=[], mounts=[], project_dir='/', harness=h, extra_args=()))")
        for how, status in (("hangup", 129), ("terminate", 143),
                            ("hangup in boot", 129), ("terminate in boot", 143), ("client killed", 137), ("0", 0), ("3", 3)):
            with self.subTest(how=how), tempfile.TemporaryDirectory() as t:
                Path(t, "container").write_text(stub)
                Path(t, "container").chmod(0o755)
                env = {**os.environ, "PATH": f"{t}:{os.environ['PATH']}", "STUB": t,
                       "BOOT": "1" if "boot" in how else "",
                       "EXIT": how if how.isdigit() else ""}
                with subprocess.Popen([sys.executable, "-c", code], env=env, start_new_session=True,
                                      stdin=subprocess.DEVNULL, cwd=Path(__file__).parents[1]) as p, \
                        contextlib.ExitStack() as cleanup:
                    cleanup.callback(lambda: p.poll() is None and os.killpg(p.pid, signal.SIGKILL))
                    deadline = time.monotonic() + 10
                    while not Path(t, "started").exists() and time.monotonic() < deadline:
                        time.sleep(0.01)
                    if how.startswith("hangup"):
                        os.killpg(p.pid, signal.SIGHUP)
                    elif how.startswith("terminate"):
                        p.send_signal(signal.SIGTERM)
                    elif how == "client killed":
                        subprocess.run(["pkill", "-KILL", "-P", str(p.pid)], check=True)
                    self.assertEqual(p.wait(timeout=10), status)
                self.assertTrue(Path(t, "gone").exists())
                log = Path(t, "log").read_text().splitlines()
                name = log[0].split()[log[0].split().index("--name") + 1]
                if how == "0":
                    self.assertEqual(len(log), 1)
                else:
                    self.assertEqual(set(log[1:]), {f"{c} {name}" for c in ("stop", "delete", "inspect")})

    def test_container_warns_when_its_vm_does_not_go_away(self):
        from agtbox.sandboxes import container

        err = io.StringIO()
        with mock.patch.object(container.Container, "_control", return_value=0), \
                mock.patch.object(container, "time") as clock, contextlib.redirect_stderr(err):
            clock.monotonic.side_effect = range(100)
            container.Container()._cleanup("vm-name", interrupted=False)
        self.assertIn("container inspect vm-name", err.getvalue())

    def test_automatic_order_skips_container_even_without_podman(self):
        from agtbox.cli import resolve_sandbox
        from agtbox.discovery import discover_sandboxes
        from agtbox.sandboxes.bwrap import Bwrap
        from agtbox.sandboxes.container import Container
        from agtbox.sandboxes.podman import Podman

        sandboxes = discover_sandboxes()
        with mock.patch.object(Container, "is_available", return_value=True) as container, \
             mock.patch.object(Bwrap, "is_available", return_value=True) as bwrap, \
             mock.patch.object(Podman, "is_available", return_value=True):
            self.assertIs(type(resolve_sandbox(None, sandboxes)), Bwrap)
            container.assert_not_called()
            bwrap.return_value = False
            self.assertIs(type(resolve_sandbox(None, sandboxes)), Podman)
            with mock.patch.object(Podman, "is_available", return_value=False):
                self.assertIsNone(resolve_sandbox(None, sandboxes, required=False))
            container.assert_not_called()
            self.assertIs(type(resolve_sandbox("container", sandboxes)), Container)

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
        self.assertNotIn("HOME=/h", argv)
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
        self.assertEqual(argv[-3:], ["/usr/bin/bash", "-c", "SCRIPT"])
        self.assertIn("/box/aarch64:/h", argv)
        self.assertIn(f"{ctx.home.tmp_dir}:/tmp", argv)
        self.assertFalse([w for w in argv if "_aarch64" in w])
        self.assertIn("--env-file", argv)
        self.assertNotIn("AGT_NPM_PKGS=x", argv)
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


class RefreshCerts(unittest.TestCase):
    # Public Amazon Root CA 3. Do not depend on the host's trust store.
    CA = """-----BEGIN CERTIFICATE-----
MIIBtjCCAVugAwIBAgITBmyf1XSXNmY/Owua2eiedgPySjAKBggqhkjOPQQDAjA5
MQswCQYDVQQGEwJVUzEPMA0GA1UEChMGQW1hem9uMRkwFwYDVQQDExBBbWF6b24g
Um9vdCBDQSAzMB4XDTE1MDUyNjAwMDAwMFoXDTQwMDUyNjAwMDAwMFowOTELMAkG
A1UEBhMCVVMxDzANBgNVBAoTBkFtYXpvbjEZMBcGA1UEAxMQQW1hem9uIFJvb3Qg
Q0EgMzBZMBMGByqGSM49AgEGCCqGSM49AwEHA0IABCmXp8ZBf8ANm+gBG1bG8lKl
ui2yEujSLtf6ycXYqm0fc4E7O5hrOXwzpcVOho6AF2hiRVd9RFgdszflZwjrZt6j
QjBAMA8GA1UdEwEB/wQFMAMBAf8wDgYDVR0PAQH/BAQDAgGGMB0GA1UdDgQWBBSr
ttvXBp43rDCGB5Fwx5zEGbF4wDAKBggqhkjOPQQDAgNJADBGAiEA4IWSoxe3jfkr
BqWTrBqYaGFy+uGh0PsceGCmQ5nFuMQCIQCcAu/xlJyzlvnrxir4tiz+OpAUFteM
YyRIHN8wfdVoOw==
-----END CERTIFICATE-----
"""
    # Self-signed for this test: a CA, and a server certificate (CA:FALSE).
    CA2 = """-----BEGIN CERTIFICATE-----
MIIBjzCCATWgAwIBAgIUQWFF+P59lincdvbrZIDN1KogmjAwCgYIKoZIzj0EAwIw
HDEaMBgGA1UEAwwRQWdlbnQgQm94IHRlc3QgQ0EwIBcNMjYxMjIzMDMxNzI2WhgP
MjEyNjExMjkwMzE3MjZaMBwxGjAYBgNVBAMMEUFnZW50IEJveCB0ZXN0IENBMFkw
EwYHKoZIzj0CAQYIKoZIzj0DAQcDQgAE2gJW4M6v585bHjLvLQ0A6PfdHrw/0LhF
LZYN6y+JmJH4RPg2wtWZF7uNNs7YEFr6rF50eEA4y02PaTHXfR5PeqNTMFEwHQYD
VR0OBBYEFJ1NTu+B+gzGiZ8W5JpcSulFrBd+MB8GA1UdIwQYMBaAFJ1NTu+B+gzG
iZ8W5JpcSulFrBd+MA8GA1UdEwEB/wQFMAMBAf8wCgYIKoZIzj0EAwIDSAAwRQIg
RUOwVEmDPXGfXz7rfXYAr3v6blyS83aJT9KLpAHwDRACIQDLSTeptiEA29clhU2X
IT+herOLW58R+O9vsQ7HVT+35g==
-----END CERTIFICATE-----
"""
    SERVER = """-----BEGIN CERTIFICATE-----
MIIBfzCCASagAwIBAgIUDDjm5zAQhi6qEtGk1zT4PyfAtvwwCgYIKoZIzj0EAwIw
FjEUMBIGA1UEAwwLdGVzdC1zZXJ2ZXIwIBcNMjYxMjIzMDMxNzI2WhgPMjEyNjEx
MjkwMzE3MjZaMBYxFDASBgNVBAMMC3Rlc3Qtc2VydmVyMFkwEwYHKoZIzj0CAQYI
KoZIzj0DAQcDQgAEa5pPwYUp4UAKQS2kiy714iLqXP0hE37qXriWMNYCya14Vk+V
Q89Tyryj9+VjEOTOmha0PqNuG9NNKiv5MHBYYaNQME4wHQYDVR0OBBYEFBso7Fhx
Oes7IdrsnYwJit+faBZ0MB8GA1UdIwQYMBaAFBso7FhxOes7IdrsnYwJit+faBZ0
MAwGA1UdEwEB/wQCMAAwCgYIKoZIzj0EAwIDRwAwRAIgbKpmCFZ218HLoCnz8qbU
4KSVpJDWr2uT7A+PilbTQqACIFDvwxZ6AoXfbvRb0Qlf3Y8sEdo2ttZkmZ3dPXOt
Pi0D
-----END CERTIFICATE-----
"""

    def setUp(self):
        from agtbox.sandboxes.podman import Podman
        self.podman = Podman()
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self.src = self.tmp / ".local/share/certs"
        self.src.mkdir(parents=True)
        home = mock.patch("agtbox.core.HOME", str(self.tmp))
        home.start()
        self.addCleanup(home.stop)

    def stage(self):
        """Run stage_certs; return the staged files' contents and the warnings."""
        from agtbox.sandboxes.podman import stage_certs
        dst = self.tmp / "staged"
        shutil.rmtree(dst, ignore_errors=True)
        with mock.patch("sys.stderr", io.StringIO()) as err:
            stage_certs(dst)
        return [p.read_text() for p in sorted(dst.iterdir())], err.getvalue()

    def test_fresh_cert_context_per_build(self):
        cert = self.src / "company.crt"
        cert.write_text(self.CA)
        contexts = []

        def inspect(argv, **kw):
            root = Path(argv[-1])
            contexts.append(root)
            self.assertEqual({p.name for p in root.iterdir()}, {"certs", "Containerfile"})
            staged = [p.read_text() for p in (root / "certs").iterdir()]
            self.assertEqual(staged, [self.CA] if cert.exists() else [])

        with mock.patch("subprocess.run", inspect):
            self.podman._build()
            cert.unlink()
            self.podman._build()
        self.assertEqual(len(contexts), 2)
        self.assertFalse(any(p.exists() for p in contexts))

    def test_links_are_followed(self):
        real = self.tmp / "dotfiles"
        real.mkdir()
        (real / "ca").write_text(self.CA)
        (self.src / "link.crt").symlink_to(real / "ca")
        self.assertEqual(self.stage(), ([self.CA], ""))
        (self.src / "link.crt").rename(real / "link.crt")
        (real / "ca").rename(real / "ca.crt")
        (real / "link.crt").unlink()
        self.src.rmdir()
        self.src.symlink_to(real)  # the dir itself is a link
        self.assertEqual(self.stage(), ([self.CA], ""))

    def test_only_valid_ca_certificates_are_taken(self):
        key = "-----BEGIN PRIVATE KEY-----\nc2VjcmV0\n-----END PRIVATE KEY-----\n"
        malformed = "-----BEGIN CERTIFICATE-----\nAAAA\n-----END CERTIFICATE-----\n"
        (self.src / "bundle.crt").write_text(
            f"\ufeffsubject=x\r\n{key}{self.CA2}\n{malformed}{self.CA}{self.CA}")
        staged, err = self.stage()
        self.assertEqual(sorted(staged), sorted([self.CA, self.CA2]))
        self.assertEqual(err.count("warning"), 1)
        self.assertRegex(err, "certificate 2 in .*bundle.crt: not a valid CA certificate")

    def test_unterminated_certificates_do_not_hide_a_valid_ca(self):
        bad = "-----BEGIN CERTIFICATE-----\nAAAA\n"
        (self.src / "bundle.crt").write_text(bad + self.CA + bad)
        staged, err = self.stage()
        self.assertEqual(staged, [self.CA])
        self.assertIn("certificate 1 in", err)
        self.assertIn("certificate 3 in", err)

    def test_a_server_certificate_is_skipped(self):
        (self.src / "server.crt").write_text(self.SERVER)
        staged, err = self.stage()
        self.assertEqual(staged, [])
        self.assertIn("certificate 1", err)

    def test_everything_skipped_is_named_without_contents(self):
        (self.src / "company.pem").write_text("secret")
        (self.src / "der.crt").write_bytes(b"\x30\x82secret")
        (self.src / "dir.crt").mkdir()
        (self.src / "gone.crt").symlink_to(self.tmp / "missing")
        os.mkfifo(self.src / "fifo.crt")
        (self.src / ".hidden.crt").write_text("secret")
        staged, err = self.stage()
        self.assertEqual(staged, [])
        for name in ("company.pem", "der.crt", "dir.crt", "gone.crt", "fifo.crt"):
            self.assertIn(name, err)
        self.assertEqual(err.count("warning"), 5)
        self.assertNotIn("secret", err)
        self.assertNotIn(".hidden", err)

    def test_unreadable_file_warns(self):
        (self.src / "a.crt").write_text(self.CA)
        with mock.patch.object(Path, "read_bytes", side_effect=PermissionError(13, "Permission denied")):
            staged, err = self.stage()
        self.assertEqual(staged, [])
        self.assertIn("a.crt: Permission denied", err)

    def test_missing_source_is_fine_but_a_dangling_link_warns(self):
        self.src.rmdir()
        self.assertEqual(self.stage(), ([], ""))
        self.src.symlink_to(self.tmp / "missing")
        self.assertIn("certs: No such file", self.stage()[1])

    def test_launcher_needs_no_ssl_module(self):
        code = ("import sys; sys.modules['ssl'] = sys.modules['_ssl'] = None\n"
                "from agtbox.discovery import discover_sandboxes; discover_sandboxes()")
        subprocess.run([sys.executable, "-c", code], check=True,
                       env={**os.environ, "PYTHONPATH": str(Path(agtbox.core.__file__).parents[1])})


class BuildImage(unittest.TestCase):
    def setUp(self):
        from agtbox.sandboxes import podman
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self.addCleanup(setattr, podman, "PROJ_DIR", podman.PROJ_DIR)
        podman.PROJ_DIR = str(self.tmp)
        (self.tmp / "container").mkdir()
        (self.tmp / "container/Containerfile").write_text("FROM test")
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
            if argv[:2] == ["podman", "build"]:
                self.context = Path(argv[-1])
                self.assertEqual((self.context / "Containerfile").read_text(), "FROM test")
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
        build = (f"podman build --pull=always -t agent-box -f {self.context}/Containerfile "
                 f"{self.context}")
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


class PrivateEnvironment(unittest.TestCase):
    PAIRS = (("TOKEN", "  ≠ 'secret'=\"#x  "), ("EMPTY", ""))

    def read(self, sandbox, pairs):
        """The argv words with_env adds, and the file's content."""
        argv = sandbox.build_run_argv(unit_ctx(None), ["X"])
        with sandbox.with_env(argv, pairs) as (args, fd):
            self.assertEqual(os.fstat(fd).st_nlink, 0)  # deleted from the start
            self.assertEqual(os.fstat(fd).st_mode & 0o777, 0o600)
            end = argv.index("--")
            self.assertEqual(args[:end] + args[end + 2:], argv)
            self.assertNotIn("secret", str(args))
            return [w.replace(str(fd), "FD") for w in args[end:end + 2]], os.read(fd, 4096)

    def test_bwrap(self):
        from agtbox.sandboxes.bwrap import Bwrap
        words, data = self.read(Bwrap(), [*self.PAIRS, ("LINES", "a\nb")])
        self.assertEqual(words, ["--args", "FD"])
        self.assertEqual(data, os.fsencode("--setenv\0TOKEN\0  ≠ 'secret'=\"#x  \0"
                                           "--setenv\0EMPTY\0\0--setenv\0LINES\0a\nb\0"))

    def test_podman(self):
        from agtbox.sandboxes.podman import Podman
        words, data = self.read(Podman(), self.PAIRS)
        self.assertEqual(words, ["--env-file", "/dev/fd/FD"])
        self.assertEqual(data, os.fsencode("TOKEN=  ≠ 'secret'=\"#x  \nEMPTY=\n"))

    def test_podman_refuses_a_line_break_without_showing_the_value(self):
        from agtbox.sandboxes.podman import Podman
        for value in ("secret\nOTHER=x", "secret\r"):
            with self.subTest(value=value), self.assertRaises(SystemExit) as cm:
                Podman().env_data([("TOKEN", value)])
            self.assertRegex(cm.exception.code, "TOKEN has a line break")
            self.assertNotIn("secret", cm.exception.code)

    def test_every_path_hands_over_the_descriptor(self):
        """run (exec), wait, capture and setup: the child can read the file."""
        code = """if 1:
            import os, sys, types
            from test_sandboxes import ScriptSandbox, unit_ctx
            class S(ScriptSandbox):
                def env_data(self, pairs): return pairs[0][1].encode()
                def env_args(self, fd): return [str(fd)]
            s = S("import os, sys; print(os.read(int(sys.argv[1]), 99).decode()); sys.exit(5)")
            harness = types.SimpleNamespace(name="h", bin="b", setup_args=["x"])
            ctx = unit_ctx(None, env=[("A", "value")])
            ctx.harness = harness
            print(s.capture(ctx, ["x"]), s.wait(ctx), flush=True)
            s.run_setup(ctx)
            s.run(ctx)
        """
        r = self.child(code)
        self.assertEqual(r.stdout.split("\n"), ["value", "(5, 'value\\n') 5", "value", "value", ""])
        self.assertIn("failed; launching anyway", r.stderr)
        self.assertEqual(r.returncode, 5)

    def test_run_resets_the_signals_python_ignores(self):
        for signum in (signal.SIGPIPE, signal.SIGXFSZ):
            r = self.child(f"""if 1:
                from test_sandboxes import FakeSandbox, unit_ctx
                class S(FakeSandbox):
                    def build_run_argv(self, ctx, cmd=None, tty=None):
                        return ["sh", "-c", "kill -{int(signum)} $$; exit 9", "--"]
                S().run(unit_ctx(None))
            """)
            self.assertEqual(r.returncode, -signum, r.stderr)

    def child(self, code):
        here = Path(__file__).resolve().parent
        return subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, check=False,
                              env={**os.environ, "PYTHONPATH": f"{here}:{here.parent}"})
