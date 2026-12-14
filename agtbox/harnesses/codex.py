from agtbox.harnesses.base import Harness


class Codex(Harness):
    name = "codex"
    packages = ("@openai/codex",)
    skills_dir = ".agents/skills"
    ports = (1455, 1457)   # login callback server (default, 1457 fallback)
