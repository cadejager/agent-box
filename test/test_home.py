import os
import shutil
import stat
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from agtbox import core
from agtbox.home import SKEL_CMD, Home, ensure_home_dir, ensure_private_tree, username
from agtbox.mounts import BUILTIN


class HomeCase(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self.base = str(self.tmp / "home")
        self.root = f"{self.base}/aarch64"
        self.h = Home(base=self.base, arch="aarch64", sandbox_home="/home/u")

    def test_root_is_arch_subdir(self):
        self.assertEqual(self.h.root, f"{self.base}/aarch64")

    def test_mount_entries(self):
        b = self.h.mount_entries()
        self.assertEqual([(x.src, x.dst, x.kind) for x in b], [
            (self.h.tmp_dir, "/tmp", "rw"), (self.root, "/home/u", "rw")])
        self.assertEqual({x.layer for x in b}, {BUILTIN})

    def test_host_path(self):
        self.assertEqual(self.h.host_path("/home/u/.local/bin/claude"),
                         f"{self.root}/.local/bin/claude")
        self.assertEqual(self.h.host_path("/usr/bin/bash"), "/usr/bin/bash")

    def test_two_arches_one_base(self):
        x = Home(self.base, "x86_64", "/home/u")
        self.assertNotEqual(self.h.root, x.root)
        self.assertEqual(self.h.id, x.id)          # /tmp + OpenCode keyed on the base
        self.assertEqual(self.h.tmp_dir, x.tmp_dir)
        self.assertNotIn(x.root, [m.src for m in self.h.mount_entries()])

    def test_id(self):
        self.assertEqual(self.h.id, core.path_id(self.base, "_"))
        self.assertRegex(self.h.id, r"^home_[0-9a-f]{12}$")

    def test_prepare_creates_layout(self):
        with mock.patch.object(Home, "tmp_base", new_callable=mock.PropertyMock) as tb:
            tb.return_value = str(self.tmp)
            self.h.prepare(".claude/skills")
            for d in (self.base, self.root, f"{self.root}/.ssh"):
                self.assertEqual(stat.S_IMODE(os.stat(d).st_mode), 0o700, d)
            self.assertTrue(os.path.isdir(f"{self.root}/.claude/skills/agent-box"))
            self.assertEqual([p for p, _, _ in os.walk(self.base) if p.endswith("_aarch64")], [])
            self.assertTrue(os.path.isdir(self.h.tmp_dir))
            self.h.prepare()  # idempotent

    def test_prepare_old_layout_base(self):
        os.makedirs(f"{self.base}/.local/bin_aarch64", mode=0o700)
        os.chmod(self.base, 0o700)
        Path(f"{self.base}/.local/bin_aarch64/claude").write_text("old")
        os.makedirs(f"{self.base}/.claude")
        Path(f"{self.base}/.claude/settings.json").write_text("{}")
        with mock.patch.object(Home, "tmp_base", new_callable=mock.PropertyMock) as tb:
            tb.return_value = str(self.tmp)
            self.h.prepare()
        self.assertTrue(os.path.isdir(self.root))
        self.assertEqual(Path(f"{self.base}/.local/bin_aarch64/claude").read_text(), "old")
        self.assertEqual(Path(f"{self.base}/.claude/settings.json").read_text(), "{}")

    def test_tmp_dir_linux_and_darwin(self):
        h = self.h
        with mock.patch.object(sys, "platform", "linux"):
            self.assertEqual(h.tmp_dir, f"/tmp/{username()}/agent-box/{h.id}")
        with mock.patch.object(sys, "platform", "darwin"), \
                mock.patch.dict(os.environ, {"TMPDIR": "/var/folders/x/T/"}):
            self.assertEqual(h.tmp_dir, f"/var/folders/x/T/agent-box/{h.id}")

    def test_username_without_passwd_entry_is_the_uid(self):
        with mock.patch("agtbox.home.pwd.getpwuid", side_effect=KeyError("no entry")):
            self.assertEqual(username(), str(os.getuid()))

    def test_darwin_without_tmpdir_falls_back_to_tmp(self):
        env = {k: v for k, v in os.environ.items() if k != "TMPDIR"}
        with mock.patch.object(sys, "platform", "darwin"), \
                mock.patch.dict(os.environ, env, clear=True):
            self.assertEqual(self.h.tmp_base, "/tmp")
            self.assertEqual(self.h.tmp_dir, f"/tmp/agent-box/{self.h.id}")

    def test_prepare_rejects_foreign_tmp_user_dir(self):
        base = self.tmp / "tmp"
        base.mkdir()
        (base / "u").symlink_to(self.tmp)
        with mock.patch.object(Home, "tmp_base", new_callable=mock.PropertyMock) as tb, \
                mock.patch("agtbox.home.username", return_value="u"):
            tb.return_value = str(base)
            with self.assertRaises(SystemExit) as cm:
                self.h.prepare()
        self.assertIn(str(base / "u"), str(cm.exception))


class HomeSymlinks(unittest.TestCase):
    """The home is agent-writable: prepare must never follow a planted symlink."""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self.base = self.tmp / "home"
        self.base.mkdir(mode=0o700)
        self.root = self.base / "aarch64"
        self.root.mkdir(mode=0o700)
        self.outside = self.tmp / "outside"
        self.outside.mkdir()
        (self.outside / "marker").write_text("x")
        self.h = Home(base=str(self.base), arch="aarch64", sandbox_home="/home/u")
        tb = mock.patch.object(Home, "tmp_base", new_callable=mock.PropertyMock,
                               return_value=str(self.tmp))
        tb.start()
        self.addCleanup(tb.stop)

    def refused(self, planted, skills_dir=""):
        with self.assertRaises(SystemExit) as cm:
            self.h.prepare(skills_dir)
        self.assertIn(str(planted), str(cm.exception))
        self.assertTrue(str(cm.exception).startswith("Error:"))
        self.assertEqual(sorted(os.listdir(self.outside)), ["marker"])

    def test_arch_dir_symlink_refused(self):
        self.root.rmdir()
        self.root.symlink_to(self.outside)
        self.refused(self.root)

    def test_arch_dir_file_refused(self):
        self.root.rmdir()
        self.root.write_text("x")
        self.refused(self.root)

    def test_world_writable_base_refused(self):
        os.chmod(self.base, 0o777)
        self.refused(self.base)

    def replaced(self, link, skills_dir=""):
        self.h.prepare(skills_dir)
        self.assertFalse(link.is_symlink())
        self.assertTrue(link.is_dir())
        self.assertEqual(sorted(os.listdir(self.outside)), ["marker"])

    def test_symlink_at_ssh_is_replaced(self):
        link = self.root / ".ssh"
        link.symlink_to(self.outside)
        self.replaced(link)

    def test_symlinked_dir_above_skill_mountpoint_is_replaced(self):
        link = self.root / ".claude"
        link.symlink_to(self.outside)
        self.replaced(link, ".claude/skills")

    def test_replacing_a_link_never_deletes_outside_after_a_parent_swap(self):
        (self.root / ".claude").mkdir()
        (self.root / ".claude" / "skills").symlink_to(self.outside)
        (self.outside / "skills").write_text("keep")
        real = os.unlink

        def swap_then_unlink(*a, **k):
            os.rename(self.root / ".claude", self.root / ".claude-old")
            (self.root / ".claude").symlink_to(self.outside)
            return real(*a, **k)

        with mock.patch("agtbox.home.os.unlink", side_effect=swap_then_unlink):
            try:
                ensure_home_dir(str(self.root), ".claude/skills/agent-box", replace_links=True)
            except SystemExit:
                pass
        self.assertEqual((self.outside / "skills").read_text(), "keep")
        self.assertEqual(sorted(os.listdir(self.outside)), ["marker", "skills"])

    def test_world_writable_root_refused(self):
        os.chmod(self.root, 0o777)
        self.refused(self.root)

    def test_foreign_owned_root_refused(self):
        real = os.lstat
        uid = os.getuid()

        def lstat(path, *a, **k):
            st = real(path, *a, **k)
            if os.fspath(path) == str(self.root):
                return os.stat_result((st.st_mode, st.st_ino, st.st_dev, st.st_nlink,
                                       uid + 1, *st[5:10]))
            return st

        with mock.patch("agtbox.home.os.lstat", side_effect=lstat):
            self.refused(self.root)

    def test_existing_normal_home_is_fine(self):
        self.h.prepare(".claude/skills")
        self.h.prepare(".claude/skills")
        self.assertTrue(os.path.isdir(self.root / ".claude/skills/agent-box"))


class EnsureHomeDir(unittest.TestCase):
    def setUp(self):
        self.root = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.root, ignore_errors=True)

    def test_creates_components_and_returns_path(self):
        self.assertEqual(ensure_home_dir(str(self.root), "a/b/c"), str(self.root / "a/b/c"))
        self.assertTrue((self.root / "a/b/c").is_dir())

    def test_mode_applies_to_new_leaf(self):
        ensure_home_dir(str(self.root), "s", mode=0o700)
        self.assertEqual(stat.S_IMODE(os.stat(self.root / "s").st_mode), 0o700)


