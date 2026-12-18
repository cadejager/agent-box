"""From config layers to mounts: the entries of every layer, the checks that
config and launch share, the report, and the config command."""
import io
import json
import os
import sys

from agtbox import config, core, mounts, paths
from agtbox.config import ConfigFile
from agtbox.home import Home, ensure_private_tree


def layer_entries(files, home, sandbox, project_dir, skills_dir):
    """Every layer's mounts, lowest first: built-in, sandbox (none when `sandbox`
    is None), host, project dir, project config, the skill."""
    builtin, host, project = files
    entries = home.mount_entries()
    if sandbox is not None:
        entries += sandbox.mount_entries()
    for f, layer in ((builtin, mounts.BUILTIN), (host, mounts.HOST), (project, mounts.PROJECT)):
        entries += [mounts.Mount(dst, "rw", src, layer, f.path) for dst, src in f.rw]
        entries += [mounts.Mount(dst, "ro", src, layer, f.path) for dst, src in f.ro]
        entries += [mounts.Mount(h, "hide", None, layer, f.path) for h in f.hide]
    entries.append(mounts.Mount(project_dir, "rw", project_dir, mounts.PROJECT_DIR, "project dir"))
    if skills_dir:
        entries.append(mounts.skill_mount(skills_dir))
    return entries


def tilde(path):
    """`path` as `~` or `~/...` when it is under $HOME."""
    if path == core.HOME:
        return "~"
    if mounts.is_within(path, core.HOME):
        return "~" + path[len(core.HOME.rstrip("/")):]
    return path


def _fail(errors):
    if errors:
        raise SystemExit("\n".join(f"Error: {e}" for e in errors))


def check_config(files, home_base, project_dir):
    """Blocks (project dir, home, every host/project src) and no symlink in the
    home, a host/project src or an existing host/project hide."""
    user = [f for f in files if f.kind in ("host", "project")]
    project = files[2]
    requests = [(project_dir, "project dir"), (home_base, f"home, {project.path}")]
    for f in user:
        requests += [(src, f.path) for _dst, src in f.rw + f.ro]
    mounts.check_blocks(requests, mounts.blocks_from(files))

    checks = [(home_base, "home", project.path)]
    for f in user:
        checks += [(src, f"mounted at {tilde(dst)}", f.path) for dst, src in f.rw + f.ro]
        checks += [(h, "hidden", f.path) for h in f.hide if os.path.lexists(h)]
    errors = []
    for path, what, origin in checks:
        link = paths.first_symlink(path)
        if link is not None:
            errors.append(f"{path} ({what}, {origin}) contains a symlink: {link}")
    _fail(errors)


def print_report(files, project_dir, home, plan, env_names, out, sandbox=None):
    """The config files, project, sandbox, home, mount tree, env names and warnings."""
    print("config:", file=out)
    for f in files:
        name = "built-in" if f.kind == "builtin" else f.kind
        print(f"  {name:<8}  {f.path}{'' if f.exists else '  (not present)'}", file=out)
    print(f"project: {project_dir}", file=out)
    print(f"sandbox: {sandbox.name if sandbox else 'none (its own mounts are added at launch)'}",
          file=out)
    print(f"home: {home.base} ({home.root})", file=out)
    print("mounts:", file=out)
    for line in _tree_lines(plan):
        print(f"  {line}", file=out)
    print(f"env: {' '.join(env_names)}", file=out)
    for w in plan.warnings:
        print(f"warning: {w}", file=out)


def _tree_lines(plan):
    buf = io.StringIO()
    mounts.print_tree(plan, core.HOME, buf)
    return buf.getvalue().splitlines()


def own_roots(home):
    """Agent Box's own storage: the arch home, its /tmp dir and ~/.agent-box."""
    return [home.root, home.tmp_dir, core.AGENT_BOX]


def plan_for(files, home, sandbox, project_dir, skills_dir):
    entries = layer_entries(files, home, sandbox, project_dir, skills_dir)
    return entries, mounts.plan(entries, own_roots(home), core.HIDDEN_DIR, core.HIDDEN_FILE)


def unconfigured(project_dir):
    return (f"Error: no Agent Box config for {project_dir}.\n"
            f"Run `agtbox.py config` there to set one up.")


def no_home(pfile):
    return (f"Error: {pfile}: no home set; this config predates agtbox.py config. "
            f"Remove it and run agtbox.py config.")


