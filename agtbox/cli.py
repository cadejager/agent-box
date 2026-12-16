import argparse
import os
import sys

from agtbox import config, core, mounts, resolve, symlinks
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
    p.add_argument("-x", dest="hides", action="append", default=[], metavar="PATH",
                   help="hide a path's contents inside the sandbox (repeatable)")
    p.add_argument("-H", "--home", dest="home", default=None, metavar="PATH",
                   help="the Agent Box home dir, mounted as $HOME inside "
                        "(default: from the config files, normally ~/.agent-box/home)")
    p.add_argument("-s", dest="sandbox", choices=tuple(sandbox_names),
                   help="sandbox (default: auto -- highest priority available)")
    p.add_argument("-b", dest="rebuild", action="store_true",
                   help="update the sandbox image (no-op for sandboxes without one)")
    p.add_argument("-u", "--update", dest="update", action="store_true",
                   help="refresh the toolchain + the harness's packages, then run")
    p.add_argument("--print-mounts", dest="print_mounts", action="store_true",
                   help="print the planned mounts as a tree and exit")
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


def layer_entries(files, home, sandbox, harness, app_dir, ns):
    """Every layer's mounts, lowest first: built-in, sandbox, host, project dir,
    project config, the command line, the skill."""
    builtin, host, project = files
    entries = home.mount_entries()
    entries += sandbox.mount_entries()
    for f, layer in ((builtin, mounts.BUILTIN), (host, mounts.HOST), (project, mounts.PROJECT)):
        entries += [resolve.resolve_request(v, "rw", layer, f.path) for v in f.rw]
        entries += [resolve.resolve_request(v, "ro", layer, f.path) for v in f.ro]
        entries += [mounts.Mount(v, "hide", None, layer, f.path) for v in f.hide]
    entries.append(mounts.Mount(app_dir, "rw", app_dir, mounts.PROJECT_DIR, "-a"))
    entries += [resolve.resolve_request(v, "rw", mounts.USER, "-w") for v in ns.volumes]
    entries += [resolve.resolve_request(v, "ro", mounts.USER, "-r") for v in ns.ro_volumes]
    entries += [mounts.Mount(os.path.abspath(v), "hide", None, mounts.USER, "-x")
                for v in ns.hides]
    if harness.skills_dir:
        entries.append(mounts.skill_mount(harness.skills_dir))
    return entries


def main(argv=None):
    """Ctrl-C before the harness takes over ends the launch with status 130."""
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
    ns = build_parser(list(sandboxes), list(harnesses)).parse_args(left)

    sandbox = resolve_sandbox(ns.sandbox, sandboxes)
    harness = harnesses[ns.harness]()

    app_dir = os.path.realpath(ns.app_dir)
    # Read only: nothing is created until every check has passed.
    files = config.load_layers(app_dir, core.HOME, core.AGENT_BOX, create=False)
    home_root = config.resolve_home(files, ns.home)                       # pass 1
    home = Home(home_root)
    entries = layer_entries(files, home, sandbox, harness, app_dir, ns)  # pass 2

    home_origin = "-H" if ns.home else next(f.path for f in reversed(files) if f.home)
    requests = [(app_dir, "-a"), (home_root, home_origin)]
    requests += [(path, e.origin) for e in entries
                 if e.layer in (mounts.HOST, mounts.PROJECT, mounts.USER) and e.kind in ("rw", "ro")
                 for path in (e.dst, e.src)]
    links = [e for e in entries if e.kind == "symlink" and e.layer != mounts.BUILTIN]
    mounts.check_blocks(requests, mounts.blocks_from(files), links=links)
    if sandbox.name == "podman" and sys.platform == "darwin" and not (
            mounts.is_within(home_root, os.path.realpath(core.HOME))):
        sys.exit(f"Error: the home must be under $HOME with podman on macOS "
                 f"(the VM can't reach {home_root}).")

    link_roots = [home.root, home.tmp_dir]
    own = [*link_roots, core.AGENT_BOX]
    plan = mounts.plan(entries, own, core.HIDDEN_DIR, core.HIDDEN_FILE, link_roots=link_roots)
    for w in plan.warnings:
        print(f"Agent Box: warning: {w}", file=sys.stderr)
    if ns.print_mounts:
        mounts.print_tree(plan, core.HOME, sys.stdout)
        return
    install = mounts.plan([e for e in entries if e.layer in (mounts.BUILTIN, mounts.SANDBOX)
                           and e.kind not in ("hide", "symlink")],
                          own, core.HIDDEN_DIR, core.HIDDEN_FILE)

    core.ensure_agent_box()
    config.load_layers(app_dir, core.HOME, core.AGENT_BOX, create=True)  # skeletons
    core.ensure_placeholders()
    home.prepare(harness.skills_dir)
    try:
        for e, parent in plan.mountpoints:
            symlinks.ensure_mountpoint(parent.src, os.path.relpath(e.dst, parent.dst),
                                       os.path.isdir(e.src))
        for e, parent in plan.links:
            symlinks.place(parent.src, os.path.relpath(e.dst, parent.dst), e.src)
    except OSError as err:
        sys.exit(f"Error: cannot create {e.dst} ({e.origin}): {err}")

    env = core.resolve_env(files)
    ctx = RunContext(harness=harness, env=env, app_dir=app_dir, home=home, mounts=plan.mounts,
                     install_mounts=install.mounts, extra_args=extra)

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