class PrivateTree(unittest.TestCase):
    def setUp(self):
        self.base = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.base, ignore_errors=True)

    def test_creates_0700(self):
        old = os.umask(0)
        try:
            p = ensure_private_tree(str(self.base), ["u", "agent-box", "id"])
        finally:
            os.umask(old)
        self.assertEqual(p, str(self.base / "u/agent-box/id"))
        for sub in ("u", "u/agent-box", "u/agent-box/id"):
            self.assertEqual(stat.S_IMODE(os.stat(self.base / sub).st_mode), 0o700)

    def test_tolerates_concurrent_creation(self):
        """Another launch creates the level between our lstat and mkdir."""
        real = os.mkdir

        def racing_mkdir(path, mode=0o777):
            real(path, 0o700)
            raise FileExistsError(path)

        with mock.patch("agtbox.home.os.mkdir", side_effect=racing_mkdir):
            p = ensure_private_tree(str(self.base), ["u", "agent-box"])
        self.assertTrue(os.path.isdir(p))

    def test_concurrently_created_bad_level_is_still_refused(self):
        other = self.base / "other"
        other.mkdir()

        def racing_mkdir(path, mode=0o777):
            os.symlink(other, path)
            raise FileExistsError(path)

        with mock.patch("agtbox.home.os.mkdir", side_effect=racing_mkdir), \
                self.assertRaises(SystemExit) as cm:
            ensure_private_tree(str(self.base), ["u"])
        self.assertIn(str(self.base / "u"), str(cm.exception))

    def test_accepts_existing_good_tree(self):
        ensure_private_tree(str(self.base), ["u"])
        ensure_private_tree(str(self.base), ["u"])

    def test_rejects_symlink(self):
        other = self.base / "other"
        other.mkdir()
        (self.base / "u").symlink_to(other)
        with self.assertRaises(SystemExit) as cm:
            ensure_private_tree(str(self.base), ["u"])
        self.assertIn(str(self.base / "u"), str(cm.exception))

    def test_rejects_loose_mode(self):
        d = self.base / "u"
        d.mkdir()
        os.chmod(d, 0o777)
        with self.assertRaises(SystemExit) as cm:
            ensure_private_tree(str(self.base), ["u"])
        self.assertIn(str(d), str(cm.exception))

    def test_rejects_non_directory(self):
        (self.base / "u").write_text("x")
        with self.assertRaises(SystemExit) as cm:
            ensure_private_tree(str(self.base), ["u"])
        self.assertIn(str(self.base / "u"), str(cm.exception))

    def test_rejects_other_owner(self):
        (self.base / "u").mkdir(mode=0o700)
        with mock.patch("agtbox.home.os.getuid", return_value=os.getuid() + 1), \
             self.assertRaises(SystemExit) as cm:
            ensure_private_tree(str(self.base), ["u"])
        self.assertIn(str(self.base / "u"), str(cm.exception))


class Skeleton(unittest.TestCase):
    def test_copy_never_overwrites(self):
        # It runs on every launch, so it must not clobber a customised .bashrc.
        self.assertIn("cp -an /etc/skel/.", SKEL_CMD[-1])

if __name__ == "__main__":
    unittest.main()
