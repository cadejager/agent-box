import io
import json
import os
import shutil
import stat
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import agtbox
from agtbox import cli
from agtbox.discovery import discover_harnesses
from agtbox.home import Home


class CtrlC(unittest.TestCase):
    def test_ctrl_c_before_the_harness_exits_130_without_a_traceback(self):
        with mock.patch.object(cli, "discover_sandboxes", side_effect=KeyboardInterrupt), \
             self.assertRaises(SystemExit) as cm:
            cli.main(["claude"])
        self.assertEqual(cm.exception.code, 130)


class EntryPoint(unittest.TestCase):
    def test_minimum_python(self):
        with mock.patch.object(sys, "version_info", (3, 10)), self.assertRaisesRegex(SystemExit, "3.11"):
            agtbox.main()
        for version in ((3, 11), (3, 14)):
            with mock.patch.object(sys, "version_info", version), mock.patch.object(cli, "main") as run:
                agtbox.main()
                run.assert_called_once_with()

    def test_operational_errors(self):
        for failure, expected in (
            (subprocess.CalledProcessError(8, ["podman", "secret"]), "podman failed"),
            (PermissionError(13, "Permission denied", "/example"), "/example"),
        ):
            with mock.patch.object(cli, "_main", side_effect=failure), self.assertRaises(SystemExit) as cm:
                cli.main([])
            self.assertIn(expected, str(cm.exception))
            self.assertNotIn("secret", str(cm.exception))

    def test_deleted_working_directory_is_named(self):
        with mock.patch("os.getcwd", side_effect=FileNotFoundError(2, "No such file or directory")):
            for command in ("bash", "config"):
                with self.assertRaisesRegex(SystemExit, "current directory no longer exists"):
                    cli.main([command, "-s", "bwrap"])


class Parser(unittest.TestCase):
    def parse(self, *args):
        return cli.build_parser(["bwrap", "podman"], ["bash", "claude"]).parse_args(list(args))

    def exits(self, *args):
        with self.assertRaises(SystemExit) as cm, mock.patch("sys.stderr", io.StringIO()), \
                mock.patch("sys.stdout", io.StringIO()):
            self.parse(*args)
        return cm.exception.code

    def test_commands_and_harnesses_do_not_collide(self):
        self.assertTrue(set(cli.COMMANDS).isdisjoint(discover_harnesses()))

    def test_harness_subparser_flags(self):
        ns = self.parse("claude", "-s", "bwrap", "-p", "/x")
        self.assertEqual((ns.command, ns.sandbox, ns.project), ("claude", "bwrap", "/x"))
        self.assertEqual(self.parse("bash", "--project", "/y").project, "/y")
        self.assertIsNone(self.parse("claude").project)

    def test_config_flags(self):
        ns = self.parse("config", "-w", "/a", "-w", "/b", "-r", "/c", "-H", "/h", "-y")
        self.assertEqual((ns.rw, ns.ro, ns.home, ns.yes),
                         (["/a", "/b"], ["/c"], "/h", True))
        ns = self.parse("config", "-p", "/p", "-s", "bwrap")
        self.assertEqual((ns.command, ns.project, ns.rw, ns.yes, ns.sandbox),
                         ("config", "/p", [], False, "bwrap"))

    def test_config_devices(self):
        self.assertEqual(self.parse("config", "-d", "/dev/a", "-d", "/dev/b").devices,
                         ["/dev/a", "/dev/b"])
        self.assertEqual(self.parse("config").devices, [])
        self.assertEqual(self.exits("bash", "-d", "/dev/a"), 2)

    def test_update_build_flags(self):
        self.assertEqual(self.parse("update", "-s", "podman", "--home", "/h").home, "/h")
        self.assertEqual(self.parse("build", "-s", "bwrap").sandbox, "bwrap")

    def test_old_top_level_flags_are_gone(self):
        for args in (["-a", "/x", "claude"], ["claude", "-w", "/x"], ["claude", "-u"],
                     ["claude", "-b"], ["claude", "-H", "/h"], ["--print-mounts", "claude"],
                     ["config", "-x", "/x"], ["build", "-p", "/x"], ["update", "-p", "/x"]):
            with self.subTest(args=args):
                self.assertEqual(self.exits(*args), 2)

    def test_a_command_is_required_and_each_has_its_own_help(self):
        self.assertEqual(self.exits(), 2)
        for cmd in ("config", "claude", "update", "build"):
            self.assertEqual(self.exits(cmd, "-h"), 0)

    def test_bad_sandbox_exits_2(self):
        self.assertEqual(self.exits("claude", "-s", "nope"), 2)

    def test_args_after_dashdash_only_for_a_harness(self):
        with self.assertRaises(SystemExit) as cm, mock.patch("sys.stderr", io.StringIO()):
            cli.main(["config", "--", "x"])
        self.assertEqual(cm.exception.code, 2)


class SkeletonChmod(unittest.TestCase):
    def test_root_is_rechmodded_even_if_the_capture_raises(self):
        tmp = Path(os.path.realpath(tempfile.mkdtemp()))
        self.addCleanup(shutil.rmtree, tmp, ignore_errors=True)
        box, app = tmp / "box", tmp / "app"
        root = box / cli.core.ARCH        # the real home: the base's arch subdir
        app.mkdir()
        self.addCleanup(shutil.rmtree, Home(str(box)).tmp_dir, ignore_errors=True)
        agent_box = tmp / ".agent-box"
        (agent_box / "config").mkdir(parents=True)
        Path(cli.config.project_path(str(app), str(agent_box))).write_text(
            json.dumps({"home": str(box)}))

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

        old = os.umask(0o002)
        try:
            with mock.patch.object(cli, "discover_sandboxes", return_value={"fake": Fake}), \
                    mock.patch.object(cli.core, "AGENT_BOX", str(agent_box)), \
                    self.assertRaises(SystemExit) as cm:  # Ctrl-C -> exit 130
                cli.main(["bash", "-p", str(app)])
            self.assertEqual(cm.exception.code, 130)
        finally:
            os.umask(old)
        self.assertEqual(stat.S_IMODE(root.stat().st_mode), 0o700)
        # Host-only, created private whichever sandbox runs (not just bwrap's).
        self.assertEqual(stat.S_IMODE(agent_box.stat().st_mode), 0o700)


if __name__ == "__main__":
    unittest.main()
