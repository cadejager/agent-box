from agtbox.harnesses.base import Harness


class Claude(Harness):
    name = "claude"
    packages = ("@anthropic-ai/claude-code",)
    skills_dir = ".claude/skills"
