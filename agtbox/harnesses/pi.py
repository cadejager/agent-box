from agtbox.harnesses.base import Harness


class Pi(Harness):
    name = "pi"
    packages = ("@earendil-works/pi-coding-agent",)
    skills_dir = ".agents/skills"
    # Signs in with pi's own /login, which persists the credential in
    # ~/.pi/agent/auth.json in the home, like opencode: no API keys needed in env.
