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
from agtbox.context import RunContext
from agtbox.harnesses.opencode import NETWORK_FSTYPES, Opencode
from agtbox.home import Home
from agtbox.locking import filesystem_type, launch_lock
from agtbox.mounts import Mount


def project_id(path):
    return core.path_id(path, "-")


class FilesystemType(unittest.TestCase):
    def test_linux_types_and_unrecognized_type(self):
        for output, expected in (("nfs\n", "nfs"), ("fuse\n", "fuse"),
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

    def context(self, path=None):
        harness = Opencode()
        return RunContext(harness=harness, home=self.box,
                          env=core.resolve_env([]), mounts=self.box.mount_entries(),
                          project_dir=str(path or self.project))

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
        """Run on a network filesystem: the per-project database and lock."""
        code, err, _ = self.run_harness(sandbox, ctx or self.context(), "nfs")
        return code, err

    def mapped(self, rel=".local/share/opencode", kind="rw"):
        ctx = self.context()
        root = self.home / "shared"
        root.mkdir(exist_ok=True)
        ctx.mounts.append(Mount(str(self.home / rel), kind, str(root)))
        return ctx, root

    def test_local_mapped_parent_and_config_only(self):
        for rel, path in [(".local/share", self.home / "shared/opencode"),
                          (".config/opencode", self.data)]:
            with self.subTest(rel=rel):
                ctx, _ = self.mapped(rel)
                sandbox = mock.Mock()
                code, _, detect = self.run_harness(sandbox, ctx)
                self.assertIsNone(code)
                detect.assert_called_once_with(path)
                sandbox.run.assert_called_once_with(ctx)

    def test_two_homes_contend_on_mapped_network_data(self):
        ctx, root = self.mapped()
        other, _ = self.mapped()
        other.home = Home(str(self.home / "second"), sandbox_home=str(self.home))
        other.mounts = other.home.mount_entries() + [other.mounts[-1]]
        pid, _, _ = self.files()
        lock = root / "projects" / f"{pid}.lock"
        sandbox = mock.Mock()

        def contend(ctx):
            self.assertTrue(lock.exists())
            code, _ = self.launch(mock.Mock(), other)
            self.assertIn("already locked", code)
            return 0

        sandbox.wait.side_effect = contend
        code, err, detect = self.run_harness(sandbox, ctx, "nfs")
        self.assertEqual(code, 0)
        detect.assert_called_once_with(root)
        self.assertIn(str(lock), err)
        self.assertFalse(lock.exists())
        self.assertFalse(self.projects.exists())

    def test_nested_projects_bind_used_only_for_network_data(self):
        ctx, root = self.mapped(".local/share/opencode/projects")
        pid, _, _ = self.files()
        record = root / f"{pid}.path"
        self.run_harness(mock.Mock(), ctx)
        self.assertFalse(record.exists())
        self.launch(mock.Mock(), ctx)
        self.assertEqual(record.read_text(), f"{self.project}\n")
        self.assertFalse(self.projects.exists())

    def test_mapped_data_rejects_read_only_symlinks_and_env_conflicts(self):
        ctx, root = self.mapped(kind="ro")
        self.assertIn("writable", self.launch(mock.Mock(), ctx)[0])
        for key in ("OPENCODE_DB", "XDG_DATA_HOME"):
            ctx, _ = self.mapped()
            ctx.env.append((key, "/elsewhere"))
            self.assertIn(key, self.launch(mock.Mock(), ctx)[0])
        root.rmdir()
        root.symlink_to(self.data)
        ctx.env.pop()
        self.assertIn("symlink", self.launch(mock.Mock(), ctx)[0])

    def test_individual_database_or_sidecar_binds_refused(self):
        pid, _, _ = self.files()
        for fs, name in [("ext4", "opencode.db"), ("nfs", f"projects/{pid}.db-wal"),
                         ("nfs", f"projects/{pid}.lock")]:
            ctx, _ = self.mapped(f".local/share/opencode/{name}")
            sandbox = mock.Mock()
            code, _, _ = self.run_harness(sandbox, ctx, fs)
            self.assertIn("as a directory", code)
            sandbox.run_setup.assert_not_called()

    def test_database_and_sidecar_symlinks_refused_before_setup(self):
        pid, _, _ = self.files()
        shared = self.home / "elsewhere.db"
        shared.write_text("preserve")
        for fs in ("ext4", "nfs"):
            for suffix in ("", "-wal", "-shm", "-journal"):
                with self.subTest(fs=fs, suffix=suffix):
                    ctx, root = self.mapped(".local/share/opencode/projects")
                    db = root / f"{pid}.db" if fs == "nfs" else self.data / "opencode.db"
                    link = db.with_name(db.name + suffix)
                    link.symlink_to(shared if not suffix else self.home / "missing")
                    sandbox = mock.Mock()
                    code, _, _ = self.run_harness(sandbox, ctx, fs)
                    self.assertIn("symlink", code)
                    self.assertIn(str(link), code)
                    sandbox.run_setup.assert_not_called()
                    self.assertFalse((root / f"{pid}.path").exists())
                    link.unlink()
        self.assertEqual(shared.read_text(), "preserve")

    def test_data_dir_is_plain_files_in_the_home(self):
        self.assertFalse(hasattr(Opencode(), "binds"))
        _, _, detect = self.run_harness(mock.Mock(), self.context())
        detect.assert_called_once_with(self.data)

    def test_fresh_home_data_dir_is_created_before_detection(self):
        self.data.rmdir()
        seen = []
        with mock.patch("agtbox.harnesses.opencode.filesystem_type",
                        side_effect=lambda path: seen.append(path.is_dir()) or "ext4"):
            Opencode().run(mock.Mock(), self.context())
        self.assertEqual(seen, [True])

    def test_local_or_unknown_filesystem_execs_shared(self):
        for fstype in ("ext2/ext3", "xfs", "tmpfs", None):
            with self.subTest(fstype=fstype):
                ctx, sandbox = self.context(), mock.Mock()
                code, err, _ = self.run_harness(sandbox, ctx, fstype)
                self.assertIsNone(code)
                self.assertEqual(sandbox.method_calls,
                                 [mock.call.run_setup(ctx), mock.call.run(ctx)])
                self.assertNotIn("OPENCODE_DB", dict(ctx.env))
                self.assertFalse(self.projects.exists())
                self.assertEqual(err, "")

    def test_network_filesystem_uses_a_per_project_database(self):
        pid, _, lock = self.files()
        for fstype in sorted(NETWORK_FSTYPES):
            with self.subTest(fstype=fstype):
                ctx, sandbox = self.context(), self.sandbox()
                code, _, detect = self.run_harness(sandbox, ctx, fstype)
                self.assertEqual(code, 0)
                detect.assert_called_once_with(self.data)
                self.assertEqual(dict(ctx.env)["OPENCODE_DB"], f"projects/{pid}.db")
                self.assertEqual([c[0] for c in sandbox.method_calls], ["run_setup", "wait"])
                self.assertFalse(lock.exists())

    def test_per_project_replaces_a_configured_opencode_db(self):
        # A config `env` OPENCODE_DB must not end up beside the project's own.
        pid, _, _ = self.files()
        ctx, sandbox = self.context(), self.sandbox()
        ctx.env.append(("OPENCODE_DB", "mine.db"))
        self.run_harness(sandbox, ctx, "nfs")
        self.assertEqual([v for k, v in ctx.env if k == "OPENCODE_DB"], [f"projects/{pid}.db"])

    def test_network_fstypes(self):
        self.assertEqual(NETWORK_FSTYPES, frozenset(
            {"nfs", "lustre", "gpfs", "cifs", "smb2", "smb3", "ceph", "fuse",
             "fhgfs", "panfs", "afs", "k-afs", "snfs"}))

    def test_per_project_holds_the_lock_while_opencode_runs(self):
        pid, db, lock = self.files()
        ctx, sandbox = self.context(), mock.Mock()

        def while_locked(ctx):
            self.assertTrue(lock.exists())
            with self.assertRaises(SystemExit), launch_lock(lock, "/other/project"):
                self.fail("same project entered twice")
            db.touch()
            return 7

        sandbox.wait.side_effect = while_locked
        code, err = self.launch(sandbox, ctx)
        self.assertEqual(code, 7)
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
                 mock.patch("agtbox.harnesses.opencode.filesystem_type", return_value="nfs"), \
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
        _, _, lock = self.files()
        for signum in (signal.SIGTERM, signal.SIGHUP):
            with self.subTest(signum=signum):
                before = signal.getsignal(signum)
                sandbox = mock.Mock()
                # What the kernel would do: run the launcher's current handler.
                sandbox.run_setup.side_effect = (
                    lambda ctx, signum=signum: signal.getsignal(signum)(signum, None))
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
        self.assertIn("Agent Box: this project is already locked by another launch.", code)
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


class LaunchLock(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.lock = self.root / "launch.lock"

    def test_symlink_lock_is_refused_without_following(self):
        target = self.root / "outside"
        target.write_text('{"host":"h","pid":1,"started":"s","project":"/secret"}')
        self.lock.symlink_to(target)
        self.assert_planted_lock_refused()

    def test_fifo_lock_is_refused_without_blocking(self):
        if sys.platform.startswith("linux"):
            try:
                vm = Path("/sys/class/dmi/id/product_name").read_text().strip()
            except OSError:
                vm = ""
            # GNU stat reports VirtioFS as "fuse" on the Podman guest.
            if vm == "libkrun Virtual Machine" and filesystem_type(self.root) in {
                "fuse", "virtiofs", None,
            }:
                self.skipTest("libkrun VirtioFS can hang when unlinking a FIFO")
        os.mkfifo(self.lock)
        self.assert_planted_lock_refused()

    def test_oversized_lock_owner_is_refused(self):
        big = self.root / "big"
        owner = '{"host":"h","pid":1,"started":"s","project":"/secret"}'
        big.write_text(" " * (1 << 20) + owner)
        os.link(big, self.lock)
        self.assert_planted_lock_refused()

    def assert_planted_lock_refused(self):
        self.addCleanup(self.lock.unlink, missing_ok=True)

        def timed_out(signum, frame):
            raise self.failureException("reading the planted lock blocked")

        previous = signal.signal(signal.SIGALRM, timed_out)
        signal.alarm(5)
        try:
            with self.assertRaises(SystemExit) as failure, launch_lock(self.lock, "/project"):
                self.fail("entered a planted lock")
        finally:
            signal.alarm(0)
            signal.signal(signal.SIGALRM, previous)
        self.assertIn("Owner: owner information unavailable", str(failure.exception))

    def test_duplicate_launch_reports_owner_and_recovery(self):
        with mock.patch("agtbox.locking.socket.gethostname", return_value="frontend-1"), \
             launch_lock(self.lock, "/project"):
            owner = json.loads(self.lock.read_text())
            self.assertEqual(owner["host"], "frontend-1")
            self.assertEqual(owner["pid"], os.getpid())
            self.assertEqual(self.lock.stat().st_mode & 0o777, 0o600)
            with self.assertRaises(SystemExit) as failure, launch_lock(self.lock, "/other-project"):
                self.fail("second owner entered")
            message = str(failure.exception)
            self.assertIn("Agent Box: this project is already locked by another launch.", message)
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
        with self.assertRaisesRegex(SystemExit, "owner information unavailable"), \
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
                with self.assertRaises(SystemExit), launch_lock(self.lock, "/project"):
                    self.fail("another process already owns this lock")
                child.send_signal(signal.SIGKILL)
                child.wait(timeout=5)
                with self.assertRaises(SystemExit) as stale, launch_lock(self.lock, "/project"):
                    self.fail("stale lock was automatically broken")
                self.assertIn("node is down", str(stale.exception))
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
from types import SimpleNamespace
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
sandbox.build_run_argv = lambda ctx: [sys.executable, '-c', worker, '--']
with launch_lock(Path(sys.argv[1]), '/project'):
    raise SystemExit(sandbox.wait(SimpleNamespace(env=[])))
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
from types import SimpleNamespace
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
sandbox.build_run_argv = lambda ctx: [sys.executable, '-c', worker, sys.argv[1], '--']
with launch_lock(Path(sys.argv[1]), '/project'):
    raise SystemExit(sandbox.wait(SimpleNamespace(env=[])))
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
from types import SimpleNamespace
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
sandbox.build_run_argv = lambda ctx: [sys.executable, '-c', worker, '--']
with launch_lock(Path(sys.argv[1]), '/project'):
    raise SystemExit(sandbox.wait(SimpleNamespace(env=[])))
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
