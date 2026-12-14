import importlib.util
import io
import os
import shutil
import stat
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import agtbox.core as _canon_core


def quiet_stderr(test):
    """Swallow the expected error/warning text so the suite's output stays clean."""
    patch = mock.patch("sys.stderr", io.StringIO())
    patch.start()
    test.addCleanup(patch.stop)


def fresh_core(home):
    """Load a SEPARATE copy of agtbox.core under a throwaway module name with HOME
    pointed at `home`. Must NOT reload the canonical agtbox.core: harnesses/sandboxes
    import `from agtbox import core` and read its constants live, so reloading the
    real module would leave them pointing at this (soon-deleted) tmp tree. Loading a
    distinct module name leaves the canonical module untouched."""
    saved = os.environ.get("HOME")
    os.environ["HOME"] = str(home)
    try:
        spec = importlib.util.spec_from_file_location("agtbox_core_fresh", _canon_core.__file__)
        m = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(m)
        return m
    finally:
        if saved is None:
            os.environ.pop("HOME", None)
        else:
            os.environ["HOME"] = saved


class _HomeCase(unittest.TestCase):
    """Shared helper: a throwaway $HOME tree, cleaned up after the test."""

    def _home(self):
        tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, tmp, ignore_errors=True)
        home = tmp / "home"
        home.mkdir()
        return home


class Constants(unittest.TestCase):
    def test_normalize_arch(self):
        self.assertEqual(_canon_core.normalize_arch("arm64"), "aarch64")
        self.assertEqual(_canon_core.normalize_arch("aarch64"), "aarch64")
        self.assertEqual(_canon_core.normalize_arch("x86_64"), "x86_64")

    def test_path_id_shape(self):
        d = Path(tempfile.mkdtemp()) / "my proj"
        d.mkdir()
        self.addCleanup(shutil.rmtree, d.parent, ignore_errors=True)
        pid = _canon_core.path_id(str(d), "_")
        self.assertRegex(pid, r"^my_proj_[0-9a-f]{12}$")
        self.assertEqual(_canon_core.path_id(str(d), "-")[:-13], "my_proj")

    def test_home_layout_constants(self):
        home = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, home, ignore_errors=True)
        c = fresh_core(home)
        self.assertEqual(c.AGENT_BOX, f"{home}/.agent-box")
        self.assertEqual(c.DEFAULT_HOME, f"{home}/.agent-box/home")
        self.assertEqual(c.STAMP, f"{home}/.local/lib/agent-box.stamp")

    def test_old_dirs_and_bind_helpers_are_gone(self):
        for gone in ("AGENT_TOOLS", "AGENT_CONFIG", "AGENT_STATE", "AGENT_CACHE",
                     "SHARED_BINDS", "claude_binds", "skill_bind", "ensure_sources",
                     "Bind", "normalize_paths"):
            self.assertFalse(hasattr(_canon_core, gone), gone)


class Helpers(unittest.TestCase):
    def test_arch_names(self):
        from agtbox import core
        self.assertEqual(core.arch_names("aarch64"),
                         {"narch": "arm64", "goarch": "arm64", "uvarch": "aarch64"})
        self.assertEqual(core.arch_names("x86_64"),
                         {"narch": "x64", "goarch": "amd64", "uvarch": "x86_64"})

    def test_arch_names_unsupported_exits(self):
        from agtbox import core
        quiet_stderr(self)
        with self.assertRaises(SystemExit):
            core.arch_names("riscv64")

    def test_kv(self):
        from agtbox import core
        self.assertEqual(core._kv("FOO=bar=baz"), ("FOO", "bar=baz"))


class ResolveEnv(unittest.TestCase):
    def resolve(self, harness_env=(), *layers, host=None):
        from agtbox import core
        from agtbox.config import ConfigFile
        files = [ConfigFile(path=f"f{i}", env=list(e)) for i, e in enumerate(layers)]
        host = host or {}
        with mock.patch.dict(os.environ, {k: v for k, v in host.items() if v is not None}):
            for k in [k for k, v in host.items() if v is None]:
                os.environ.pop(k, None)   # None = unset on the host
            return core.resolve_env(harness_env, files)

    def test_harness_pass_only_when_set(self):
        pairs = dict(self.resolve(["ANTHROPIC_API_KEY", "X=1"],
                                  host={"ANTHROPIC_API_KEY": None, "LANG": "en_US.UTF-8",
                                        "HTTPS_PROXY": "http://p"}))
        self.assertNotIn("LANG", pairs)                   # no generic list in code
        self.assertNotIn("HTTPS_PROXY", pairs)
        self.assertNotIn("ANTHROPIC_API_KEY", pairs)      # harness pass, unset
        self.assertEqual(pairs["X"], "1")                 # harness set
        pairs = dict(self.resolve(["ANTHROPIC_API_KEY"], host={"ANTHROPIC_API_KEY": "sek"}))
        self.assertEqual(pairs["ANTHROPIC_API_KEY"], "sek")

    def test_config_entries(self):
        pairs = dict(self.resolve((), [], ["X=1"], ["Y"], host={"Y": "v"}))
        self.assertEqual((pairs["X"], pairs["Y"]), ("1", "v"))

    def test_higher_layer_wins(self):
        self.assertEqual(dict(self.resolve((), ["X=1"], ["X=2"]))["X"], "2")
        self.assertNotIn("X", dict(self.resolve((), ["X=1"], ["X"], host={"X": None})))
        self.assertEqual(dict(self.resolve(["X=h"], ["X=1"]))["X"], "1")  # config > harness

    def test_project_overrides_builtin(self):
        pairs = dict(self.resolve((), ["LANG"], ["LANG=C"], host={"LANG": "en_US.UTF-8"}))
        self.assertEqual(pairs["LANG"], "C")

    def test_empty_value_and_equals_in_value(self):
        pairs = dict(self.resolve((), ["X=", "Y=a=b"]))
        self.assertEqual((pairs["X"], pairs["Y"]), ("", "a=b"))

    def test_agent_env_first_no_dupes(self):
        from agtbox import core
        pairs = self.resolve(["A=1"], ["LANG=C", "B"], host={"B": "2"})
        self.assertEqual(pairs[:len(core.AGENT_ENV)], [core._kv(e) for e in core.AGENT_ENV])
        names = [k for k, _ in pairs]
        self.assertEqual(len(names), len(set(names)))


