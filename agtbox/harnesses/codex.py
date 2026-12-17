from agtbox.harnesses.base import Harness


class Codex(Harness):
    name = "codex"
    packages = ("@openai/codex",)
    default_args = ("--no-daemon",)
    skills_dir = ".agents/skills"
