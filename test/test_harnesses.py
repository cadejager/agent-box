import unittest

from agtbox import core
from agtbox.harnesses.base import Harness
from agtbox.harnesses.bash import Bash
from agtbox.harnesses.claude import Claude
from agtbox.harnesses.codex import Codex
from agtbox.harnesses.pi import Pi
from agtbox.harnesses.opencode import Opencode

ALL = (Bash, Claude, Codex, Opencode, Pi)


class AgentContract(unittest.TestCase):
    def test_claude(self):
        a = Claude()
        self.assertEqual(a.name, "claude")
        self.assertIn("@anthropic-ai/claude-code", a.packages)
        self.assertIn("ANTHROPIC_API_KEY", a.env_forward)
        self.assertIn("CLAUDE_CODE_DISABLE_EXPERIMENTAL_BETAS=1", a.env_literal)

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

    def test_per_arch_paths(self):
        self.assertEqual(Pi().per_arch_paths,
                         (".pi/agent/npm", ".pi/agent/git", ".pi/agent/bin", ".pi/agent/tmp"))
        # Claude Code's native installer puts its executables in versions/ there.
        self.assertEqual(Claude().per_arch_paths, (".local/share/claude",))
        for cls in (Bash, Codex, Opencode):
            self.assertEqual(cls().per_arch_paths, (), cls.__name__)

    def test_no_binds(self):
        self.assertFalse(hasattr(Harness, "binds"))
        for cls in ALL:
            self.assertFalse(hasattr(cls(), "binds"), cls.__name__)

    def test_codex(self):
        self.assertIn("OPENAI_API_KEY", Codex().env_forward)

    def test_pi(self):
        a = Pi()
        self.assertEqual(a.packages, ("@earendil-works/pi-coding-agent",))
        self.assertEqual(a.env_forward, ())  # credentials come from /login

    def test_bash_is_degenerate(self):
        a = Bash()
        self.assertEqual(a.packages, ())                  # immutable default
        self.assertEqual(a.env_forward + a.env_literal, ())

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
