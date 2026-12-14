import unittest

from agtbox import core
from agtbox.harnesses.base import Harness
from agtbox.harnesses.bash import Bash
from agtbox.harnesses.claude import Claude
from agtbox.harnesses.codex import Codex
from agtbox.harnesses.opencode import Opencode
from agtbox.harnesses.pi import Pi

ALL = (Bash, Claude, Codex, Opencode, Pi)


class AgentContract(unittest.TestCase):
    def test_claude(self):
        a = Claude()
        self.assertEqual(a.name, "claude")
        self.assertIn("@anthropic-ai/claude-code", a.packages)

    def test_bin_is_in_the_home_local_bin(self):
        for cls in (Claude, Codex, Opencode, Pi):
            a = cls()
            self.assertEqual(a.bin, f"{core.HOME}/.local/bin/{a.name}")
        self.assertEqual(Bash().bin, "/usr/bin/bash")

    def test_skills_dir(self):
        expected = {Claude: ".claude/skills", Codex: ".agents/skills",
                    Opencode: ".agents/skills", Pi: ".agents/skills", Bash: ""}
        for cls, skills in expected.items():
            self.assertEqual(cls().skills_dir, skills, cls.__name__)

    def test_no_per_arch_paths(self):
        # Each arch has a whole home of its own: no harness lists native-code paths.
        for cls in (Bash, Claude, Codex, Opencode, Pi):
            self.assertFalse(hasattr(cls(), "per_arch_paths"), cls.__name__)

    def test_no_binds(self):
        self.assertFalse(hasattr(Harness, "binds"))
        for cls in ALL:
            self.assertFalse(hasattr(cls(), "binds"), cls.__name__)

    def test_no_built_in_env(self):
        # Harness-specific vars come from the config layers' `env`, not from code.
        for cls in ALL:
            self.assertEqual(cls().env, (), cls.__name__)
            self.assertFalse(hasattr(cls(), "env_forward"), cls.__name__)
            self.assertFalse(hasattr(cls(), "env_literal"), cls.__name__)

    def test_harness_env_names_no_protected_var(self):
        # Agent Box sets these itself (podman appends TZ, OpenCode OPENCODE_DB):
        # a harness entry would duplicate or fight them.
        for cls in ALL:
            for entry in cls().env:
                self.assertNotIn(entry.partition("=")[0], core.ENV_PROTECTED, cls.__name__)

    def test_pi(self):
        a = Pi()
        self.assertEqual(a.packages, ("@earendil-works/pi-coding-agent",))

    def test_bash_is_degenerate(self):
        a = Bash()
        self.assertEqual(a.packages, ())                  # immutable default

    def test_opencode_v2_package(self):
        a = Opencode()
        self.assertEqual(a.packages, ("@opencode/cli",))
        self.assertEqual(a.obsolete_packages, ("opencode-ai",))

    def test_obsolete_packages_default_empty(self):
        for cls in (Claude, Codex, Bash):
            self.assertEqual(cls().obsolete_packages, ())

    def test_opencode_disables_service(self):
        self.assertEqual(Opencode().setup_args, ("service", "set", "disabled", "true"))
        for cls in (Claude, Codex, Bash):
            self.assertEqual(cls().setup_args, ())

    def test_opencode_standalone_by_default(self):
        self.assertEqual(Opencode().default_args, ("--standalone",))
        for cls in (Claude, Codex, Bash):
            self.assertEqual(cls().default_args, ())


if __name__ == "__main__":
    unittest.main()
