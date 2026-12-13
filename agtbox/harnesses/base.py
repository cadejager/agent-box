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
    env_forward = ()
    env_literal = ()
    # Home-relative dir the bundled skill is mounted into ("" = none).
    skills_dir = ""
    # Home-relative paths holding CPU-specific files, stored per arch beside the
    # global core.PER_ARCH_PATHS.
    per_arch_paths = ()

    @property
    def bin(self):
        return f"{core.HOME}/.local/bin/{self.name}"

    def run(self, sandbox, ctx):
        """Run setup and the harness. Plugins may wrap this lifetime in a lock."""
        sandbox.run_setup(ctx)
        sandbox.run(ctx)
