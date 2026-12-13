from agtbox import core
from agtbox.harnesses.base import Harness


class Pi(Harness):
    name = "pi"
    packages = ("@earendil-works/pi-coding-agent",)
    # No env_forward: sign in with pi's own /login, which persists the credential
    # in ~/.pi/agent/auth.json (bound from AGENT_CONFIG), like opencode. Keeps
    # API keys out of the host shell env.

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
