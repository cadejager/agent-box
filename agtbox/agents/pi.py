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
            # These hold native code, so unlike the rest of ~/.pi they are per arch:
            # the fd/rg pi downloads, its installed npm/git packages (which may have
            # native addons), and its `pi -e` package cache.
            core.Bind(f"{core.AGENT_CACHE}/{core.ARCH}/pi/bin", f"{core.HOME}/.pi/agent/bin"),
            core.Bind(f"{core.AGENT_TOOLS}/pi/npm", f"{core.HOME}/.pi/agent/npm"),
            core.Bind(f"{core.AGENT_TOOLS}/pi/git", f"{core.HOME}/.pi/agent/git"),
            core.Bind(f"{core.AGENT_CACHE}/{core.ARCH}/pi/tmp", f"{core.HOME}/.pi/agent/tmp"),
            core.skill_bind(f"{core.HOME}/.agents/skills"),
        ]
