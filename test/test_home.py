import os
import shutil
import stat
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from agtbox import core
from agtbox.home import Home, ensure_private_tree, username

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


if __name__ == "__main__":
    unittest.main()
