from agtbox.harnesses.base import Harness


class Claude(Harness):
    name = "claude"
    packages = ("@anthropic-ai/claude-code",)
    skills_dir = ".claude/skills"
    env_forward = ("ANTHROPIC_BASE_URL", "ANTHROPIC_AUTH_TOKEN",
                   "ANTHROPIC_API_KEY", "ANTHROPIC_DEFAULT_SONNET_MODEL")
    env_literal = ("CLAUDE_CODE_DISABLE_EXPERIMENTAL_BETAS=1",)
