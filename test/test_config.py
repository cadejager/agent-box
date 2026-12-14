import json
import os
import shutil
import stat
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from agtbox import config
from agtbox.config import (
    BUILTIN_PATH,
    SKELETON,
    ConfigFile,
    load,
    parse,
    project_path,
    resolve_home,
)


class Parse(unittest.TestCase):
    def test_skeleton_round_trips_to_empty(self):
        c = parse(json.dumps(SKELETON), "f.json", "/h")
        self.assertEqual((c.home, c.block, c.rw, c.ro, c.hide, c.env),
                         (None, [], [], [], [], []))

    def test_skeleton_shape(self):
        self.assertEqual(SKELETON, {"home": "", "block": [],
                                    "mounts": {"rw": [], "ro": [], "hide": []}, "env": []})

    def test_env_parsed(self):
        c = parse('{"env":["A_1","B=x=y","C="]}', "f", "/h")
        self.assertEqual(c.env, ["A_1", "B=x=y", "C="])

    def test_plugin_vars_not_protected_by_core(self):
        # OPENCODE_DB belongs to the OpenCode plugin, TZ to podman: not the core.
        self.assertEqual(parse('{"env":["OPENCODE_DB=x.db", "TZ=UTC"]}', "f", "/h").env,
                         ["OPENCODE_DB=x.db", "TZ=UTC"])

    def test_agt_only_reserved_as_a_prefix(self):
        self.assertEqual(parse('{"env":["MY_AGT_X", "AGTX"]}', "f", "/h").env, ["MY_AGT_X", "AGTX"])

    def test_no_env_key_is_empty(self):
        self.assertEqual(parse('{}', "f", "/h").env, [])

    def test_builtin_config_env_terminal_and_locale_only(self):
        # No proxies and nothing harness-specific: the user configures those.
        self.assertEqual(load(BUILTIN_PATH, "/h", create=False).env,
                         ["TERM", "COLORTERM", "LANG", "LANGUAGE", "LC_ALL", "LC_CTYPE"])

    def test_tilde_expands_and_star_kept(self):
        c = parse('{"home":"~/b","block":["~","~/x/*"],"mounts":{"ro":["/uenv"]}}', "f", "/h")
        self.assertEqual((c.home, c.block, c.ro), ("/h/b", ["/h", "/h/x/*"], ["/uenv"]))

    def test_errors_name_the_file(self):
        for text in ['{', '{"hom":""}', '{"mounts":{"block":[]}}', '{"mounts":{"rw":"x"}}',
                     '{"mounts":{"ro":["rel/path"]}}', '{"block":["/a*b"]}',
                     '{"block":["/a/*/b"]}', '{"home":3}', '[]', '{"mounts":[]}',
                     '{"mounts":{"hide":[true]}}', '{"home":"rel"}', '{"block":["~user/x"]}',
                     '{"env":{}}', '{"env":"A"}', '{"env":[1]}', '{"env":["=x"]}',
                     '{"env":["1A"]}', '{"env":["A-B"]}', '{"env":["HOME"]}',
                     '{"env":["PATH=/x"]}', '{"env":["A","A=1"]}',
                     '{"env":["A=x\\u0000y"]}', '{"env":["npm_config_prefix=/x"]}',
                     '{"env":["NPM_CONFIG_PREFIX"]}', '{"env":["AGT_PREFIX=/x"]}',
                     '{"env":["AGT_ANYTHING"]}']:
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
        real_link = os.link

        def racing_link(src, dst, *a, **kw):
            if dst == str(f):
                f.write_text('{"home": "/z"}')
                raise FileExistsError(dst)
            return real_link(src, dst, *a, **kw)

        with mock.patch("os.link", racing_link):
            c = load(str(f), "/h", create=True)
        self.assertEqual(c.home, "/z")
        self.assertEqual([p.name for p in self.tmp.iterdir()], ["c.json"])  # temp file removed

    def test_concurrent_skeleton_creation_never_reads_a_partial_file(self):
        import threading
        files = [str(self.tmp / f"c{i}.json") for i in range(150)]
        errors = []

        def worker(barrier):
            barrier.wait()
            for f in files:
                try:
                    load(f, "/h", create=True)
                except SystemExit as e:
                    errors.append(str(e.code))

        barrier = threading.Barrier(6)
        threads = [threading.Thread(target=worker, args=(barrier,)) for _ in range(6)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        self.assertEqual(errors, [])
        self.assertEqual(sorted(p.name for p in self.tmp.iterdir()), sorted(os.path.basename(f) for f in files))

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
        with mock.patch.object(config, "BUILTIN_PATH", str(self.tmp / "nope.json")), \
             self.assertRaises(SystemExit):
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
