import hashlib
import json
import os
import pty
import select
import shlex
import signal
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from agtbox import core
from agtbox.harnesses.opencode import (NETWORK_FSTYPES, STARTER_CONFIG, Opencode,
                                       lock_held_exit, project_id, write_starter_config)
from agtbox.context import RunContext
from agtbox.home import Home
from agtbox.locking import LockHeld, filesystem_type, launch_lock


class FilesystemType(unittest.TestCase):
    def test_linux_types_and_unrecognized_type(self):
        for output, expected in (("nfs\n", "nfs"), ("nfs4\n", "nfs4"),
                                 ("ext2/ext3\n", "ext2/ext3"), ("tmpfs\n", "tmpfs"),
                                 ("", None), ("UNKNOWN (0x1234)", None)):
            with self.subTest(output=output), \
                 mock.patch("agtbox.locking.sys.platform", "linux"), \
                 mock.patch("agtbox.locking.subprocess.run", return_value=mock.Mock(stdout=output)):
                self.assertEqual(filesystem_type("/database"), expected)

    def test_linux_follows_symlink_and_passes_path_as_single_argument(self):
        with tempfile.TemporaryDirectory() as tmp:
            data = Path(tmp) / "shared data"
            data.mkdir()
            alias = Path(tmp) / "alias"
            alias.symlink_to(data, target_is_directory=True)
            with mock.patch("agtbox.locking.sys.platform", "linux"), \
                 mock.patch("agtbox.locking.subprocess.run", return_value=mock.Mock(stdout="nfs\n")) as run:
                self.assertEqual(filesystem_type(alias), "nfs")
                self.assertEqual(run.call_args.args[0],
                                 ["stat", "-f", "-c", "%T", "--", str(data.resolve())])

    def test_detection_failures_return_unknown(self):
        for error in (FileNotFoundError("stat"), subprocess.CalledProcessError(1, "stat"),
                      subprocess.TimeoutExpired("stat", 5)):
            with self.subTest(error=error), \
                 mock.patch("agtbox.locking.sys.platform", "linux"), \
                 mock.patch("agtbox.locking.subprocess.run", side_effect=error):
                self.assertIsNone(filesystem_type("/database"))

    def test_non_linux_is_unknown(self):
        with mock.patch("agtbox.locking.sys.platform", "darwin"), \
             mock.patch("agtbox.locking.subprocess.run") as run:
            self.assertIsNone(filesystem_type("/database"))
        run.assert_not_called()


class ProjectId(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name).resolve()

    def test_basename_is_sanitized_and_hash_is_sha256_of_realpath(self):
        project = self.root / "my proj!"
        project.mkdir()
        digest = hashlib.sha256(os.fsencode(str(project))).hexdigest()[:12]
        self.assertEqual(project_id(str(project)), f"my_proj_-{digest}")

    def test_filesystem_root(self):
        self.assertRegex(project_id("/"), r"^root-[0-9a-f]{12}$")

    def test_symlink_resolves_to_the_same_id(self):
        project = self.root / "project"
        project.mkdir()
        link = self.root / "link"
        link.symlink_to(project, target_is_directory=True)
        self.assertEqual(project_id(str(link)), project_id(str(project)))

    def test_same_basename_in_different_dirs_differs(self):
        a, b = self.root / "a" / "app", self.root / "b" / "app"
        a.mkdir(parents=True)
        b.mkdir(parents=True)
        self.assertNotEqual(project_id(str(a)), project_id(str(b)))
        self.assertTrue(project_id(str(a)).startswith("app-"))


