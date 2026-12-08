from agtbox import core
from agtbox.agents.base import Agent


class Pi(Agent):
    name = "pi"
    packages = ("@earendil-works/pi-coding-agent",)
    env_forward = ("ANTHROPIC_API_KEY", "OPENAI_API_KEY", "GEMINI_API_KEY",
                   "OPENROUTER_API_KEY", "DEEPSEEK_API_KEY", "GROQ_API_KEY",
                   "MISTRAL_API_KEY", "XAI_API_KEY")

    @property
    def binds(self):
        return [
            core.Bind(f"{core.AGENT_CONFIG}/pi", f"{core.HOME}/.pi"),
            # pi downloads native fd/rg here, so unlike the rest it is per arch.
            core.Bind(f"{core.AGENT_CACHE}/{core.ARCH}/pi/bin", f"{core.HOME}/.pi/agent/bin"),
            core.skill_bind(f"{core.HOME}/.agents/skills"),
        ]
