import os
import shutil
import stat
import tempfile
import unittest
from types import SimpleNamespace

from agtbox.mounts import USER, Mount
from agtbox.resolve import is_trusted, resolve_request


class Resolve(unittest.TestCase):
    def setUp(self):
        self.T = T = os.path.realpath(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, T, ignore_errors=True)
        for d in ["a/b", "mnt/pe/arch/proj6", "mnt/pe/shared", "d", "deep/x", "deep/b"]:
            os.makedirs(f"{T}/{d}")
        open(f"{T}/file", "w").close()
        os.symlink(f"{T}/mnt/pe/arch", f"{T}/pe")
        os.symlink("/elsewhere", f"{T}/mnt/pe/arch/proj5")
        os.symlink("../shared", f"{T}/mnt/pe/arch/rel")
        os.symlink("../x", f"{T}/d/rel")
        self.trusted = {f"{T}/pe"}

    def r(self, path):
        return resolve_request(path, "ro", USER, "-r", trusted=lambda p: p in self.trusted)

    def test_dotdot_after_an_untrusted_link_is_refused(self):
        T = self.T
        os.symlink(f"{T}/deep/x", f"{T}/a/lnk")
        with self.assertRaisesRegex(SystemExit, r"'\.\.' after the symlink"):
            self.r(f"{T}/a/lnk/../b")

    def test_dotdot_after_a_trusted_link_is_refused(self):
        T = self.T
        with self.assertRaisesRegex(SystemExit, r"'\.\.' after the symlink"):
            self.r(f"{T}/pe/../a")

    def test_dotdot_without_a_link_is_lexical(self):
        T = self.T
        self.assertEqual(self.r(f"{T}/a/b/../b").dst, f"{T}/a/b")

    def test_missing_path_behind_an_untrusted_link_is_a_missing_bind(self):
        T = self.T
        os.symlink(f"{T}/deep", f"{T}/a/lnk")
        m = self.r(f"{T}/a/lnk/nothere")
        self.assertEqual((m.dst, m.kind), (f"{T}/a/lnk/nothere", "ro"))
        self.assertFalse(os.path.exists(m.src))

    def test_existing_path_behind_an_untrusted_link_places_the_link(self):
        T = self.T
        os.symlink(f"{T}/deep", f"{T}/a/lnk")
        self.assertEqual(self.r(f"{T}/a/lnk/x").kind, "symlink")

    def test_plain_path_is_a_bind_at_the_same_path(self):
        T = self.T
        self.assertEqual(self.r(f"{T}/a/b"), Mount(f"{T}/a/b", "ro", f"{T}/a/b", USER, "-r"))

    def test_trusted_link_last_binds_its_target_at_the_link_path(self):
        T = self.T
        self.assertEqual(self.r(f"{T}/pe"), Mount(f"{T}/pe", "ro", f"{T}/mnt/pe/arch", USER, "-r"))

    def test_trusted_link_mid_path_keeps_the_typed_path(self):
        T = self.T
        self.assertEqual(self.r(f"{T}/pe/proj6"),
                         Mount(f"{T}/pe/proj6", "ro", f"{T}/mnt/pe/arch/proj6", USER, "-r"))

    def test_untrusted_link_is_placed_with_its_text(self):
        T = self.T
        self.assertEqual(self.r(f"{T}/pe/proj5"),
                         Mount(f"{T}/pe/proj5", "symlink", "/elsewhere", USER, "-r",
                               want="ro", host=f"{T}/mnt/pe/arch/proj5"))

    def test_relative_text_is_made_absolute_when_a_trusted_link_was_crossed(self):
        self.assertEqual(self.r(f"{self.T}/pe/rel").src, f"{self.T}/mnt/pe/shared")

    def test_relative_text_is_kept_when_no_link_was_crossed(self):
        self.assertEqual(self.r(f"{self.T}/d/rel").src, "../x")

    def test_untrusted_link_inside_a_trusted_target_is_refused(self):
        T = self.T
        os.symlink(f"{T}/a", f"{T}/u")
        os.symlink(f"{T}/u/b", f"{T}/t")
        self.trusted.add(f"{T}/t")
        with self.assertRaises(SystemExit) as cm:
            self.r(f"{T}/t")
        self.assertIn("-r", str(cm.exception.code))
        self.assertIn(f"{T}/u", str(cm.exception.code))

    def test_link_loop_is_refused(self):
        T = self.T
        os.symlink(f"{T}/l2", f"{T}/l1")
        os.symlink(f"{T}/l1", f"{T}/l2")
        self.trusted |= {f"{T}/l1", f"{T}/l2"}
        with self.assertRaises(SystemExit):
            self.r(f"{T}/l1")

    def test_dotdot_inside_a_trusted_target_is_physical(self):
        T = self.T
        os.symlink(f"{T}/deep/x", f"{T}/al")
        os.symlink(f"{T}/al/../b", f"{T}/k")
        self.trusted |= {f"{T}/al", f"{T}/k"}
        self.assertEqual(self.r(f"{T}/k").src, f"{T}/deep/b")

    def test_request_path_is_normalized_lexically(self):
        cwd = os.getcwd()
        self.addCleanup(os.chdir, cwd)
        os.chdir(self.T)
        self.assertEqual(self.r("a/./b/../b/"), self.r(f"{self.T}/a/b"))

    def test_missing_target_of_a_trusted_link_gives_a_missing_bind(self):
        T = self.T
        os.symlink(f"{T}/nope", f"{T}/gone")
        self.trusted.add(f"{T}/gone")
        self.assertEqual(self.r(f"{T}/gone"), Mount(f"{T}/gone", "ro", f"{T}/nope", USER, "-r"))

    def test_file_mid_path_gives_a_missing_bind(self):
        T = self.T
        self.assertEqual(self.r(f"{T}/file/x"), Mount(f"{T}/file/x", "ro", f"{T}/file/x", USER, "-r"))


def fake_lstat(table):
    def lstat(path):
        return table[path]
    return lstat


def st(uid, mode):
    return SimpleNamespace(st_uid=uid, st_mode=mode)


LINK = stat.S_IFLNK | 0o777
DIR = stat.S_IFDIR | 0o755


class Trusted(unittest.TestCase):
    def table(self):
        return {"/a/b/link": st(0, LINK), "/a/b": st(0, DIR), "/a": st(0, DIR), "/": st(0, DIR)}

    def check(self, table):
        return is_trusted("/a/b/link", lstat=fake_lstat(table))

    def test_trusted_needs_root_link_and_root_unwritable_dirs_up_to_root(self):
        self.assertTrue(self.check(self.table()))
        t = self.table()
        t["/a/b/link"] = st(1000, LINK)
        self.assertFalse(self.check(t))
        for path in ("/a/b", "/a", "/"):
            for bad in (st(1000, DIR), st(0, stat.S_IFDIR | 0o775), st(0, stat.S_IFDIR | 0o1777)):
                with self.subTest(path=path, bad=bad):
                    t = self.table()
                    t[path] = bad
                    self.assertFalse(self.check(t))

    @unittest.skipIf(os.geteuid() == 0, "needs a non-root test user")
    def test_own_links_are_not_trusted(self):
        T = os.path.realpath(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, T, ignore_errors=True)
        os.symlink("/", f"{T}/l")
        self.assertFalse(is_trusted(f"{T}/l"))


if __name__ == "__main__":
    unittest.main()