class EnsurePlaceholders(_HomeCase):
    def test_created_0000_and_rechmodded(self):
        c = fresh_core(self._home())
        c.ensure_agent_box()
        c.ensure_placeholders()
        for p, isdir in ((c.HIDDEN_DIR, True), (c.HIDDEN_FILE, False)):
            st = os.lstat(p)
            self.assertEqual(stat.S_IMODE(st.st_mode), 0)
            self.assertEqual(stat.S_ISDIR(st.st_mode), isdir)
        os.chmod(c.HIDDEN_DIR, 0o755)
        os.chmod(c.HIDDEN_FILE, 0o644)
        c.ensure_placeholders()
        self.assertEqual(stat.S_IMODE(os.lstat(c.HIDDEN_DIR).st_mode), 0)
        self.assertEqual(stat.S_IMODE(os.lstat(c.HIDDEN_FILE).st_mode), 0)
        os.chmod(c.HIDDEN_DIR, 0o700)  # so cleanup can remove it

    def test_symlink_or_wrong_type_refused(self):
        quiet_stderr(self)
        c = fresh_core(self._home())
        c.ensure_agent_box()
        os.symlink("/tmp", c.HIDDEN_DIR)
        with self.assertRaises(SystemExit):
            c.ensure_placeholders()
        os.unlink(c.HIDDEN_DIR)
        os.unlink(c.HIDDEN_FILE)
        os.mkdir(c.HIDDEN_FILE)
        with self.assertRaises(SystemExit):
            c.ensure_placeholders()


class EnsureAgentBox(unittest.TestCase):
    def test_created_or_existing_dir_ends_up_0700(self):
        tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, tmp, ignore_errors=True)
        box = tmp / ".agent-box"
        old = os.umask(0)
        try:
            with mock.patch.object(_canon_core, "AGENT_BOX", str(box)):
                self.assertEqual(_canon_core.ensure_agent_box(), str(box))
                self.assertEqual(box.stat().st_mode & 0o777, 0o700)
                box.chmod(0o755)
                _canon_core.ensure_agent_box()
                self.assertEqual(box.stat().st_mode & 0o777, 0o700)
        finally:
            os.umask(old)


if __name__ == "__main__":
    unittest.main()


class AgentEnv(unittest.TestCase):
    def test_short_base_env(self):
        home = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, home, ignore_errors=True)
        c = fresh_core(home)
        self.assertEqual(c.AGENT_ENV, [f"HOME={home}", f"PATH={home}/.local/bin:/usr/bin:/bin",
                                       "PIP_BREAK_SYSTEM_PACKAGES=1"])


class SkillMount(_HomeCase):
    def test_skill_mount_shape_and_source_exists(self):
        b = _canon_core.skill_mount(".claude/skills")
        self.assertEqual(b.dst, f"{_canon_core.HOME}/.claude/skills/agent-box")
        from agtbox.mounts import SKILL
        self.assertEqual((b.kind, b.layer), ("ro", SKILL))
        self.assertEqual(b.src, _canon_core.SKILL_SRC)
        self.assertTrue(os.path.isfile(os.path.join(b.src, "SKILL.md")))

    def test_skill_frontmatter_matches_name_and_has_no_bare_colon(self):
        text = Path(_canon_core.SKILL_SRC, "SKILL.md").read_text()
        front = text.split("---")[1]
        self.assertIn(f"name: {_canon_core.SKILL_NAME}\n", front)
        desc = next(l for l in front.splitlines() if l.startswith("description:"))
        # an unquoted ": " inside a plain YAML scalar is a parse error
        self.assertNotIn(": ", desc[len("description:"):].replace('"', ""))
