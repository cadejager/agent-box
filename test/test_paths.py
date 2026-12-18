import os
import shutil
import stat
import tempfile
import unittest
from pathlib import Path

from agtbox import paths


class PathsTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(os.path.realpath(tempfile.mkdtemp()))
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)

    def assertRefused(self, text, fn, *args):
        with self.assertRaises(SystemExit) as cm:
            fn(*args)
        self.assertIn(text, str(cm.exception.code))


class FirstSymlink(PathsTest):
    def test_first_symlink_none_for_plain_path(self):
        (self.tmp / "a/b").mkdir(parents=True)
        self.assertIsNone(paths.first_symlink(str(self.tmp / "a/b")))

    def test_first_symlink_finds_middle_component(self):
        (self.tmp / "real/x").mkdir(parents=True)
        (self.tmp / "link").symlink_to(self.tmp / "real")
        self.assertEqual(paths.first_symlink(str(self.tmp / "link/x")), str(self.tmp / "link"))

    def test_first_symlink_final_component(self):
        (self.tmp / "real").mkdir()
        (self.tmp / "link").symlink_to(self.tmp / "real")
        self.assertEqual(paths.first_symlink(str(self.tmp / "link")), str(self.tmp / "link"))

    def test_first_symlink_stops_at_missing(self):
        self.assertIsNone(paths.first_symlink(str(self.tmp / "missing/link")))

    def test_first_symlink_stops_under_a_file(self):
        (self.tmp / "f").write_text("")
        self.assertIsNone(paths.first_symlink(str(self.tmp / "f/x")))


class MountpointExists(PathsTest):
    def test_mountpoint_exists_true_false(self):
        (self.tmp / "a/b").mkdir(parents=True)
        self.assertTrue(paths.mountpoint_exists(str(self.tmp), "a/b"))
        self.assertFalse(paths.mountpoint_exists(str(self.tmp), "a/zz/b"))

    def test_mountpoint_exists_refuses_symlink_parent_and_final(self):
        (self.tmp / "real/b").mkdir(parents=True)
        (self.tmp / "link").symlink_to(self.tmp / "real")
        self.assertRefused("contains a symlink", paths.mountpoint_exists, str(self.tmp), "link/b")
        self.assertRefused("contains a symlink", paths.mountpoint_exists, str(self.tmp), "link")

    def test_mountpoint_exists_refuses_file_parent(self):
        (self.tmp / "a").write_text("")
        self.assertRefused("is not a directory", paths.mountpoint_exists, str(self.tmp), "a/b")

    def test_root_that_is_a_file_is_refused_not_a_traceback(self):
        (self.tmp / "f").write_text("")
        self.assertRefused("is not a directory", paths.mountpoint_exists, str(self.tmp / "f"), "x")
        self.assertRefused("is not a directory", paths.ensure_home_dir, str(self.tmp / "f"), "x")

    def test_existing_file_mountpoint_is_fine(self):
        (self.tmp / "f").write_text("")
        self.assertTrue(paths.mountpoint_exists(str(self.tmp), "f"))


class EnsureMountpoint(PathsTest):
    def test_ensure_mountpoint_creates_dirs_and_file(self):
        root = str(self.tmp)
        self.assertEqual(paths.ensure_mountpoint(root, "x/y", True), f"{root}/x/y")
        self.assertTrue((self.tmp / "x/y").is_dir())
        paths.ensure_mountpoint(root, "x/f", False)
        st = os.lstat(self.tmp / "x/f")
        self.assertTrue(stat.S_ISREG(st.st_mode))
        self.assertEqual(st.st_size, 0)
        self.assertEqual(stat.S_IMODE(st.st_mode), 0o400)
        self.assertEqual(stat.S_IMODE(os.lstat(self.tmp / "x/y").st_mode), 0o500)
        self.assertEqual(stat.S_IMODE(os.lstat(self.tmp / "x").st_mode) & 0o200, 0o200)

    def test_ensure_mountpoint_keeps_existing(self):
        (self.tmp / "d").mkdir()
        (self.tmp / "f").write_text("keep")
        paths.ensure_mountpoint(str(self.tmp), "d", True)
        paths.ensure_mountpoint(str(self.tmp), "f", False)
        self.assertEqual((self.tmp / "f").read_text(), "keep")

    def test_ensure_mountpoint_refuses_symlink_and_wrong_type(self):
        (self.tmp / "d").mkdir()
        (self.tmp / "f").write_text("")
        (self.tmp / "link").symlink_to(self.tmp / "d")
        self.assertRefused("contains a symlink", paths.ensure_mountpoint, str(self.tmp), "link", True)
        self.assertRefused("contains a symlink", paths.ensure_mountpoint, str(self.tmp), "link/x", True)
        self.assertRefused("is a directory", paths.ensure_mountpoint, str(self.tmp), "d", False)
        self.assertRefused("is not a directory", paths.ensure_mountpoint, str(self.tmp), "f", True)


if __name__ == "__main__":
    unittest.main()
