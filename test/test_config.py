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
    default_home,
    load,
    parse,
    project_path,
    to_text,
    write_new,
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
        self.assertEqual(load(BUILTIN_PATH, "/h", "builtin").env,
                         ["TERM", "COLORTERM", "LANG", "LANGUAGE", "LC_ALL", "LC_CTYPE"])

    def test_tilde_expands_and_star_kept(self):
        c = parse('{"home":"~/b","block":["~","~/x/*"],'
                  '"mounts":{"ro":[{"dst":"/uenv","src":"/uenv"}]}}', "f", "/h")
        self.assertEqual((c.home, c.block, c.ro), ("/h/b", ["/h", "/h/x/*"], [("/uenv", "/uenv")]))

    def test_mapping_entries_parse_and_expand(self):
        c = parse('{"mounts": {"rw": [{"dst": "~/data", "src": "/gpfs/u/data/"}]}}', "f", "/home/u")
        self.assertEqual(c.rw, [("/home/u/data", "/gpfs/u/data")])

    def test_leading_double_slash_collapsed(self):
        c = parse('{"mounts": {"ro": [{"dst": "//mnt/a", "src": "//x"}]}, "block": ["//b"]}',
                  "f", "/h")
        self.assertEqual((c.ro, c.block), ([("/mnt/a", "/x")], ["/b"]))

    def test_old_string_entry_has_specific_message(self):
        with self.assertRaises(SystemExit) as cm:
            parse('{"mounts": {"ro": ["/opt"]}}', "f.json", "/h")
        msg = str(cm.exception.code)
        self.assertIn("f.json", msg)
        self.assertIn("old-format entry", msg)
        self.assertIn("Edit or remove f.json, then run agtbox.py config", msg)

    def test_entry_needs_exactly_dst_and_src(self):
        for e in ['{"dst":"/a"}', '{"dst":"/a","src":"/a","x":1}', '{"dst":"/a","src":3}', '[]']:
            with self.subTest(e=e), self.assertRaises(SystemExit) as cm:
                parse(f'{{"mounts":{{"rw":[{e}]}}}}', "f", "/h")
            self.assertIn("mounts.rw", str(cm.exception.code))

    def test_tilde_src_and_hide_only_in_builtin(self):
        for text in ['{"mounts":{"ro":[{"dst":"/a","src":"~/x"}]}}', '{"mounts":{"hide":["~/x"]}}']:
            for kind in ("host", "project"):
                with self.subTest(text=text, kind=kind), self.assertRaises(SystemExit) as cm:
                    parse(text, "f", "/h", kind)
                self.assertIn("must be an absolute path", str(cm.exception.code))
        c = parse('{"mounts":{"ro":[{"dst":"/a","src":"~/x"}],"hide":["~/y"]}}', "f", "/h", "builtin")
        self.assertEqual((c.ro, c.hide), ([("/a", "/h/x")], ["/h/y"]))

    def test_tilde_dst_allowed_everywhere(self):
        for kind in ("builtin", "host", "project"):
            c = parse('{"mounts":{"rw":[{"dst":"~/d","src":"/d"}]}}', "f", "/h", kind)
            self.assertEqual(c.rw, [("/h/d", "/d")])

    def test_project_home_must_be_absolute(self):
        with self.assertRaises(SystemExit) as cm:
            parse('{"home":"~/h"}', "f", "/h", "project")
        self.assertIn("must be an absolute path", str(cm.exception.code))
        self.assertEqual(parse('{"home":"~/h"}', "f", "/h", "host").home, "/h/h")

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

    def test_load_never_creates(self):
        f = self.tmp / "c.json"
        c = load(str(f), "/h", "host")
        self.assertFalse(f.exists())
        self.assertFalse(c.exists)
        self.assertEqual((c.home, c.rw, c.kind), (None, [], "host"))
        f.write_text("{}")
        self.assertTrue(load(str(f), "/h", "host").exists)

    def test_write_new_is_exclusive_and_0600(self):
        f = self.tmp / "c.json"
        write_new(str(f), {"home": "/a"})
        self.assertEqual(f.read_text(), to_text({"home": "/a"}))
        self.assertEqual(stat.S_IMODE(f.stat().st_mode), 0o600)
        with self.assertRaises(FileExistsError):
            write_new(str(f), {"home": "/b"})
        self.assertEqual(json.loads(f.read_text()), {"home": "/a"})
        self.assertEqual([p.name for p in self.tmp.iterdir()], ["c.json"])  # temp file removed

    def test_concurrent_creation_never_reads_a_partial_file(self):
        import threading
        files = [str(self.tmp / f"c{i}.json") for i in range(150)]
        errors = []

        def worker(barrier):
            barrier.wait()
            for f in files:
                try:
                    write_new(f, SKELETON)
                except FileExistsError:
                    pass
                try:
                    load(f, "/h", "host")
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
        c = load(BUILTIN_PATH, "/h", "builtin")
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
            config.load_layers("/src/p", "/h", str(self.tmp / "ab"))

    def test_load_layers_without_create_writes_nothing(self):
        ab = self.tmp / "ab"
        ab.mkdir()
        files = config.load_layers("/src/p", "/h", str(ab))
        self.assertEqual(list(ab.iterdir()), [])
        self.assertEqual([f.kind for f in files], ["builtin", "host", "project"])


class Helpers(unittest.TestCase):
    def test_project_path_uses_path_id(self):
        self.assertRegex(project_path("/src/my proj", "/h/.agent-box"),
                         r"^/h/\.agent-box/config/my_proj_[0-9a-f]{12}\.json$")

    def test_default_home_prefers_host_and_resolves(self):
        tmp = Path(os.path.realpath(tempfile.mkdtemp()))
        self.addCleanup(shutil.rmtree, tmp, ignore_errors=True)
        (tmp / "real").mkdir()
        (tmp / "link").symlink_to(tmp / "real")
        builtin = ConfigFile(path="b", home="/b/home")
        self.assertEqual(default_home(builtin, ConfigFile(path="h", home=str(tmp / "link/h"))),
                         str(tmp / "real/h"))
        self.assertEqual(default_home(builtin, ConfigFile(path="h")), "/b/home")

if __name__ == "__main__":
    unittest.main()
