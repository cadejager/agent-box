import os
import shutil
import stat
import tempfile
import unittest
from unittest import mock

from agtbox.symlinks import ensure_mountpoint, place


def rmtree_writable(path):
    for root, dirs, _files in os.walk(path):
        for d in dirs:
            p = os.path.join(root, d)
            if not os.path.islink(p):
                os.chmod(p, 0o700)
    shutil.rmtree(path, ignore_errors=True)


def mode(path):
    return stat.S_IMODE(os.lstat(path).st_mode)


class Owned(unittest.TestCase):
    def setUp(self):
        self.T = T = os.path.realpath(tempfile.mkdtemp())
        self.addCleanup(rmtree_writable, T)
        self.root = f"{T}/root"
        self.out = f"{T}/outside"
        os.makedirs(self.root)
        os.makedirs(self.out)

    def test_created_parents_are_0500_and_file_mountpoint_0400(self):
        ensure_mountpoint(self.root, "a/b/f", is_dir=False)
        self.assertEqual((mode(f"{self.root}/a"), mode(f"{self.root}/a/b")), (0o500, 0o500))
        self.assertEqual(mode(f"{self.root}/a/b/f"), 0o400)
        ensure_mountpoint(self.root, "a/d", is_dir=True)
        self.assertEqual(mode(f"{self.root}/a/d"), 0o500)

    def test_existing_dir_mode_is_untouched(self):
        os.makedirs(f"{self.root}/a")
        os.chmod(f"{self.root}/a", 0o750)
        ensure_mountpoint(self.root, "a/b", is_dir=True)
        self.assertEqual(mode(f"{self.root}/a"), 0o750)

    def test_creating_under_a_0500_parent_restores_its_mode(self):
        ensure_mountpoint(self.root, "a/b", is_dir=True)
        ensure_mountpoint(self.root, "a/c", is_dir=True)
        self.assertTrue(os.path.isdir(f"{self.root}/a/c"))
        self.assertEqual(mode(f"{self.root}/a"), 0o500)

    def test_symlink_in_the_way_of_a_mountpoint_is_deleted(self):
        os.symlink(self.out, f"{self.root}/m")
        ensure_mountpoint(self.root, "m", is_dir=True)
        self.assertFalse(os.path.islink(f"{self.root}/m"))
        self.assertTrue(os.path.isdir(f"{self.root}/m"))

    def test_symlinked_parent_is_deleted_not_followed(self):
        os.symlink(self.out, f"{self.root}/a")
        ensure_mountpoint(self.root, "a/b", is_dir=True)
        self.assertFalse(os.path.lexists(f"{self.out}/b"))
        self.assertFalse(os.path.islink(f"{self.root}/a"))
        self.assertEqual(mode(f"{self.root}/a"), 0o500)

    def test_wrong_type_mountpoint_is_an_error(self):
        os.makedirs(f"{self.root}/d")
        with self.assertRaises(OSError):
            ensure_mountpoint(self.root, "d", is_dir=False)

    def test_stale_link_is_replaced(self):
        os.symlink("/old", f"{self.root}/l")
        place(self.root, "l", "/new")
        self.assertEqual(os.readlink(f"{self.root}/l"), "/new")

    def test_identical_link_is_kept(self):
        place(self.root, "x/l", "/t")
        place(self.root, "x/l", "/t")
        self.assertEqual(os.readlink(f"{self.root}/x/l"), "/t")

    def test_real_file_in_the_way_of_a_link_is_an_error(self):
        open(f"{self.root}/f", "w").close()
        with self.assertRaises(OSError):
            place(self.root, "f", "/t")

    def test_link_parent_symlink_is_deleted_not_followed(self):
        os.symlink(self.out, f"{self.root}/p")
        place(self.root, "p/l", "/t")
        self.assertFalse(os.path.lexists(f"{self.out}/l"))
        self.assertEqual(os.readlink(f"{self.root}/p/l"), "/t")


    def test_link_removed_by_a_concurrent_launch_is_not_an_error(self):
        os.symlink(self.out, f"{self.root}/m")
        os.symlink("/old", f"{self.root}/l")
        real = os.unlink

        def raced(*a, **k):
            real(*a, **k)
            raise FileNotFoundError(a[0])

        with mock.patch("agtbox.symlinks.os.unlink", side_effect=raced):
            ensure_mountpoint(self.root, "m", is_dir=True)
            place(self.root, "l", "/new")
        self.assertTrue(os.path.isdir(f"{self.root}/m"))
        self.assertEqual(os.readlink(f"{self.root}/l"), "/new")


    def test_entry_gone_right_after_creation_is_an_oserror(self):
        with mock.patch("agtbox.symlinks._lstat", side_effect=[None, None]), \
                self.assertRaises(OSError):
            ensure_mountpoint(self.root, "m", is_dir=True)


if __name__ == "__main__":
    unittest.main()
