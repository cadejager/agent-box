import json
import os
import shutil
import stat
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from agtbox import config
from agtbox.config import BUILTIN_PATH, SKELETON, ConfigFile, load, parse, project_path, resolve_home


class Parse(unittest.TestCase):
    def test_skeleton_round_trips_to_empty(self):
        c = parse(json.dumps(SKELETON), "f.json", "/h")
        self.assertEqual((c.home, c.block, c.rw, c.ro, c.hide), (None, [], [], [], []))

    def test_skeleton_shape(self):
        self.assertEqual(SKELETON, {"home": "", "block": [],
                                    "mounts": {"rw": [], "ro": [], "hide": []}})

    def test_tilde_expands_and_star_kept(self):
        c = parse('{"home":"~/b","block":["~","~/x/*"],"mounts":{"ro":["/uenv"]}}', "f", "/h")
        self.assertEqual((c.home, c.block, c.ro), ("/h/b", ["/h", "/h/x/*"], ["/uenv"]))

    def test_errors_name_the_file(self):
        for text in ['{', '{"hom":""}', '{"mounts":{"block":[]}}', '{"mounts":{"rw":"x"}}',
                     '{"mounts":{"ro":["rel/path"]}}', '{"block":["/a*b"]}',
                     '{"block":["/a/*/b"]}', '{"home":3}', '[]', '{"mounts":[]}',
                     '{"mounts":{"hide":[true]}}', '{"home":"rel"}', '{"block":["~user/x"]}']:
            with self.subTest(text=text):
                with self.assertRaises(SystemExit) as cm:
                    parse(text, "f.json", "/h")
                self.assertIn("f.json", str(cm.exception.code))
                self.assertTrue(str(cm.exception.code).startswith("Error: "))


class Load(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)

    def test_load_creates_skeleton_0600_only_when_asked(self):
        f = self.tmp / "c.json"
        c = load(str(f), "/h", create=False)
        self.assertFalse(f.exists())
        self.assertEqual((c.home, c.rw), (None, []))
        load(str(f), "/h", create=True)
        self.assertEqual(json.loads(f.read_text()), SKELETON)
        self.assertEqual(stat.S_IMODE(f.stat().st_mode), 0o600)

    def test_load_existing_file_raced_in_is_read(self):
        f = self.tmp / "c.json"
        real_open = os.open

        def racing_open(path, flags, *a):
            if path == str(f):
                f.write_text('{"home": "/z"}')
                raise FileExistsError(path)
            return real_open(path, flags, *a)

        with mock.patch("os.open", racing_open):
            c = load(str(f), "/h", create=True)
        self.assertEqual(c.home, "/z")

    def test_builtin_config_is_valid_and_has_spec_entries(self):
        c = load(BUILTIN_PATH, "/h", create=False)
        self.assertEqual(c.home, "/h/.agent-box/home")
        for b in ["/h", "/h/.agent-box", "/h/.agent-box/config.json", "/h/.agent-box/config/*",
                  "/run/*", "/var/run/*", "/proc/*"]:
            self.assertIn(b, c.block)
        for h in ["/h/.ssh", "/h/.config/gh", "/h/.config/google-chrome", "/h/.mozilla",
                  "/h/.local/share/keyrings", "/h/.lima"]:
            self.assertIn(h, c.hide)
        self.assertEqual((c.rw, c.ro), ([], []))

    def test_missing_builtin_is_an_error(self):
        with mock.patch.object(config, "BUILTIN_PATH", str(self.tmp / "nope.json")):
            with self.assertRaises(SystemExit):
                config.load_layers("/src/p", "/h", str(self.tmp / "ab"), create=False)

    def test_load_layers_creates_host_and_project_skeletons(self):
        ab = self.tmp / "ab"
        ab.mkdir()
        files = config.load_layers("/src/p", "/h", str(ab), create=True)
        self.assertEqual(len(files), 3)
        self.assertTrue((ab / "config.json").exists())
        self.assertTrue(Path(project_path("/src/p", str(ab))).exists())
        self.assertEqual(stat.S_IMODE((ab / "config").stat().st_mode), 0o700)

    def test_load_layers_without_create_writes_nothing(self):
        ab = self.tmp / "ab"
        ab.mkdir()
        config.load_layers("/src/p", "/h", str(ab), create=False)
        self.assertEqual(list(ab.iterdir()), [])


class Helpers(unittest.TestCase):
    def test_project_path_uses_path_id(self):
        self.assertRegex(project_path("/src/my proj", "/h/.agent-box"),
                         r"^/h/\.agent-box/config/my_proj_[0-9a-f]{12}\.json$")

    def test_resolve_home_precedence(self):
        def f(home):
            return ConfigFile(path="x", home=home, block=[], rw=[], ro=[], hide=[])
        self.assertEqual(resolve_home([f("/a"), f(None), f("/b")], None), "/b")
        self.assertEqual(resolve_home([f("/a"), f(None), f(None)], None), "/a")
        self.assertEqual(resolve_home([f("/a"), f("/b")], "/c"), "/c")


if __name__ == "__main__":
    unittest.main()
