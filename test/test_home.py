import os
import shutil
import stat
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from agtbox import core
from agtbox.home import (SKEL_CMD, SKEL_MARKER, Home, ensure_home_dir, ensure_private_tree,
                         username)

P = core.PER_ARCH_PATHS


class HomeCase(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self.root = str(self.tmp / "home")
        self.h = Home(root=self.root, arch="aarch64", sandbox_home="/home/u")

    def test_arch_binds(self):
        b = self.h.arch_binds([".local/bin", ".pi/agent/npm"])
        self.assertEqual([(x.src, x.dst, x.ro) for x in b], [
            (f"{self.root}/.local/bin_aarch64", "/home/u/.local/bin", False),
            (f"{self.root}/.pi/agent/npm_aarch64", "/home/u/.pi/agent/npm", False)])

    def test_host_path_maps_per_arch_and_plain(self):
        r, h = self.root, self.h
        self.assertEqual(h.host_path("/home/u/.local/bin/claude", P), f"{r}/.local/bin_aarch64/claude")
        self.assertEqual(h.host_path("/home/u/.cache/x", P), f"{r}/.cache_aarch64/x")
        self.assertEqual(h.host_path("/home/u/.local/share/uv/python", P),
                         f"{r}/.local/share/uv_aarch64/python")
        self.assertEqual(h.host_path("/home/u/.local/share/opencode/x.db", P),
                         f"{r}/.local/share/opencode/x.db")
        self.assertEqual(h.host_path("/home/u/.local/binary", P), f"{r}/.local/binary")
        self.assertEqual(h.host_path("/usr/bin/bash", P), "/usr/bin/bash")

    def test_stamp_differs_by_arch(self):
        x = Home(self.root, "x86_64", "/home/u")
        s = "/home/u/.local/lib/agent-box.stamp"
        self.assertNotEqual(self.h.host_path(s, P), x.host_path(s, P))

    def test_id(self):
        self.assertRegex(self.h.id, r"^home_[0-9a-f]{12}$")

    def test_prepare_creates_layout_and_reports_new(self):
        with mock.patch.object(Home, "tmp_dir", new_callable=mock.PropertyMock) as td:
            td.return_value = str(self.tmp / "t" / "agent-box" / "id")
            self.assertTrue(self.h.prepare(P + (".pi/agent/npm",), ".claude/skills"))
            self.assertEqual(stat.S_IMODE(os.stat(self.root).st_mode), 0o700)
            self.assertEqual(stat.S_IMODE(os.stat(f"{self.root}/.ssh").st_mode), 0o700)
            for p in (".local/bin_aarch64", ".local/bin", ".cache_aarch64", ".cache",
                      ".pi/agent/npm_aarch64", ".claude/skills/agent-box"):
                self.assertTrue(os.path.isdir(f"{self.root}/{p}"), p)
            self.assertTrue(os.path.isdir(td.return_value))
            self.assertFalse(self.h.prepare(P))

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
                self.h.prepare(P)
        self.assertIn(str(base / "u"), str(cm.exception))


class HomeSymlinks(unittest.TestCase):
    """The home is agent-writable: prepare must never follow a planted symlink."""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self.root = self.tmp / "home"
        self.root.mkdir(mode=0o700)
        self.outside = self.tmp / "outside"
        self.outside.mkdir()
        (self.outside / "marker").write_text("x")
        self.h = Home(root=str(self.root), arch="aarch64", sandbox_home="/home/u")
        td = mock.patch.object(Home, "tmp_dir", new_callable=mock.PropertyMock,
                               return_value=str(self.tmp / "t" / "agent-box" / "id"))
        td.start()
        self.addCleanup(td.stop)

    def refused(self, planted, skills_dir=""):
        with self.assertRaises(SystemExit) as cm:
            self.h.prepare(P, skills_dir)
        self.assertIn(str(planted), str(cm.exception))
        self.assertTrue(str(cm.exception).startswith("Error:"))
        self.assertEqual(sorted(os.listdir(self.outside)), ["marker"])

    def test_symlink_at_per_arch_source(self):
        (self.root / ".local").mkdir()
        link = self.root / ".local/bin_aarch64"
        link.symlink_to(self.outside)
        self.refused(link)

    def test_symlink_at_destination(self):
        (self.root / ".local").mkdir()
        link = self.root / ".local/bin"
        link.symlink_to(self.outside)
        self.refused(link)

    def test_symlinked_intermediate_dir(self):
        link = self.root / ".local"
        link.symlink_to(self.outside)
        self.refused(link)

    def test_symlink_at_ssh(self):
        link = self.root / ".ssh"
        link.symlink_to(self.outside)
        self.refused(link)

    def test_symlinked_dir_above_skill_mountpoint(self):
        link = self.root / ".claude"
        link.symlink_to(self.outside)
        self.refused(link, ".claude/skills")

    def test_file_in_the_way_is_refused(self):
        (self.root / ".cache").write_text("x")
        self.refused(self.root / ".cache")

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
        self.assertFalse(self.h.prepare(P, ".claude/skills"))
        self.assertFalse(self.h.prepare(P, ".claude/skills"))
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
        with mock.patch("agtbox.home.os.getuid", return_value=os.getuid() + 1):
            with self.assertRaises(SystemExit) as cm:
                ensure_private_tree(str(self.base), ["u"])
        self.assertIn(str(self.base / "u"), str(cm.exception))


class Skeleton(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self.root = self.tmp / "box"
        self.root.mkdir(mode=0o700)
        self.h = Home(str(self.root), "aarch64", "/home/u")

    def test_copy_never_overwrites(self):
        # A retry (marker lost) must not clobber a customised .bashrc.
        self.assertIn("cp -an /etc/skel/.", SKEL_CMD[-1])

    def test_marker_tracks_the_copy(self):
        self.assertTrue(self.h.needs_skeleton())
        self.h.mark_skeleton_done()
        self.assertTrue((self.root / SKEL_MARKER).is_file())
        self.assertFalse(self.h.needs_skeleton())

    def test_marker_never_written_through_a_symlink(self):
        outside = self.tmp / "outside"
        outside.mkdir()
        (self.root / ".local").symlink_to(outside)
        with self.assertRaises(SystemExit) as cm:
            self.h.mark_skeleton_done()
        self.assertIn(str(self.root / ".local"), str(cm.exception))
        self.assertEqual(list(outside.iterdir()), [])

    def test_symlinked_marker_counts_as_done_and_is_left_alone(self):
        target = self.tmp / "target"
        (self.root / SKEL_MARKER).parent.mkdir(parents=True)
        (self.root / SKEL_MARKER).symlink_to(target)
        self.assertFalse(self.h.needs_skeleton())
        self.assertFalse(target.exists())


if __name__ == "__main__":
    unittest.main()
