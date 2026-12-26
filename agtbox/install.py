import os
import sys
import textwrap
from pathlib import Path

from agtbox import core, releases

_SCRIPT = Path(__file__).with_suffix(".sh")


def install_script(machine):
    """The install script for `machine`, assembled from the releases table."""
    consts, calls = releases.render(machine)
    return (_SCRIPT.read_text(encoding="utf-8")
            .replace("@CONSTS@", consts)
            .replace("@CALLS@", textwrap.indent(calls, "  ")))


def agt_env(packages, do_core):
    return [
        ("AGT_PREFIX", f"{core.HOME}/.local"),
        ("AGT_STAMP", core.STAMP),
        ("AGT_NPM_PKGS", " ".join(packages)),
        ("AGT_DO_CORE", "1" if do_core else "0"),
    ]


def ensure_tools(ctx, sandbox):
    """Install the core toolchain if its stamp is missing, and the harness's
    packages if its binary is missing. The install gets the run's env plus the
    AGT_* inputs."""
    home, harness = ctx.home, ctx.harness
    stamp = os.path.exists(home.host_path(core.STAMP))
    if stamp and os.path.lexists(home.host_path(harness.bin)):
        return
    print(f"Agent Box: setting up the toolchain in {home.root} (one-time)...", file=sys.stderr)
    pairs = list(ctx.env) + agt_env(harness.packages, do_core=not stamp)
    sandbox.install(ctx, install_script(sandbox.install_machine()), pairs)


def update_all(ctx, sandbox, packages):
    """Reinstall the core toolchain and `packages`."""
    pairs = list(ctx.env) + agt_env(packages, do_core=True)
    sandbox.install(ctx, install_script(sandbox.install_machine()), pairs)
