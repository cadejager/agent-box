from agtbox.harnesses.base import Harness


class Codex(Harness):
    name = "codex"
    packages = ("@openai/codex",)
    default_args = ("--no-daemon",)
    skills_dir = ".agents/skills"
    ports = (1455,)   # login callback; the callback URL is fixed to 127.0.0.1:1455
                      # (a fresh container netns always takes 1455, so publishing anything else is dead weight)
