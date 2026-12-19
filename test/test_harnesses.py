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
        # Env comes from the config layers' `env`, not from code.
        for cls in ALL:
            for attr in ("env", "env_forward", "env_literal"):
                self.assertFalse(hasattr(cls(), attr), (cls.__name__, attr))

    def test_codex_declares_login_ports(self):
        self.assertEqual(Codex().ports, (1455,))

    def test_harnesses_default_to_no_ports(self):
        self.assertEqual(Bash().ports, ())
        self.assertEqual(Claude().ports, ())
        self.assertEqual(Opencode().ports, ())
        self.assertEqual(Pi().ports, ())

    def test_pi(self):
        a = Pi()
        self.assertEqual(a.packages, ("@earendil-works/pi-coding-agent",))

    def test_bash_is_degenerate(self):
        a = Bash()
        self.assertEqual(a.packages, ())                  # immutable default

    def test_opencode_v2_package(self):
        a = Opencode()
        self.assertEqual(a.packages, ("@opencode/cli",))

    def test_opencode_disables_service(self):
        self.assertEqual(Opencode().setup_args, ("service", "set", "disabled", "true"))
        for cls in (Claude, Codex, Bash):
            self.assertEqual(cls().setup_args, ())

    def test_default_args(self):
        self.assertEqual(Codex().default_args, ("--no-daemon",))
        self.assertEqual(Opencode().default_args, ("--standalone",))
        for cls in (Claude, Bash):
            self.assertEqual(cls().default_args, ())


if __name__ == "__main__":
    unittest.main()
