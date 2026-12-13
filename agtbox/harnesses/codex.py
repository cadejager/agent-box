from agtbox import core
from agtbox.harnesses.base import Harness


class Codex(Harness):
    name = "codex"
    packages = ("@openai/codex",)
    env_forward = ("OPENAI_BASE_URL", "OPENAI_API_KEY", "CODEX_API_KEY")

    @property
    def binds(self):
        return [
            core.Bind(f"{core.AGENT_CONFIG}/codex", f"{core.HOME}/.codex"),
            core.skill_bind(f"{core.HOME}/.agents/skills"),
        ]
