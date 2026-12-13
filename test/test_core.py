import importlib.util, io, os, shutil, sys, tempfile, unittest
from unittest import mock
from pathlib import Path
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
                     "SHARED_BINDS", "claude_binds", "skill_bind", "ensure_sources"):
            self.assertFalse(hasattr(_canon_core, gone), gone)


class BindType(unittest.TestCase):
    def test_defaults_to_read_write(self):
        from agtbox.core import Bind
        b = Bind("/src", "/dst")
        self.assertEqual((b.src, b.dst, b.ro), ("/src", "/dst", False))
        self.assertTrue(Bind("/s", "/d", True).ro)
        self.assertFalse(hasattr(b, "kind"))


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
    def test_generic_plus_harness_forward_only_when_set(self):
        from agtbox import core
        os.environ.pop("ANTHROPIC_API_KEY", None)
        os.environ["LANG"] = "en_US.UTF-8"
        pairs = dict(core.resolve_env(["ANTHROPIC_API_KEY"], ["X=1"]))
        self.assertEqual(pairs["LANG"], "en_US.UTF-8")   # generic forward, set
        self.assertNotIn("ANTHROPIC_API_KEY", pairs)      # harness forward, unset
        self.assertEqual(pairs["X"], "1")                 # harness literal
        os.environ["ANTHROPIC_API_KEY"] = "sek"
        pairs = dict(core.resolve_env(["ANTHROPIC_API_KEY"], []))
        self.assertEqual(pairs["ANTHROPIC_API_KEY"], "sek")


class NormalizePaths(_HomeCase):
    def setUp(self):
        quiet_stderr(self)

    def test_normalize_rw_wins_over_ro_with_warning(self):
        c = fresh_core(self._home())
        d = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, d, ignore_errors=True)
        app, _, ro = c.normalize_paths(str(d), [str(d)], [str(d)])
        self.assertEqual(ro, [])   # ro dropped because also rw

    def test_normalize_dedups_repeated_volumes(self):
        c = fresh_core(self._home())
        d = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, d, ignore_errors=True)
        _, vols, ro = c.normalize_paths(str(d), [str(d), str(d)], [str(d), str(d)])
        self.assertEqual(vols, [os.path.realpath(str(d))])   # repeated -w collapsed to one
        self.assertEqual(ro, [])                             # ...and ro-that-is-also-rw dropped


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
        self.assertTrue(b.ro)
        self.assertEqual(b.src, _canon_core.SKILL_SRC)
        self.assertTrue(os.path.isfile(os.path.join(b.src, "SKILL.md")))

    def test_skill_frontmatter_matches_name_and_has_no_bare_colon(self):
        text = Path(_canon_core.SKILL_SRC, "SKILL.md").read_text()
        front = text.split("---")[1]
        self.assertIn(f"name: {_canon_core.SKILL_NAME}\n", front)
        desc = [l for l in front.splitlines() if l.startswith("description:")][0]
        # an unquoted ": " inside a plain YAML scalar is a parse error
        self.assertNotIn(": ", desc[len("description:"):].replace('"', ""))


class PathChecks(_HomeCase):
    def setUp(self):
        quiet_stderr(self)
        self.home = self._home()
        self.c = fresh_core(self.home)

    def test_check_mount_paths_refuses_home_ancestors_and_agent_box(self):
        home = self.home
        for bad in (home, home.parent, "/", f"{home}/.agent-box", f"{home}/.agent-box/opencode"):
            with self.assertRaises(SystemExit, msg=str(bad)):
                self.c.check_mount_paths([str(bad)])

    def test_check_mount_paths_refuses_realpath_of_home(self):
        link = self.home.parent / "link"
        link.symlink_to(self.home)
        c = fresh_core(link)
        with self.assertRaises(SystemExit):
            c.check_mount_paths([str(self.home)])

    def test_check_mount_paths_allows_inside_home(self):
        home = self.home
        self.c.check_mount_paths([f"{home}/src/proj", f"{home}/.config", f"{home}/.agent-boxes"])

    def test_check_mount_paths_refuses_anything_in_agent_box(self):
        # Including other homes: ~/.agent-box is never mounted by hand.
        ab = f"{self.home}/.agent-box"
        for bad in (f"{ab}/home", f"{ab}/other-home", f"{ab}/opencode/h_abc/credentials.json",
                    f"{ab}/passwd"):
            with self.assertRaises(SystemExit, msg=bad):
                self.c.check_mount_paths([bad])

    def test_check_home_path_allows_homes_inside_agent_box_only(self):
        ab = f"{self.home}/.agent-box"
        self.c.check_home_path(f"{ab}/home", "bwrap")
        self.c.check_home_path(f"{ab}/other-home", "bwrap")
        for bad in (ab, str(self.home)):
            with self.assertRaises(SystemExit, msg=bad):
                self.c.check_home_path(bad, "bwrap")

    def test_component_not_prefix(self):
        self.c.check_mount_paths([f"{self.home}x"])

    def test_refusal_exit_code_and_message(self):
        err = io.StringIO()
        with mock.patch.object(sys, "stderr", err), self.assertRaises(SystemExit) as cm:
            self.c.check_mount_paths([str(self.home)])
        self.assertEqual(cm.exception.code, 1)
        self.assertIn(f"Error: refusing to mount {self.home}: ", err.getvalue())

    def test_check_home_path_same_checks(self):
        with self.assertRaises(SystemExit):
            self.c.check_home_path(str(self.home), "bwrap")
        self.c.check_home_path(f"{self.home}/.agent-box/home", "bwrap")

    def test_check_home_path_darwin_podman_outside_home(self):
        with mock.patch.object(sys, "platform", "darwin"):
            with self.assertRaises(SystemExit):
                self.c.check_home_path("/opt/h", "podman")
            self.c.check_home_path("/opt/h", "bwrap")
            self.c.check_home_path(f"{self.home}/h", "podman")


class PathChecksSymlinks(_HomeCase):
    def _linked(self):
        home = self._home()
        link = home.parent / "link"
        link.symlink_to(home)
        (home / ".agent-box" / "opencode").mkdir(parents=True)
        return home, link, fresh_core(link)

    def test_resolved_form_of_agent_box_refused(self):
        home, link, c = self._linked()
        for bad in (f"{home}/.agent-box", f"{home}/.agent-box/opencode", f"{home}/.agent-box/home"):
            with self.assertRaises(SystemExit, msg=bad), mock.patch.object(sys, "stderr", io.StringIO()):
                c.check_mount_paths([bad])

    def test_symlink_to_home_refused(self):
        home = self._home()
        c = fresh_core(home)
        evil = home.parent / "evil"
        evil.symlink_to(home)
        with self.assertRaises(SystemExit), mock.patch.object(sys, "stderr", io.StringIO()):
            c.check_mount_paths([str(evil)])
        sneaky = home.parent / "sneaky"
        sneaky.symlink_to(home / ".agent-box")
        (home / ".agent-box").mkdir()
        with self.assertRaises(SystemExit), mock.patch.object(sys, "stderr", io.StringIO()):
            c.check_mount_paths([str(sneaky)])
