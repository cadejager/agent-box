from abc import ABC

from agtbox import core


class Harness(ABC):
    """One AI coding CLI. Subclasses set `name` and override what they need.
    The sequence defaults are tuples (immutable) so the shared class-level default
    can't be mutated in place and leak between harnesses."""
    name = ""
    packages = ()
    obsolete_packages = ()
    default_args = ()
    setup_args = ()
    # Env entries this harness needs to work in the sandbox: "NAME" (passed when
    # set on the host) or "NAME=VALUE" (always set). User-specific vars (API keys,
    # endpoints, models) belong in the config layers' `env` instead.
    env = ()
    # Home-relative dir the bundled skill is mounted into ("" = none).
    skills_dir = ""

    @property
    def bin(self):
        return f"{core.HOME}/.local/bin/{self.name}"

    def run(self, sandbox, ctx):
        """Run setup and the harness. Plugins may wrap this lifetime in a lock."""
        sandbox.run_setup(ctx)
        sandbox.run(ctx)
