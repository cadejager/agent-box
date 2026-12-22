import os
import shutil
import stat
import tempfile
import unittest
from pathlib import Path
from unittest import mock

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
    def test_walk_true_false(self):
        (self.tmp / "a/b").mkdir(parents=True)
        self.assertTrue(paths.walk(str(self.tmp), "a/b"))
        self.assertFalse(paths.walk(str(self.tmp), "a/zz/b"))

    def test_walk_refuses_symlink_parent_and_final(self):
        (self.tmp / "real/b").mkdir(parents=True)
        (self.tmp / "link").symlink_to(self.tmp / "real")
        self.assertRefused("contains a symlink", paths.walk, str(self.tmp), "link/b")
        self.assertRefused("contains a symlink", paths.walk, str(self.tmp), "link")

    def test_walk_refuses_file_parent(self):
        (self.tmp / "a").write_text("")
        self.assertRefused("is not a directory", paths.walk, str(self.tmp), "a/b")

    def test_root_that_is_a_file_is_refused_not_a_traceback(self):
        (self.tmp / "f").write_text("")
        self.assertRefused("is not a directory", paths.walk, str(self.tmp / "f"), "x")
        self.assertRefused("is not a directory", paths.ensure_home_dir, str(self.tmp / "f"), "x")

    def test_existing_file_mountpoint_is_fine(self):
        (self.tmp / "f").write_text("")
        self.assertTrue(paths.walk(str(self.tmp), "f"))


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


class AtOrInside(PathsTest):
    def test_same_inside_and_outside(self):
        (self.tmp / "a/b").mkdir(parents=True)
        (self.tmp / "ab").mkdir()
        a = str(self.tmp / "a")
        self.assertTrue(paths.at_or_inside(a, a))
        self.assertTrue(paths.at_or_inside(f"{a}/b", a))
        self.assertTrue(paths.at_or_inside(a, "/"))
        self.assertFalse(paths.at_or_inside(a, f"{a}/b"))
        self.assertFalse(paths.at_or_inside(str(self.tmp / "ab"), a))

    def test_paths_that_do_not_exist_compare_by_name(self):
        gone = str(self.tmp / "gone")
        self.assertTrue(paths.at_or_inside(gone, gone))
        self.assertTrue(paths.at_or_inside(f"{gone}/x", gone))
        self.assertFalse(paths.at_or_inside(gone, f"{gone}/x"))

    def test_symlinks_are_resolved_on_both_sides(self):
        (self.tmp / "real/x").mkdir(parents=True)
        (self.tmp / "link").symlink_to(self.tmp / "real")
        self.assertTrue(paths.at_or_inside(str(self.tmp / "link/x"), str(self.tmp / "real")))
        self.assertTrue(paths.at_or_inside(str(self.tmp / "real/x"), str(self.tmp / "link")))

    def test_two_names_for_one_directory_match(self):
        # What a case-insensitive filesystem reports for ~/library and ~/Library.
        for d in ("Library", "library"):
            (self.tmp / d / "x").mkdir(parents=True)
        real = os.path.samefile
        with mock.patch.object(paths.os.path, "samefile",
                               side_effect=lambda a, b: real(a, b) or a.lower() == b.lower()):
            self.assertTrue(paths.at_or_inside(str(self.tmp / "library/x"),
                                               str(self.tmp / "Library")))


if __name__ == "__main__":
    unittest.main()
