from agtbox.harnesses.base import Harness


class Pi(Harness):
    name = "pi"
    packages = ("@earendil-works/pi-coding-agent",)
    skills_dir = ".agents/skills"
