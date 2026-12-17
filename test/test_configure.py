import os
import shutil
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from agtbox import configure, core
from agtbox.config import ConfigFile

SYSTEM = ["/", "/dev", "/etc", "/proc", "/tmp", "/usr", "/h"]


def files(rw=(), ro=(), hide=(), block=()):
    builtin = ConfigFile(path="builtin.json", kind="builtin", block=list(block), exists=True)
    host = ConfigFile(path="host.json", kind="host", exists=False)
    project = ConfigFile(path="p.json", kind="project", rw=list(rw), ro=list(ro),
                         hide=list(hide), exists=True)
    return builtin, host, project


class CheckConfig(unittest.TestCase):
    def setUp(self):
        self.T = Path(os.path.realpath(tempfile.mkdtemp()))
        self.addCleanup(shutil.rmtree, self.T, ignore_errors=True)
        for d in ("home", "proj", "real"):
            (self.T / d).mkdir()
        (self.T / "link").symlink_to(self.T / "real")
        patcher = mock.patch.object(core, "HOME", "/h")
        patcher.start()
        self.addCleanup(patcher.stop)

    def check(self, fs, home=None):
        configure.check_config(fs, str(home or self.T / "home"), str(self.T / "proj"))

    def refused(self, fs, home=None):
        with self.assertRaises(SystemExit) as cm:
            self.check(fs, home)
        return str(cm.exception.code)

    def test_check_config_refuses_symlinked_src(self):
        msg = self.refused(files(ro=[("/h/data", str(self.T / "link/x"))]))
        self.assertIn(f"Error: {self.T / 'link/x'} (mounted at ~/data, p.json) "
                      f"contains a symlink: {self.T / 'link'}", msg)

    def test_check_config_refuses_symlinked_home(self):
        msg = self.refused(files(), home=self.T / "link/box")
        self.assertIn("(home, p.json) contains a symlink", msg)

    def test_check_config_refuses_symlinked_existing_hide(self):
        (self.T / "real/secret").write_text("")
        msg = self.refused(files(hide=[str(self.T / "link/secret")]))
        self.assertIn("(hidden, p.json) contains a symlink", msg)
        self.check(files(hide=[str(self.T / "link/missing")]))   # a missing hide: not walked

    def test_system_dsts_refuses_dst_over_system_mount(self):
        for dst in ("/usr", "/", "/h", "/etc"):
            with self.subTest(dst=dst), self.assertRaises(SystemExit) as cm:
                configure.check_system_dsts(files(ro=[(dst, str(self.T / "real"))]), SYSTEM)
            self.assertIn("would replace the sandbox's", str(cm.exception.code))

    def test_dst_inside_system_mount_allowed(self):
        configure.check_system_dsts(files(rw=[("/h/data", str(self.T / "real")),
                                              ("/tmp/x", str(self.T / "real"))]), SYSTEM)

    def test_launch_check_leaves_a_hand_written_dst_over_a_system_mount(self):
        self.check(files(ro=[("/usr", str(self.T / "real"))]))

    def test_blocks_apply_to_dst(self):
        msg = self.refused(files(ro=[("/secret", str(self.T / "real"))], block=["/secret"]))
        self.assertIn("refusing to mount /secret (p.json)", msg)

    def test_every_problem_listed(self):
        msg = self.refused(files(ro=[("/h/a", str(self.T / "link")),
                                     ("/opt/x", str(self.T / "link"))]))
        self.assertEqual(msg.count("Error: "), 2)


class Requested(unittest.TestCase):
    def test_requested_resolves_and_tildes(self):
        from types import SimpleNamespace
        T = Path(os.path.realpath(tempfile.mkdtemp()))
        self.addCleanup(shutil.rmtree, T, ignore_errors=True)
        (T / "h").mkdir()
        (T / "real").mkdir()
        (T / "h/link").symlink_to(T / "real")
        ns = SimpleNamespace(rw=[str(T / "h/link")], ro=[str(T / "real")],
                             hide=[str(T / "h/link/x")], home=str(T / "h/link"))
        with mock.patch.object(core, "HOME", str(T / "h")):
            rw, ro, hide, home = configure.requested(ns)
            self.assertEqual(configure.tilde(str(T / "h")), "~")
        self.assertEqual(rw, [{"dst": "~/link", "src": str(T / "real")}])
        self.assertEqual(ro, [{"dst": str(T / "real"), "src": str(T / "real")}])
        self.assertEqual((hide, home), ([str(T / "real/x")], str(T / "real")))


class LayerEntries(unittest.TestCase):
    def test_no_sandbox_layer_when_sandbox_is_none(self):
        from agtbox.home import Home
        from agtbox.mounts import PROJECT, PROJECT_DIR, SANDBOX
        fs = files(rw=[("/h/d", "/real/d")], hide=["/real/d/.env"])
        entries = configure.layer_entries(fs, Home("/base"), None, "/proj", "")
        self.assertFalse([e for e in entries if e.layer == SANDBOX])
        self.assertIn(("/h/d", "rw", "/real/d", PROJECT), [(e.dst, e.kind, e.src, e.layer) for e in entries])
        self.assertIn(("/proj", PROJECT_DIR), [(e.dst, e.layer) for e in entries])


if __name__ == "__main__":
    unittest.main()
