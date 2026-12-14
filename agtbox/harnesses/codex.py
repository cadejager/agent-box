from agtbox.harnesses.base import Harness


class Codex(Harness):
    name = "codex"
    packages = ("@openai/codex",)
    skills_dir = ".agents/skills"
