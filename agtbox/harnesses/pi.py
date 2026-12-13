from agtbox.harnesses.base import Harness


class Pi(Harness):
    name = "pi"
    packages = ("@earendil-works/pi-coding-agent",)
    skills_dir = ".agents/skills"
    # These hold native code, so unlike the rest of ~/.pi they are per arch: its
    # installed npm/git packages (which may have native addons), the fd/rg it
    # downloads, and its `pi -e` package cache.
    per_arch_paths = (".pi/agent/npm", ".pi/agent/git", ".pi/agent/bin", ".pi/agent/tmp")
    # No env_forward: sign in with pi's own /login, which persists the credential
    # in ~/.pi/agent/auth.json in the home, like opencode. Keeps API keys out of
    # the host shell env.