class Layouts(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.home = Path(self.tmp.name).resolve()
        patch = mock.patch.multiple(core, HOME=str(self.home),
                                    AGENT_BOX=str(self.home / ".agent-box"))
        patch.start()
        self.addCleanup(patch.stop)
        self.box = Home(base=str(self.home / ".agent-box/home"), arch="x86_64",
                        sandbox_home=str(self.home))
        self.data = Path(self.box.root) / ".local/share/opencode"
        self.projects = self.data / "projects"
        self.data.mkdir(parents=True)
        self.project = self.home / "project"
        self.project.mkdir()

    def context(self, path=None, mode="per-project"):
        harness = Opencode()
        return RunContext(harness=harness, home=self.box,
                          env=core.resolve_env(harness.env_forward, harness.env_literal),
                          app_dir=str(path or self.project), opencode_db=mode)

    def files(self, path=None):
        pid = project_id(str(path or self.project))
        return pid, self.projects / f"{pid}.db", self.projects / f"{pid}.lock"

    def sandbox(self, harness_code=0):
        """A stub sandbox whose harness run creates the project's database."""
        sandbox = mock.Mock()

        def wait(ctx):
            (self.data / dict(ctx.env)["OPENCODE_DB"]).touch()
            return harness_code

        sandbox.wait.side_effect = wait
        return sandbox

    def run_harness(self, sandbox, ctx, fstype="ext4"):
        """Run the harness; return (SystemExit code or None, stderr text, detect mock)."""
        with mock.patch("agtbox.harnesses.opencode.filesystem_type",
                        return_value=fstype) as detect, \
             mock.patch("agtbox.harnesses.opencode.sys.stderr") as err:
            try:
                ctx.harness.run(sandbox, ctx)
                code = None
            except SystemExit as exit_:
                code = exit_.code
        return code, "".join(c.args[0] for c in err.write.call_args_list), detect

    def launch(self, sandbox, ctx=None):
        code, err, _ = self.run_harness(sandbox, ctx or self.context())
        return code, err

    def test_data_dir_is_plain_files_in_the_home(self):
        self.assertFalse(hasattr(Opencode(), "binds"))
        _, _, detect = self.run_harness(mock.Mock(), self.context(mode=""))
        detect.assert_called_once_with(self.data)

    def test_fresh_home_data_dir_is_created_before_detection(self):
        self.data.rmdir()
        seen = []
        with mock.patch("agtbox.harnesses.opencode.filesystem_type",
                        side_effect=lambda path: seen.append(path.is_dir()) or "ext4"):
            Opencode().run(mock.Mock(), self.context(mode=""))
        self.assertEqual(seen, [True])

    def test_unset_local_or_unknown_execs_shared(self):
        for fstype in ("ext2/ext3", "xfs", "tmpfs", None):
            with self.subTest(fstype=fstype):
                ctx, sandbox = self.context(mode=""), mock.Mock()
                code, err, _ = self.run_harness(sandbox, ctx, fstype)
                self.assertIsNone(code)
                self.assertEqual(sandbox.method_calls,
                                 [mock.call.run_setup(ctx), mock.call.run(ctx)])
                self.assertNotIn("OPENCODE_DB", dict(ctx.env))
                self.assertFalse(self.projects.exists())
                self.assertEqual(err, "")

    def test_unset_on_network_refuses_before_any_sandbox_command(self):
        for fstype in sorted(NETWORK_FSTYPES):
            with self.subTest(fstype=fstype):
                sandbox = mock.Mock()
                code, _, _ = self.run_harness(sandbox, self.context(mode=""), fstype)
                for text in (str(self.data), f"({fstype})", '"opencode_db": "per-project"',
                             '"opencode_db": "shared"', "~/.agent-box/config.json"):
                    self.assertIn(text, code)
                self.assertEqual(sandbox.method_calls, [])
                self.assertFalse(self.projects.exists())

    def test_network_fstypes(self):
        self.assertEqual(NETWORK_FSTYPES, frozenset(
            {"nfs", "nfs4", "lustre", "gpfs", "cifs", "smb2", "smb3", "ceph",
             "fhgfs", "panfs", "afs"}))

    def test_shared_skips_detection(self):
        ctx, sandbox = self.context(mode="shared"), mock.Mock()
        code, _, detect = self.run_harness(sandbox, ctx, "nfs")
        self.assertIsNone(code)
        detect.assert_not_called()
        self.assertEqual(sandbox.method_calls, [mock.call.run_setup(ctx), mock.call.run(ctx)])
        self.assertNotIn("OPENCODE_DB", dict(ctx.env))

    def test_per_project_skips_detection_and_uses_lock(self):
        pid, db, lock = self.files()
        ctx, sandbox = self.context(), mock.Mock()

        def while_locked(ctx):
            self.assertTrue(lock.exists())
            with self.assertRaises(LockHeld), launch_lock(lock, "/other/project"):
                self.fail("same project entered twice")
            db.touch()
            return 7

        sandbox.wait.side_effect = while_locked
        code, err, detect = self.run_harness(sandbox, ctx, "nfs")
        self.assertEqual(code, 7)
        detect.assert_not_called()
        self.assertEqual(dict(ctx.env)["OPENCODE_DB"], f"projects/{pid}.db")
        self.assertEqual((self.projects / f"{pid}.path").read_text(), f"{self.project}\n")
        self.assertFalse(lock.exists())
        self.assertEqual([c[0] for c in sandbox.method_calls], ["run_setup", "wait"])
        self.assertIn(str(lock), err)
        self.assertIn(str(db), err)

    def test_per_project_failure_releases_lock_and_leaves_database_alone(self):
        for name in ("opencode.db", "opencode.db-wal", "opencode.db-shm"):
            (self.data / name).write_text("existing contents")
        _, db, lock = self.files()
        for stage in ("run_setup", "wait"):
            with self.subTest(stage=stage), \
                 mock.patch("agtbox.harnesses.opencode.sys.stderr"):
                ctx, sandbox = self.context(), mock.Mock()
                getattr(sandbox, stage).side_effect = OSError("cannot launch")
                with self.assertRaisesRegex(OSError, "cannot launch"):
                    ctx.harness.run(sandbox, ctx)
                self.assertFalse(lock.exists())
                self.assertFalse(db.exists())
        with self.subTest(stage="nonzero exit"):
            ctx, sandbox = self.context(), mock.Mock()
            sandbox.wait.return_value = 1
            code, _ = self.launch(sandbox, ctx)
            self.assertEqual(code, 1)
            self.assertFalse(lock.exists())
            self.assertFalse(db.exists())
        for name in ("opencode.db", "opencode.db-wal", "opencode.db-shm"):
            self.assertEqual((self.data / name).read_text(), "existing contents")

    def test_sigterm_or_hangup_during_setup_releases_lock(self):
        _, db, lock = self.files()
        for signum in (signal.SIGTERM, signal.SIGHUP):
            with self.subTest(signum=signum):
                before = signal.getsignal(signum)
                sandbox = mock.Mock()
                # What the kernel would do: run the launcher's current handler.
                sandbox.run_setup.side_effect = lambda ctx: signal.getsignal(signum)(signum, None)
                code, _ = self.launch(sandbox)
                self.assertEqual(code, 128 + signum)
                sandbox.wait.assert_not_called()
                self.assertFalse(lock.exists())
                self.assertEqual(signal.getsignal(signum), before)

    def outside(self):
        out = self.home / "outside"
        out.mkdir()
        (out / "marker").write_text("keep\n")
        return out

    def test_symlinked_data_dir_is_refused(self):
        out = self.outside()
        self.data.rmdir()
        self.data.symlink_to(out)
        code, _ = self.launch(mock.Mock())
        self.assertIn(str(self.data), code)
        self.assertEqual(sorted(os.listdir(out)), ["marker"])

    def test_symlinked_projects_dir_is_refused(self):
        out = self.outside()
        self.projects.symlink_to(out)
        sandbox = self.sandbox()
        code, _ = self.launch(sandbox)
        self.assertIn(str(self.projects), code)
        self.assertEqual(sorted(os.listdir(out)), ["marker"])
        sandbox.wait.assert_not_called()

    def test_planted_path_symlink_is_replaced_not_followed(self):
        out = self.outside()
        pid, _, _ = self.files()
        self.projects.mkdir()
        record = self.projects / f"{pid}.path"
        record.symlink_to(out / "marker")
        code, _ = self.launch(self.sandbox())
        self.assertEqual(code, 0)
        self.assertEqual((out / "marker").read_text(), "keep\n")
        self.assertFalse(record.is_symlink())
        self.assertEqual(record.read_text(), f"{self.project}\n")
        self.assertEqual(sorted(os.listdir(self.projects)),
                         sorted([f"{pid}.path", f"{pid}.db"]))

    def test_host_database_override_is_not_forwarded(self):
        with mock.patch.dict(os.environ, {"OPENCODE_DB": "/different.db"}):
            ctx = self.context()
            self.assertNotIn("OPENCODE_DB", dict(ctx.env))
            self.launch(self.sandbox(), ctx)
        pid, _, _ = self.files()
        self.assertEqual(dict(ctx.env)["OPENCODE_DB"], f"projects/{pid}.db")

    def test_different_projects_run_concurrently(self):
        other = self.home / "other"
        other.mkdir()
        _, _, other_lock = self.files(other)
        self.projects.mkdir(parents=True)
        with launch_lock(other_lock, str(other)):
            code, _ = self.launch(self.sandbox())
        self.assertEqual(code, 0)

    def test_same_project_is_blocked_with_owner_message(self):
        _, _, lock = self.files()
        self.projects.mkdir(parents=True)
        sandbox = self.sandbox()
        with launch_lock(lock, "/first/project"):
            code, _ = self.launch(sandbox)
        self.assertIn("Agent Box: OpenCode is already locked by another launch.", code)
        self.assertIn("project /first/project", code)
        self.assertIn(f"rm -- {shlex.quote(str(lock))}", code)
        self.assertEqual(sandbox.method_calls, [])

    def test_symlinked_project_shares_database_and_lock(self):
        link = self.home / "link"
        link.symlink_to(self.project, target_is_directory=True)
        self.assertEqual(self.files(link), self.files())
        _, _, lock = self.files()
        self.projects.mkdir(parents=True)
        with launch_lock(lock, str(self.project)):
            code, _ = self.launch(self.sandbox(), self.context(link))
        self.assertIn("already locked", code)



    def test_run_writes_starter_in_every_layout(self):
        config = Path(self.box.root) / ".config/opencode/opencode.json"
        for mode in ("", "shared", "per-project"):
            with self.subTest(mode=mode):
                config.unlink(missing_ok=True)
                self.run_harness(self.sandbox(), self.context(mode=mode))
                self.assertEqual(config.read_text(), STARTER_CONFIG)


class StarterConfig(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name).resolve() / "home"
        self.root.mkdir(mode=0o700)
        self.config = self.root / ".config/opencode/opencode.json"

    def outside(self):
        out = Path(self.tmp.name).resolve() / "outside"
        out.mkdir()
        (out / "marker").write_text("keep\n")
        return out

    def test_written_once_0600_and_valid_after_stripping_comments(self):
        write_starter_config(str(self.root))
        self.assertEqual(self.config.read_text(), STARTER_CONFIG)
        self.assertEqual(self.config.stat().st_mode & 0o777, 0o600)
        plain = "\n".join(line for line in STARTER_CONFIG.splitlines()
                          if not line.lstrip().startswith("//"))
        self.assertEqual(json.loads(plain),
                         {"$schema": "https://opencode.ai/config.json", "provider": {}})
        self.assertIn('"apiKey": "{file:~/.config/opencode/litellm.key}"', STARTER_CONFIG)

    def test_existing_file_is_never_touched(self):
        self.config.parent.mkdir(parents=True)
        self.config.write_text("x")
        self.config.chmod(0o644)
        write_starter_config(str(self.root))
        self.assertEqual(self.config.read_text(), "x")
        self.assertEqual(self.config.stat().st_mode & 0o777, 0o644)

    def test_planted_symlink_file_is_not_followed(self):
        out = self.outside()
        self.config.parent.mkdir(parents=True)
        for target in (out / "marker", out / "missing"):
            with self.subTest(target=target.name):
                self.config.unlink(missing_ok=True)
                self.config.symlink_to(target)
                write_starter_config(str(self.root))
                self.assertTrue(self.config.is_symlink())
                self.assertEqual(sorted(os.listdir(out)), ["marker"])
                self.assertEqual((out / "marker").read_text(), "keep\n")

    def test_symlinked_config_dir_is_skipped_with_a_warning(self):
        out = self.outside()
        (self.root / ".config").mkdir()
        self.config.parent.symlink_to(out)
        with mock.patch("agtbox.harnesses.opencode.sys.stderr") as err:
            write_starter_config(str(self.root))  # no SystemExit: the starter is optional
        self.assertEqual(sorted(os.listdir(out)), ["marker"])
        written = "".join(c.args[0] for c in err.write.call_args_list)
        self.assertIn("starter opencode.json", written)
        self.assertIn("symlink", written)


class LaunchLock(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.lock = self.root / "launch.lock"

    def test_duplicate_launch_reports_owner_and_recovery(self):
        with mock.patch("agtbox.locking.socket.gethostname", return_value="frontend-1"), \
             launch_lock(self.lock, "/project"):
            owner = json.loads(self.lock.read_text())
            self.assertEqual(owner["host"], "frontend-1")
            self.assertEqual(owner["pid"], os.getpid())
            self.assertEqual(self.lock.stat().st_mode & 0o777, 0o600)
            with self.assertRaises(LockHeld) as failure, launch_lock(self.lock, "/other-project"):
                self.fail("second owner entered")
            self.assertEqual(failure.exception.path, self.lock)
            self.assertIn("frontend-1", failure.exception.details)
            message = str(lock_held_exit(failure.exception))
            self.assertIn("Agent Box: OpenCode is already locked by another launch.", message)
            self.assertIn("frontend-1", message)
            self.assertIn("project /project", message)
            self.assertIn(str(os.getpid()), message)
            self.assertIn(f"Lock file: {self.lock}", message)
            self.assertIn("If the original run has stopped or its node is down", message)
            self.assertIn(f"rm -- {shlex.quote(str(self.lock))}", message)
            self.assertEqual(json.loads(self.lock.read_text()), owner)
        self.assertFalse(self.lock.exists())

    def test_partial_owner_file_still_blocks_launch(self):
        self.lock.write_text('{"host":')
        with self.assertRaisesRegex(LockHeld, "owner information unavailable"), \
             launch_lock(self.lock, "/project"):
            self.fail("incomplete lock was ignored")
        self.assertTrue(self.lock.exists())

    def test_old_owner_cannot_remove_replacement_lock(self):
        with launch_lock(self.lock, "/project"):
            self.lock.unlink()
            self.lock.write_text("replacement")
        self.assertEqual(self.lock.read_text(), "replacement")

    def test_exception_releases_lock(self):
        with self.assertRaisesRegex(RuntimeError, "failed"), launch_lock(self.lock, "/project"):
            raise RuntimeError("failed")
        self.assertFalse(self.lock.exists())

    def test_process_lock_survives_crash_until_explicitly_removed(self):
        script = """
import sys
from pathlib import Path
from agtbox.locking import filesystem_type, launch_lock
with launch_lock(Path(sys.argv[1]), '/project'):
    print('locked', flush=True)
    sys.stdin.read()
"""
        with subprocess.Popen([sys.executable, "-c", script, str(self.lock)],
                              cwd=Path(__file__).resolve().parents[1],
                              stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                              stderr=subprocess.PIPE, text=True) as child:
            try:
                # Wait for the child to acquire ownership, without a timing race.
                self.assertTrue(select.select([child.stdout], [], [], 5)[0])
                self.assertEqual(child.stdout.readline(), "locked\n")
                with self.assertRaises(LockHeld), launch_lock(self.lock, "/project"):
                    self.fail("another process already owns this lock")
                child.send_signal(signal.SIGKILL)
                child.wait(timeout=5)
                with self.assertRaises(LockHeld) as stale, launch_lock(self.lock, "/project"):
                    self.fail("stale lock was automatically broken")
                self.assertIn("node is down", str(lock_held_exit(stale.exception)))
            finally:
                if child.poll() is None:
                    child.kill()
                    child.wait(timeout=5)
        self.lock.unlink()
        with launch_lock(self.lock, "/project"):
            self.assertTrue(self.lock.exists())

    def test_launcher_forwards_termination_waits_and_cleans_up(self):
        script = """
import sys
from pathlib import Path
from agtbox.locking import filesystem_type, launch_lock
from agtbox.sandboxes.bwrap import Bwrap
worker = '''
import signal, sys, time
signal.signal(signal.SIGTERM, lambda signum, frame: sys.exit(42))
print('ready', flush=True)
# Not signal.pause(): a signal landing just before it would block forever.
deadline = time.time() + 5
while time.time() < deadline:
    time.sleep(0.05)
sys.exit(1)
'''
sandbox = Bwrap()
sandbox.build_run_argv = lambda ctx: [sys.executable, '-c', worker]
with launch_lock(Path(sys.argv[1]), '/project'):
    raise SystemExit(sandbox.wait(None))
"""
        with subprocess.Popen([sys.executable, "-c", script, str(self.lock)],
                              cwd=Path(__file__).resolve().parents[1],
                              stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                              text=True, start_new_session=True) as launcher:
            try:
                self.assertTrue(select.select([launcher.stdout], [], [], 5)[0])
                self.assertEqual(launcher.stdout.readline(), "ready\n")
                self.assertTrue(self.lock.exists())
                launcher.terminate()
                _, stderr = launcher.communicate(timeout=5)
                self.assertEqual(launcher.returncode, 42, stderr)
                self.assertFalse(self.lock.exists())
            finally:
                # Also clean up the worker if a regression leaves it running.
                try:
                    os.killpg(launcher.pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
                launcher.wait(timeout=5)


    def test_terminal_hangup_reaches_sandbox_and_releases_lock(self):
        script = """
import fcntl, sys, termios
from pathlib import Path
from agtbox.locking import launch_lock
from agtbox.sandboxes.bwrap import Bwrap
# This launcher is the session leader; acquire stdin as its controlling terminal.
fcntl.ioctl(sys.stdin.fileno(), termios.TIOCSCTTY, 0)
worker = '''
import signal, sys, time
from pathlib import Path
def hangup(signum, frame):
    # The lock must remain held until the worker has finished shutting down.
    sys.exit(42 if Path(sys.argv[1]).exists() else 43)
signal.signal(signal.SIGHUP, hangup)
print('ready', flush=True)
deadline = time.time() + 5
while time.time() < deadline:
    time.sleep(0.05)
sys.exit(1)
'''
sandbox = Bwrap()
sandbox.build_run_argv = lambda ctx: [sys.executable, '-c', worker, sys.argv[1]]
with launch_lock(Path(sys.argv[1]), '/project'):
    raise SystemExit(sandbox.wait(None))
"""
        master, slave = pty.openpty()
        try:
            with subprocess.Popen([sys.executable, "-c", script, str(self.lock)],
                                  cwd=Path(__file__).resolve().parents[1], stdin=slave,
                                  stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                  text=True, start_new_session=True) as launcher:
                os.close(slave)
                slave = None
                try:
                    self.assertTrue(select.select([launcher.stdout], [], [], 5)[0])
                    self.assertEqual(launcher.stdout.readline(), "ready\n")
                    self.assertTrue(self.lock.exists())
                    # Closing the terminal sends SIGHUP to the session leader,
                    # unlike killpg(), which would signal the worker directly.
                    os.close(master)
                    master = None
                    _, stderr = launcher.communicate(timeout=5)
                    self.assertEqual(launcher.returncode, 42, stderr)
                    self.assertFalse(self.lock.exists())
                finally:
                    # Also clean up the worker if a regression leaves it running.
                    try:
                        os.killpg(launcher.pid, signal.SIGKILL)
                    except ProcessLookupError:
                        pass
                    launcher.wait(timeout=5)
        finally:
            for fd in (master, slave):
                if fd is not None:
                    os.close(fd)

    def test_ctrl_c_reaches_sandbox_once(self):
        script = """
import sys
from pathlib import Path
from agtbox.locking import launch_lock
from agtbox.sandboxes.bwrap import Bwrap
worker = '''
import signal, sys, time
count = 0
def handler(signum, frame):
    global count
    count += 1
signal.signal(signal.SIGINT, handler)
print('ready', flush=True)
deadline = time.time() + 5
while not count and time.time() < deadline:
    time.sleep(0.05)
time.sleep(0.5)
sys.exit(count)
'''
sandbox = Bwrap()
sandbox.build_run_argv = lambda ctx: [sys.executable, '-c', worker]
with launch_lock(Path(sys.argv[1]), '/project'):
    raise SystemExit(sandbox.wait(None))
"""
        with subprocess.Popen([sys.executable, "-c", script, str(self.lock)],
                              cwd=Path(__file__).resolve().parents[1],
                              stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                              text=True, start_new_session=True) as launcher:
            try:
                self.assertTrue(select.select([launcher.stdout], [], [], 5)[0])
                self.assertEqual(launcher.stdout.readline(), "ready\n")
                os.killpg(launcher.pid, signal.SIGINT)  # what a terminal's Ctrl-C does
                _, stderr = launcher.communicate(timeout=5)
                self.assertEqual(launcher.returncode, 1, stderr)
                self.assertFalse(self.lock.exists())
            finally:
                # Also clean up the worker if a regression leaves it running.
                try:
                    os.killpg(launcher.pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
                launcher.wait(timeout=5)


if __name__ == "__main__":
    unittest.main()
