import argparse
import os
import subprocess
import sys

from agtbox import config, configure, core, mounts
from agtbox.context import RunContext
from agtbox.discovery import discover_harnesses, discover_sandboxes
from agtbox.home import SKEL_CMD, Home
from agtbox.install import ensure_tools, update_all

COMMANDS = ("update", "build", "config")


def build_parser(sandbox_names, harness_names):
    p = argparse.ArgumentParser(
        prog="agtbox.py", allow_abbrev=False,
        description="Run an AI coding agent in an unprivileged sandbox.",
        epilog="Pass harness args after `--`, e.g. `%(prog)s claude -- --resume`.")
    sandbox = argparse.ArgumentParser(add_help=False)
    sandbox.add_argument("-s", dest="sandbox", choices=tuple(sandbox_names),
                         help="sandbox (default: auto -- highest priority available)")
    project = argparse.ArgumentParser(add_help=False)
    project.add_argument("-p", "--project", dest="project", metavar="DIR",
                         help="project directory (default: the current directory)")
    home = argparse.ArgumentParser(add_help=False)
    home.add_argument("-H", "--home", dest="home", metavar="HOME",
                      help="the Agent Box home dir, mounted as $HOME inside "
                           "(default: from the config files, normally ~/.agent-box/home)")
    sub = p.add_subparsers(dest="command", metavar="COMMAND", required=True)
    for name in harness_names:
        sub.add_parser(name, parents=[sandbox, project], allow_abbrev=False,
                       help=f"run {name} in the sandbox",
                       epilog=f"Pass {name}'s own args after `--`.")
    sub.add_parser("update", parents=[sandbox, home], allow_abbrev=False,
                   help="refresh the toolchain and every harness's packages in a home")
    sub.add_parser("build", parents=[sandbox], allow_abbrev=False,
                   help="update the sandbox image (no-op for sandboxes without one)")
    c = sub.add_parser("config", parents=[sandbox, project, home], allow_abbrev=False,
                       help="print the project's config and mounts; with flags, change it")
    c.add_argument("-w", dest="rw", action="append", default=[], metavar="PATH",
                   help="mount PATH read-write (repeatable)")
    c.add_argument("-r", dest="ro", action="append", default=[], metavar="PATH",
                   help="mount PATH read-only (repeatable)")
    c.add_argument("-d", dest="devices", action="append", default=[], metavar="DEVICE",
                   help="pass DEVICE, e.g. /dev/dri/renderD128, to the sandbox (repeatable)")
    c.add_argument("-y", dest="yes", action="store_true",
                   help="apply without asking for confirmation")
    return p


def resolve_sandbox(name, sandboxes, required=True):
    if name:
        cls = sandboxes[name]
        if not cls.is_available():
            print(f"Error: sandbox '{name}' is selected but not installed.", file=sys.stderr)
            sys.exit(1)
        return cls()
    for _name, cls in sorted(sandboxes.items(), key=lambda kv: kv[1].priority, reverse=True):
        if cls.is_available():
            return cls()
    if not required:
        return None
    print(f"Error: no sandbox found (need one of: {', '.join(sorted(sandboxes))}).",
          file=sys.stderr)
    sys.exit(1)


def main(argv=None):
    """Ctrl-C before the harness takes over ends with status 130."""
    try:
        _main(argv)
    except KeyboardInterrupt:
        raise SystemExit(130) from None
    except subprocess.CalledProcessError as exc:
        # Never print the whole command, which may contain private inputs.
        raise SystemExit(f"Error: {exc.cmd[0]} failed (status {exc.returncode}).") from None
    except OSError as exc:
        where = f" {exc.filename!r}:" if exc.filename else ""
        raise SystemExit(f"Error:{where} {exc.strerror or exc}") from None


def _main(argv):
    argv = list(sys.argv[1:] if argv is None else argv)
    if "--" in argv:
        sep = argv.index("--")
        left, extra = argv[:sep], argv[sep + 1:]
    else:
        left, extra = argv, []

    sandboxes = discover_sandboxes()
    harnesses = discover_harnesses()
    parser = build_parser(list(sandboxes), list(harnesses))
    ns = parser.parse_args(left)
    if extra and ns.command not in harnesses:
        parser.error("arguments after -- are only for a harness")

    if ns.command == "build":
        resolve_sandbox(ns.sandbox, sandboxes).rebuild()
    elif ns.command == "update":
        _update(ns, sandboxes, harnesses)
    elif ns.command == "config":
        configure.run_config(ns, resolve_sandbox(ns.sandbox, sandboxes, required=False))
    else:
        _launch(ns, extra, sandboxes, harnesses)


def _project_files(project_dir):
    """The three layers, or None when the project has no config."""
    if not os.path.lexists(config.project_path(project_dir, core.AGENT_BOX)):
        return None
    return config.load_layers(project_dir, core.HOME, core.AGENT_BOX)


def _plan(files, project_dir, sandbox, skills_dir):
    """Check the configured paths and plan the mounts: (home, plan)."""
    project = files[2]
    if not project.home:
        sys.exit(configure.no_home(project.path))
    home = Home(project.home)
    configure.check_config(files, project.home, project_dir)
    return home, configure.plan_for(files, home, sandbox, project_dir, skills_dir)


def _prepare_storage(home, plan):
    core.ensure_agent_box()
    home.prepare()
    plan.prepare_mountpoints()


def _launch(ns, extra, sandboxes, harnesses):
    sandbox = resolve_sandbox(ns.sandbox, sandboxes)
    harness = harnesses[ns.command]()
    project_dir = core.project_dir(ns.project)
    files = _project_files(project_dir)
    if files is None:
        sys.exit(configure.unconfigured(project_dir))
    home, plan = _plan(files, project_dir, sandbox, harness.skills_dir)
    for w in plan.warnings:
        print(f"Agent Box: warning: {w}", file=sys.stderr)
    install = configure.install_plan(home, sandbox)

    _prepare_storage(home, plan)

    env = core.resolve_env(files)
    ctx = RunContext(harness=harness, env=env, project_dir=project_dir, home=home,
                     mounts=plan.mounts, install_mounts=install.mounts,
                     devices=configure.devices(files), extra_args=extra)
    sandbox.prepare(ctx)
    try:
        code, _ = sandbox.capture(ctx, SKEL_CMD)
    finally:
        os.chmod(home.root, 0o700)  # cp -a copies /etc/skel's own mode onto the root
    if code != 0:
        print("Agent Box: warning: couldn't copy /etc/skel into the home.", file=sys.stderr)
    ensure_tools(ctx, sandbox)
    harness.run(sandbox, ctx)


def _update(ns, sandboxes, harnesses):
    sandbox = resolve_sandbox(ns.sandbox, sandboxes)
    files = config.load_base(core.HOME, core.AGENT_BOX)
    base = os.path.realpath(ns.home) if ns.home else config.default_home(*files)
    mounts.check_blocks([(base, "-H" if ns.home else "home")], mounts.blocks_from(files))
    home = Home(base)
    print(f"Agent Box: updating the toolchain in {home.root}", file=sys.stderr)
    install = configure.install_plan(home, sandbox)

    _prepare_storage(home, install)
    ctx = RunContext(harness=None, env=core.resolve_env(files), home=home,
                     install_mounts=install.mounts)
    sandbox.prepare(ctx)
    packages = sorted({p for h in harnesses.values() for p in h.packages})
    update_all(ctx, sandbox, packages)
