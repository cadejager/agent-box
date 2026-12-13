import io
import os
import shutil
import stat
import tempfile
import unittest
from pathlib import Path
from unittest import mock
from agtbox import cli
from agtbox.home import Home


class CtrlC(unittest.TestCase):
    def test_ctrl_c_before_the_harness_exits_130_without_a_traceback(self):
        with mock.patch.object(cli, "discover_sandboxes", side_effect=KeyboardInterrupt), \
             self.assertRaises(SystemExit) as cm:
            cli.main(["claude"])
        self.assertEqual(cm.exception.code, 130)


class Parser(unittest.TestCase):
    def test_dynamic_choices_and_new_flags(self):
        p = cli.build_parser(["bwrap", "podman"], ["bash", "claude"])
        ns = p.parse_args(["-s", "bwrap", "-w", "/rw", "-r", "/ro", "-u", "claude"])
        self.assertEqual(ns.sandbox, "bwrap")
        self.assertEqual(ns.volumes, ["/rw"])
        self.assertEqual(ns.ro_volumes, ["/ro"])
        self.assertTrue(ns.update)
        self.assertEqual(ns.harness, "claude")
        ns = p.parse_args(["-x", "/a", "-x", "/b", "--print-mounts", "claude"])
        self.assertEqual(ns.hides, ["/a", "/b"])
        self.assertTrue(ns.print_mounts)

    def test_home_flag(self):
        from agtbox import core
        p = cli.build_parser(["bwrap"], ["claude"])
        self.assertIsNone(p.parse_args(["claude"]).home)  # from the config layers
        self.assertEqual(p.parse_args(["-H", "/x", "claude"]).home, "/x")
        self.assertEqual(p.parse_args(["--home", "/y", "claude"]).home, "/y")

    def test_bad_sandbox_exits_2(self):
        p = cli.build_parser(["bwrap"], ["claude"])
        with self.assertRaises(SystemExit) as cm, mock.patch("sys.stderr", io.StringIO()):
            p.parse_args(["-s", "nope", "claude"])
        self.assertEqual(cm.exception.code, 2)


class SkeletonChmod(unittest.TestCase):
    def test_root_is_rechmodded_even_if_the_capture_raises(self):
        tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, tmp, ignore_errors=True)
        box, app = tmp / "box", tmp / "app"
        root = box / cli.core.ARCH        # the real home: the base's arch subdir
        app.mkdir()
        self.addCleanup(shutil.rmtree, Home(str(box)).tmp_dir, ignore_errors=True)

        class Fake:
            name, priority = "fake", 1

            @classmethod
            def is_available(cls):
                return True

            def prepare(self, ctx):
                pass

            def mount_entries(self):
                return []

            def capture(self, ctx, cmd):
                os.chmod(root, 0o755)  # cp -a copied /etc/skel's mode, then died
                raise KeyboardInterrupt

        agent_box = tmp / ".agent-box"
        old = os.umask(0o002)
        try:
            with mock.patch.object(cli, "discover_sandboxes", return_value={"fake": Fake}), \
                    mock.patch.object(cli.core, "AGENT_BOX", str(agent_box)), \
                    mock.patch.object(cli.core, "HIDDEN_DIR", str(agent_box / "hidden-dir")), \
                    mock.patch.object(cli.core, "HIDDEN_FILE", str(agent_box / "hidden-file")), \
                    self.assertRaises(SystemExit) as cm:  # Ctrl-C -> exit 130
                cli.main(["-H", str(box), "-a", str(app), "bash"])
            self.assertEqual(cm.exception.code, 130)
        finally:
            os.umask(old)
        self.assertEqual(stat.S_IMODE(root.stat().st_mode), 0o700)
        # Host-only, created private whichever sandbox runs (not just bwrap's).
        self.assertEqual(stat.S_IMODE(agent_box.stat().st_mode), 0o700)


if __name__ == "__main__":
    unittest.main()
