import os
import shutil
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from agtbox import config, configure, core
from agtbox.config import ConfigFile


def files(rw=(), ro=(), block=(), devices=()):
    builtin = ConfigFile(path="builtin.json", kind="builtin", block=list(block), exists=True)
    host = ConfigFile(path="host.json", kind="host", exists=False)
    project = ConfigFile(path="p.json", kind="project", rw=list(rw), ro=list(ro),
                         devices=list(devices), exists=True)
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

    def test_tilde_under_a_symlinked_home_refused(self):
        project = config.parse('{"mounts":{"ro":[{"dst":"~/x","src":"~/x"}]}}',
                               "p.json", str(self.T / "link"), "project")
        msg = self.refused((files()[0], files()[1], project))
        self.assertIn(f"contains a symlink: {self.T / 'link'}", msg)

    def test_check_config_refuses_symlinked_home(self):
        msg = self.refused(files(), home=self.T / "link/box")
        self.assertIn("(home, p.json) contains a symlink", msg)

    def test_launch_check_leaves_a_hand_written_dst_over_a_system_mount(self):
        self.check(files(ro=[("/usr", str(self.T / "real"))]))

    def test_blocks_apply_to_src_not_dst(self):
        self.check(files(ro=[("/secret", str(self.T / "real"))], block=["/secret"]))
        msg = self.refused(files(ro=[("/h/x", str(self.T / "real"))], block=[str(self.T / "real")]))
        self.assertIn(f"refusing to mount {self.T / 'real'} (p.json)", msg)

    def test_first_symlink_is_reported(self):
        msg = self.refused(files(ro=[("/h/a", str(self.T / "link")),
                                     ("/opt/x", str(self.T / "link"))]))
        self.assertEqual(msg.count("Error: "), 1)


    def test_blocks_apply_to_devices(self):
        real = str(self.T / "real")
        self.check(files(devices=["/dev/null", "/dev/missing", "nvidia.com/gpu=all"], block=[real]))
        for device in (real, str(self.T), str(self.T / "link"), os.path.relpath(real)):
            with self.subTest(device=device):
                self.assertIn(f"it is or contains blocked {real}",
                              self.refused(files(devices=[device], block=[real])))


class Devices(unittest.TestCase):
    def test_layers_combined_without_repeats(self):
        fs = files(devices=["/dev/b", "/dev/a", "/dev/b"])
        fs[1].devices = ["/dev/a", "/dev/c"]
        self.assertEqual(configure.devices(fs), ["/dev/a", "/dev/c", "/dev/b"])


class Requested(unittest.TestCase):
    def test_requested_resolves_and_tildes(self):
        from types import SimpleNamespace
        T = Path(os.path.realpath(tempfile.mkdtemp()))
        self.addCleanup(shutil.rmtree, T, ignore_errors=True)
        (T / "h").mkdir()
        (T / "real").mkdir()
        (T / "h/link").symlink_to(T / "real")
        ns = SimpleNamespace(rw=[str(T / "h/link")], ro=[str(T / "real")],
                             home=str(T / "h/link"))
        with mock.patch.object(core, "HOME", str(T / "h")):
            rw, ro, home = configure.requested(ns)
            self.assertEqual(core.tilde(str(T / "h"), core.HOME), "~")
        self.assertEqual(rw, [{"dst": "~/link", "src": str(T / "real")}])
        self.assertEqual(ro, [{"dst": str(T / "real"), "src": str(T / "real")}])
        self.assertEqual(home, str(T / "real"))


class LayerEntries(unittest.TestCase):
    def test_no_sandbox_layer_when_sandbox_is_none(self):
        from agtbox.home import Home
        from agtbox.mounts import PROJECT, PROJECT_DIR, SANDBOX
        fs = files(rw=[("/h/d", "/real/d")])
        entries = configure.layer_entries(fs, Home("/base"), None, "/proj", "")
        self.assertFalse([e for e in entries if e.layer == SANDBOX])
        self.assertIn(("/h/d", "rw", "/real/d", PROJECT), [(e.dst, e.kind, e.src, e.layer) for e in entries])
        self.assertIn(("/proj", PROJECT_DIR), [(e.dst, e.layer) for e in entries])


if __name__ == "__main__":
    unittest.main()