def requested(ns):
    """The command line's entries, resolved: rw and ro as {"dst", "src"} (dst is
    the path as typed, made absolute; src its realpath), hides and home realpath'd."""
    def entry(p):
        return {"dst": tilde(core.normpath(os.path.abspath(p))), "src": os.path.realpath(p)}
    return ([entry(p) for p in ns.rw], [entry(p) for p in ns.ro],
            [os.path.realpath(p) for p in ns.hide],
            os.path.realpath(ns.home) if ns.home else None)


def _expand(dst):
    return core.HOME if dst == "~" else core.HOME.rstrip("/") + dst[1:] if dst.startswith("~/") else dst


def _confirm(yes):
    """-y: warn and apply. Otherwise ask on the terminal; no terminal is an error."""
    if yes:
        print("WARNING: -y: applying the changes above without confirmation.", file=sys.stderr)
        return
    if not sys.stdin.isatty():
        sys.exit("Error: no terminal to confirm on; rerun with -y to apply without confirmation.")
    try:
        answer = input("Apply these changes? [y/N] ")
    except EOFError:
        answer = ""
    if answer.strip().lower() not in ("y", "yes"):
        print("Nothing changed.")
        sys.exit(1)


def run_config(ns, sandbox):
    """Print the project's config and mount tree. With changes (or no config yet):
    resolve and validate them, print the result, confirm, write."""
    project_dir = os.path.realpath(ns.project or os.getcwd())
    pfile = config.project_path(project_dir, core.AGENT_BOX)
    exists = os.path.lexists(pfile)
    builtin, host = config.load_base(core.HOME, core.AGENT_BOX)
    rw, ro, hides, new_home = requested(ns)
    changes = bool(rw or ro or hides or new_home) or not exists

    if exists:
        old = config.load(pfile, core.HOME, "project")
        with open(pfile) as f:
            data = json.load(f)
    else:
        old = ConfigFile(path=pfile, kind="project")
        data = json.loads(json.dumps(config.SKELETON))
        data["home"] = config.default_home(builtin, host)
    old_home = data.get("home") or None
    if new_home:
        data["home"] = new_home
    if not data.get("home"):
        sys.exit(no_home(pfile))
    m = data.setdefault("mounts", {})
    for key, items in (("rw", rw), ("ro", ro), ("hide", hides)):
        m[key] = list(m.get(key, [])) + items

    errors = []
    taken = {dst for dst, _src in old.rw + old.ro}
    for e in rw + ro:
        if not os.path.exists(e["src"]):
            errors.append(f"{e['src']} does not exist")
        if _expand(e["dst"]) in taken:
            errors.append(f"{e['dst']} is already in the project config ({pfile}); "
                          f"edit the file to change it")
    _fail(errors)
    project = config.parse(config.to_text(data), pfile, core.HOME, "project")
    files = (builtin, host, project)
    home = Home(project.home)
    check_config(files, project.home, project_dir)
    _entries, plan = plan_for(files, home, sandbox, project_dir, "")

    out = sys.stdout
    if changes:
        print(f"Changes to {pfile}{'' if exists else '  (new)'}:", file=out)
        for kind, items in (("rw", rw), ("ro", ro)):
            for e in items:
                mark = "  (through a symlink)" if _expand(e["dst"]) != e["src"] else ""
                print(f"  {kind}  {e['dst']} \u2192 {e['src']}{mark}", file=out)
        for h in hides:
            note = "" if os.path.lexists(h) else "  (does not exist yet; nothing is hidden until it does)"
            print(f"  hide  {h}{note}", file=out)
        if data["home"] != old_home or not exists:
            print(f"  home: {data['home']}" if not exists
                  else f"  home: {old_home} \u2192 {data['home']}", file=out)
        if not host.exists:
            print(f"  will create the host config {host.path}", file=out)
        print("\nThe result:", file=out)
    print_report(files, project_dir, home, plan, [k for k, _ in core.resolve_env(files)], out, sandbox)
    if not changes:
        return
    out.flush()
    _confirm(ns.yes)

    core.ensure_agent_box()
    ensure_private_tree(core.AGENT_BOX, ["config"])
    try:
        config.write_new(host.path, config.SKELETON)
    except FileExistsError:
        pass
    if exists:
        core.replace_file(os.path.dirname(pfile), os.path.basename(pfile),
                          config.to_text(data), 0o600)
    else:
        try:
            config.write_new(pfile, data)
        except FileExistsError:
            sys.exit(f"Error: {pfile} was created by another command meanwhile; "
                     f"nothing written. Run agtbox.py config again.")
    print(f"Wrote {pfile}.", file=out)
