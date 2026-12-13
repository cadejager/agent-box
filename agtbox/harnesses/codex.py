from agtbox.harnesses.base import Harness


class Codex(Harness):
    name = "codex"
    packages = ("@openai/codex",)
    skills_dir = ".agents/skills"
    env_forward = ("OPENAI_BASE_URL", "OPENAI_API_KEY", "CODEX_API_KEY")
