import argparse
import os
import sys

from agtbox import core, mounts
from agtbox.context import RunContext
from agtbox.discovery import discover_harnesses, discover_sandboxes
from agtbox.home import SKEL_CMD, Home
from agtbox.install import ensure_tools


def build_parser(sandbox_names, harness_names):
    p = argparse.ArgumentParser(
        prog="agtbox.py", allow_abbrev=False,
        description="Run an AI coding agent in an unprivileged sandbox.",
        epilog="Pass harness args after `--`, e.g. `%(prog)s claude -- --resume`.")
    p.add_argument("-a", dest="app_dir", default=os.getcwd(), metavar="DIR",
                   help="project directory, bound at the same path inside (default: cwd)")
    p.add_argument("-w", dest="volumes", action="append", default=[], metavar="VOL",
                   help="extra dir, bound read-write at the same path (repeatable)")
    p.add_argument("-r", dest="ro_volumes", action="append", default=[], metavar="VOL",
                   help="extra dir, bound read-only at the same path (repeatable)")
    p.add_argument("-H", "--home", dest="home", default=core.DEFAULT_HOME, metavar="PATH",
                   help="the Agent Box home dir, mounted as $HOME inside "
                        "(default: %(default)s)")
    p.add_argument("-s", dest="sandbox", choices=tuple(sandbox_names),
                   help="sandbox (default: auto -- highest priority available)")
    p.add_argument("-b", dest="rebuild", action="store_true",
                   help="rebuild the sandbox image (no-op for sandboxes without one)")
    p.add_argument("-u", "--update", dest="update", action="store_true",
                   help="refresh the toolchain + the harness's packages, then run")
    p.add_argument("harness", choices=tuple(harness_names),
                   help="the harness to run (or `bash` for an audit shell)")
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
    argv = list(sys.argv[1:] if argv is None else argv)
    if "--" in argv:
        sep = argv.index("--")
        left, extra = argv[:sep], argv[sep + 1:]
    else:
        left, extra = argv, []

    sandboxes = discover_sandboxes()
    harnesses = discover_harnesses()
    ns = build_parser(list(sandboxes), list(harnesses)).parse_args(left)

    sandbox = resolve_sandbox(ns.sandbox, sandboxes)
    harness = harnesses[ns.harness]()

    app_dir = os.path.realpath(ns.app_dir)
    home_root = os.path.realpath(ns.home)
    core.ensure_agent_box()  # host-only, private under every sandbox (may hold the home)
    home = Home(home_root)
    paths = core.PER_ARCH_PATHS + tuple(harness.per_arch_paths)
    home.prepare(paths, harness.skills_dir)

    # Temporary (replaced by the config layers): built-in, sandbox, project, flags, skill.
    builtin = home.mount_entries(paths) + sandbox.mount_entries()
    entries = builtin + [mounts.Mount(app_dir, "rw", app_dir, mounts.PROJECT_DIR, "-a")]
    entries += [mounts.Mount(os.path.realpath(v), "rw", os.path.realpath(v), mounts.USER, "-w")
                for v in ns.volumes]
    entries += [mounts.Mount(os.path.realpath(v), "ro", os.path.realpath(v), mounts.USER, "-r")
                for v in ns.ro_volumes]
    if harness.skills_dir:
        entries.append(core.skill_mount(harness.skills_dir))
    own = [home_root, home.tmp_dir, core.AGENT_BOX]
    p = mounts.plan(entries, own, core.HIDDEN_DIR, core.HIDDEN_FILE)
    for w in p.warnings:
        print(f"Agent Box: warning: {w}", file=sys.stderr)
    for d in p.create:
        os.makedirs(d, exist_ok=True)

    env = core.resolve_env(harness.env_forward, harness.env_literal)
    ctx = RunContext(harness=harness, env=env, app_dir=app_dir, home=home, mounts=p.mounts,
                     install_mounts=mounts.plan(builtin, own, core.HIDDEN_DIR,
                                                core.HIDDEN_FILE).mounts,
                     extra_args=extra)

    if ns.rebuild:
        sandbox.rebuild()
    sandbox.prepare(ctx)
    try:
        code, _ = sandbox.capture(ctx, SKEL_CMD)
    finally:
        os.chmod(home.root, 0o700)  # cp -a copies /etc/skel's own mode onto the root
    if code != 0:
        print("Agent Box: warning: couldn't copy /etc/skel into the home.", file=sys.stderr)
    ensure_tools(ctx, sandbox, force=ns.update)
    harness.run(sandbox, ctx)
