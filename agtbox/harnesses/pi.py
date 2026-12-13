from agtbox.harnesses.base import Harness


class Pi(Harness):
    name = "pi"
    packages = ("@earendil-works/pi-coding-agent",)
    skills_dir = ".agents/skills"
    # No env_forward: sign in with pi's own /login, which persists the credential
    # in ~/.pi/agent/auth.json in the home, like opencode. Keeps API keys out of
    # the host shell env.
