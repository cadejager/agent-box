import json
import os
import shutil
import stat
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from agtbox import config, core
from agtbox.config import (
    BUILTIN_PATH,
    SKELETON,
    ConfigFile,
    default_home,
    load,
    parse,
    project_path,
    to_text,
)


class Parse(unittest.TestCase):
    def test_duplicate_keys_in_each_object(self):
        for key, text in (
            ("block", '{"block":["/private"],"block":[]}'),
            ("rw", '{"mounts":{"rw":[],"rw":[]}}'),
            ("src", '{"mounts":{"ro":[{"src":"/private","src":"/x","dst":"/y"}]}}'),
            ("dst", '{"mounts":{"ro":[{"dst":"/private","src":"/x","dst":"/y"}]}}'),
        ):
            with self.assertRaisesRegex(SystemExit, f"file.json.*duplicate key '{key}'") as cm:
                parse(text, "file.json", "/h")
            self.assertNotIn("/private", str(cm.exception))
        c = parse('{"mounts":{"ro":[{"src":"/x","dst":"/x"},{"src":"/y","dst":"/y"}]}}', "f", "/h")
        self.assertEqual(len(c.ro), 2)

    def test_nul_in_paths(self):
        path = "/private\0"
        for data in ({"home": path}, {"block": [path]}, {"mounts": {"ro": [{"dst": path, "src": "/x"}]}}):
            with self.assertRaisesRegex(SystemExit, "null byte"):
                parse(json.dumps(data), "f.json", "/h")

    def test_env_errors_never_show_a_value(self):
        for entry, named in (("MY-KEY=sk-secret", "'MY-KEY' is not a valid"), ("KEY=sk-secret\0", "'KEY' contains a null"),
                             ({"KEY": "sk-secret"}, "got a dict"), ("HOME=sk-secret", "HOME is reserved")):
            with self.subTest(entry=entry), self.assertRaisesRegex(SystemExit, named) as cm:
                parse(json.dumps({"env": [entry]}), "f.json", "/h")
            self.assertNotIn("secret", str(cm.exception))

    def test_skeleton_round_trips_to_empty(self):
        c = parse(json.dumps(SKELETON), "f.json", "/h")
        self.assertEqual((c.home, c.block, c.rw, c.ro, c.devices, c.env),
                         (None, [], [], [], [], []))

    def test_skeleton_shape(self):
        self.assertEqual(SKELETON, {"home": "", "block": [],
                                    "mounts": {"rw": [], "ro": []},
                                    "devices": [], "env": []})

    def test_devices_kept_as_written(self):
        given = ["/dev/dri/renderD128", "nvidia.com/gpu=all", "/dev/a:/dev/b"]
        self.assertEqual(parse(json.dumps({"devices": given}), "f", "/h").devices, given)
        self.assertEqual(parse("{}", "f", "/h").devices, [])

    def test_bad_devices_refused(self):
        for value in ("/dev/x", [1], [""], ["/dev/x\0"], [{"dst": "/a", "src": "/a"}]):
            with self.subTest(value=value), self.assertRaisesRegex(SystemExit, "f.json: devices: "):
                parse(json.dumps({"devices": value}), "f.json", "/h")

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

    def test_entry_needs_exactly_dst_and_src(self):
        for e in ['{"dst":"/a"}', '{"dst":"/a","src":"/a","x":1}', '{"dst":"/a","src":3}', '[]']:
            with self.subTest(e=e), self.assertRaises(SystemExit) as cm:
                parse(f'{{"mounts":{{"rw":[{e}]}}}}', "f", "/h")
            self.assertIn("mounts.rw", str(cm.exception.code))

    def test_tilde_allowed_everywhere(self):
        text = '{"home":"~/h","mounts":{"ro":[{"dst":"~/d","src":"~/x"}]}}'
        for kind in ("builtin", "host", "project"):
            c = parse(text, "f", "/h", kind)
            self.assertEqual((c.home, c.ro), ("/h/h", [("/h/d", "/h/x")]))
        self.assertEqual(parse('{"home":"~"}', "f", "/h/", "project").home, "/h")

    def test_old_string_entry_refused(self):
        with self.assertRaises(SystemExit) as cm:
            parse('{"mounts": {"ro": ["/opt"]}}', "f.json", "/h")
        self.assertIn('f.json: mounts.ro: expected {"dst": ..., "src": ...}', str(cm.exception.code))

    def test_errors_name_the_file(self):
        for text in ['{', '{"hom":""}', '{"mounts":{"block":[]}}', '{"mounts":{"rw":"x"}}',
                     '{"mounts":{"ro":["rel/path"]}}', '{"block":["/a*b"]}',
                     '{"block":["/a/*/b"]}', '{"home":3}', '[]', '{"mounts":[]}',
                     '{"mounts":{"hide":[]}}', '{"home":"rel"}', '{"block":["~user/x"]}',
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

    def test_config_file_is_complete_before_it_replaces_the_old_one(self):
        f = self.tmp / "c.json"
        f.write_text("old")
        real, seen = os.replace, []

        def replace(src, dst):
            seen.append((f.read_text(), Path(src).read_text(), stat.S_IMODE(os.stat(src).st_mode)))
            real(src, dst)

        with mock.patch.object(core.os, "replace", replace):
            core.replace_file(str(self.tmp), "c.json", to_text(SKELETON), 0o600)
        self.assertEqual(seen, [("old", to_text(SKELETON), 0o600)])
        self.assertEqual(f.read_text(), to_text(SKELETON))
        self.assertEqual([p.name for p in self.tmp.iterdir()], ["c.json"])

    def test_builtin_config_is_valid_and_has_spec_entries(self):
        c = load(BUILTIN_PATH, "/h", "builtin")
        self.assertEqual(c.home, "/h/.agent-box/home")
        for b in ["/h", "/h/.agent-box", "/h/.agent-box/config.json", "/h/.agent-box/config/*",
                  "/h/.agent-box/passwd", "/h/.agent-box/group", "/run/*", "/var/run/*", "/proc/*"]:
            self.assertIn(b, c.block)
        for b in ["/h/.config", "/h/.local/share", "/h/Library",
                  "/h/Library/Application Support", "/h/Library/Application Support/Google",
                  "/h/.docker", "/h/snap"]:
            self.assertIn(b, c.block)
        self.assertFalse([b for b in c.block if "hidden-" in b])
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
