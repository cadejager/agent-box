import argparse
import os
import sys

from agtbox import config, configure, core, mounts, paths
from agtbox.context import RunContext
from agtbox.discovery import discover_harnesses, discover_sandboxes
from agtbox.home import SKEL_CMD, Home
from agtbox.install import ensure_tools, update_all

COMMANDS = ("update", "build", "show", "create", "add")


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
    sub.add_parser("show", parents=[sandbox, project], allow_abbrev=False,
                   help="print the project's configuration and planned mounts")
    for name, text in (("create", "write a new project config"),
                       ("add", "add to the project config")):
        c = sub.add_parser(name, parents=[project, home], allow_abbrev=False, help=text)
        c.add_argument("-w", dest="rw", action="append", default=[], metavar="PATH",
                       help="mount PATH read-write (repeatable)")
        c.add_argument("-r", dest="ro", action="append", default=[], metavar="PATH",
                       help="mount PATH read-only (repeatable)")
        c.add_argument("-x", dest="hide", action="append", default=[], metavar="PATH",
                       help="hide PATH's contents inside the sandbox (repeatable)")
        c.add_argument("-y", dest="yes", action="store_true",
                       help="apply without asking for confirmation")
    return p


def resolve_sandbox(name, sandboxes):
    if name:
        cls = sandboxes[name]
        if not cls.is_available():
            print(f"Error: sandbox '{name}' is selected but not installed.", file=sys.stderr)
            sys.exit(1)
        return cls()
    for _name, cls in sorted(sandboxes.items(), key=lambda kv: kv[1].priority, reverse=True):
        if cls.is_available():
            return cls()
    print(f"Error: no sandbox found (need one of: {', '.join(sorted(sandboxes))}).",
          file=sys.stderr)
    sys.exit(1)


def main(argv=None):
    """Ctrl-C before the harness takes over ends with status 130."""
    try:
        _main(argv)
    except KeyboardInterrupt:
        raise SystemExit(130) from None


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
    elif ns.command in ("create", "add"):
        configure.run_create_add(ns, sandboxes)
    elif ns.command == "show":
        _show(ns, sandboxes)
    else:
        _launch(ns, extra, sandboxes, harnesses)


def _project_dir(ns):
    return os.path.realpath(ns.project or os.getcwd())


def _project_files(project_dir):
    """The three layers, or None when the project has no config."""
    if not os.path.lexists(config.project_path(project_dir, core.AGENT_BOX)):
        return None
    return config.load_layers(project_dir, core.HOME, core.AGENT_BOX)


def _check_macos_home(sandbox, base):
    if sandbox.name == "podman" and sys.platform == "darwin" and not (
            mounts.is_within(base, os.path.realpath(core.HOME))):
        sys.exit(f"Error: the home must be under $HOME with podman on macOS "
                 f"(the VM can't reach {base}).")


def _own(home):
    return [home.root, home.tmp_dir, core.AGENT_BOX]


def _plan(files, project_dir, sandbox, sandboxes, skills_dir):
    """Check the configured paths and plan the mounts: (home, entries, plan)."""
    project = files[2]
    if not project.home:
        sys.exit(f"Error: {project.path}: no home set; this config predates agtbox.py create. "
                 f"Remove it and run agtbox.py create.")
    home = Home(project.home)
    configure.check_config(files, project.home, project_dir,
                           configure.system_dsts(home, sandboxes))
    _check_macos_home(sandbox, home.base)
    entries = configure.layer_entries(files, home, sandbox, project_dir, skills_dir)
    plan = mounts.plan(entries, _own(home), core.HIDDEN_DIR, core.HIDDEN_FILE)
    return home, entries, plan


def _install_plan(entries, home):
    """The install's mounts: the built-in and sandbox layers only, no hides."""
    return mounts.plan([e for e in entries if e.layer in (mounts.BUILTIN, mounts.SANDBOX)
                        and e.kind != "hide"], _own(home), core.HIDDEN_DIR, core.HIDDEN_FILE)


def _show(ns, sandboxes):
    sandbox = resolve_sandbox(ns.sandbox, sandboxes)
    project_dir = _project_dir(ns)
    files = _project_files(project_dir)
    if files is None:
        print(f"{project_dir} is not configured for Agent Box")
        sys.exit(1)
    home, _entries, plan = _plan(files, project_dir, sandbox, sandboxes, "")
    env_names = [k for k, _ in core.resolve_env(files)]
    configure.print_show(files, project_dir, home, plan, env_names, sys.stdout)


def _launch(ns, extra, sandboxes, harnesses):
    sandbox = resolve_sandbox(ns.sandbox, sandboxes)
    harness = harnesses[ns.command]()
    project_dir = _project_dir(ns)
    files = _project_files(project_dir)
    if files is None:
        sys.exit(f"Error: no Agent Box config for {project_dir}.\n"
                 f"Run `agtbox.py create` there to set one up.")
    home, entries, plan = _plan(files, project_dir, sandbox, sandboxes, harness.skills_dir)
    for w in plan.warnings:
        print(f"Agent Box: warning: {w}", file=sys.stderr)
    install = _install_plan(entries, home)

    core.ensure_agent_box()
    core.ensure_placeholders()
    home.prepare(harness.skills_dir)
    for c in plan.create:
        paths.ensure_mountpoint(*c)

    env = core.resolve_env(files)
    ctx = RunContext(harness=harness, env=env, project_dir=project_dir, home=home,
                     mounts=plan.mounts, install_mounts=install.mounts, extra_args=extra)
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
    _check_macos_home(sandbox, home.base)
    print(f"Agent Box: updating the toolchain in {home.root}", file=sys.stderr)
    install = _install_plan(home.mount_entries() + sandbox.mount_entries(), home)

    core.ensure_agent_box()
    home.prepare()
    for c in install.create:
        paths.ensure_mountpoint(*c)
    ctx = RunContext(harness=None, env=core.resolve_env(files), home=home,
                     install_mounts=install.mounts)
    sandbox.prepare(ctx)
    packages = sorted({p for h in harnesses.values() for p in h.packages})
    update_all(ctx, sandbox, packages)
