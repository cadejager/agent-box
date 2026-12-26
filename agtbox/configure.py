"""From config layers to mounts: the entries of every layer, the checks that
config and launch share, the report, and the config command."""
import copy
import io
import os
import sys
from dataclasses import dataclass

from agtbox import config, core, mounts, paths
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
    entries.append(mounts.Mount(project_dir, "rw", project_dir, mounts.PROJECT_DIR, "project dir"))
    if skills_dir:
        entries.append(mounts.skill_mount(skills_dir))
    return entries


def devices(files):
    """Every layer's devices, each once."""
    return list(dict.fromkeys(d for f in files for d in f.devices))


def check_config(files, home_base, project_dir):
    """Blocks (project dir, home, every host/project src and device) and no
    symlink in the home or a host/project src."""
    user = [f for f in files if f.kind in ("host", "project")]
    project = files[2]
    requests = [(project_dir, "project dir"), (home_base, f"home, {project.path}")]
    for f in user:
        requests += [(src, f.path) for _dst, src in f.rw + f.ro]
        requests += [(os.path.abspath(d), f.path) for d in f.devices]
    mounts.check_blocks(requests, mounts.blocks_from(files))

    checks = [(home_base, "home", project.path)]
    for f in user:
        checks += [(src, f"mounted at {core.tilde(dst, core.HOME)}", f.path) for dst, src in f.rw + f.ro]
    for path, what, origin in checks:
        paths.walk("/", path, f"{what}, {origin}")


def print_report(files, project_dir, home, plan, env_names, out, sandbox=None):
    """The config files, project, sandbox, home, mount tree, devices, env names
    and warnings."""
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
    print(f"devices: {' '.join(devices(files)) or 'none'}", file=out)
    print(f"env: {' '.join(env_names)}", file=out)
    for w in plan.warnings:
        print(f"warning: {w}", file=out)


def _tree_lines(plan):
    buf = io.StringIO()
    mounts.print_tree(plan, core.HOME, buf)
    return buf.getvalue().splitlines()


def own_roots(home):
    """Agent Box's own storage: the arch home and its /tmp dir."""
    return [home.root, home.tmp_dir]


def plan_for(files, home, sandbox, project_dir, skills_dir):
    """The mounts of a run, from every layer."""
    return mounts.plan(layer_entries(files, home, sandbox, project_dir, skills_dir),
                       own_roots(home))


def install_plan(home, sandbox):
    """The mounts of a toolchain install: the home's and the sandbox's own."""
    return mounts.plan(home.mount_entries() + sandbox.mount_entries(), own_roots(home))


def unconfigured(project_dir):
    return (f"Error: no Agent Box config for {project_dir}.\n"
            f"Run `agtbox.py config` there to set one up.")


def no_home(pfile):
    return (f"Error: {pfile}: no home set; this config predates agtbox.py config. "
            f"Remove it and run agtbox.py config.")


def requested(ns):
    """The command line's entries, resolved: rw and ro as {"dst", "src"} (dst is
    the path as typed, made absolute; src its realpath), and the home realpath'd."""
    def entry(p):
        return {"dst": core.tilde(core.normpath(os.path.abspath(p)), core.HOME),
                "src": os.path.realpath(p)}
    return ([entry(p) for p in ns.rw], [entry(p) for p in ns.ro],
            os.path.realpath(ns.home) if ns.home else None)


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


@dataclass
class Change:
    """What one `config` run would write to the project file `pfile`."""
    pfile: str
    exists: bool               # the project already has a config
    data: dict                 # the whole new config
    old_home: str | None
    rw: list                   # the entries being added
    ro: list
    devices: list


def resolve_change(ns, project_dir, builtin, host):
    """The project's config with the command line's entries added. Writes nothing."""
    pfile = config.project_path(project_dir, core.AGENT_BOX)
    exists = os.path.lexists(pfile)
    rw, ro, new_home = requested(ns)
    if exists:
        data = config.read_data(pfile)
        config.validate(data, pfile, core.HOME, "project")
    else:
        data = copy.deepcopy(config.SKELETON)
        data["home"] = config.default_home(builtin, host)
    old_home = data.get("home") or None
    if new_home:
        data["home"] = new_home
    if not data.get("home"):
        sys.exit(no_home(pfile))
    m = data.setdefault("mounts", {})
    for key, items in (("rw", rw), ("ro", ro)):
        m[key] = list(m.get(key, [])) + items
    old_devices = data.get("devices", [])
    new_devices = [d for d in dict.fromkeys(ns.devices) if d not in old_devices]
    data["devices"] = old_devices + new_devices
    core.refuse([f"{e['src']} does not exist" for e in rw + ro if not os.path.exists(e["src"])])
    return Change(pfile, exists, data, old_home, rw, ro, new_devices)


def print_change(change, host, out):
    """The entries being added, a new or changed home, and a host config to create."""
    home = change.data["home"]
    print(f"Changes to {change.pfile}{'' if change.exists else '  (new)'}:", file=out)
    for kind, items in (("rw", change.rw), ("ro", change.ro)):
        for e in items:
            linked = core.expand_tilde(e["dst"], core.HOME) != e["src"]
            print(f"  {kind}  {e['dst']} \u2192 {e['src']}"
                  f"{'  (through a symlink)' if linked else ''}", file=out)
    for d in change.devices:
        print(f"  device  {d}", file=out)
    if not change.exists:
        print(f"  home: {home}", file=out)
    elif home != change.old_home:
        print(f"  home: {change.old_home} \u2192 {home}", file=out)
    if not host.exists:
        print(f"  will create the host config {host.path}", file=out)


def write_change(change, host):
    """Write the project file, and an empty host config if there is none."""
    core.ensure_agent_box()
    ensure_private_tree(core.AGENT_BOX, ["config"])
    if not os.path.lexists(host.path):
        _write(host.path, config.SKELETON)
    _write(change.pfile, change.data)


def _write(path, data):
    core.replace_file(os.path.dirname(path), os.path.basename(path), config.to_text(data), 0o600)


def run_config(ns, sandbox):
    """Print the project's config and mount tree. With changes (or no config yet):
    resolve and validate them, print the result, confirm, write."""
    project_dir = core.project_dir(ns.project)
    builtin, host = config.load_base(core.HOME, core.AGENT_BOX)
    change = resolve_change(ns, project_dir, builtin, host)
    changed = bool(change.rw or change.ro or change.devices or ns.home) or not change.exists

    project = config.validate(change.data, change.pfile, core.HOME, "project")
    files = (builtin, host, project)
    home = Home(project.home)
    check_config(files, project.home, project_dir)
    plan = plan_for(files, home, sandbox, project_dir, "")

    out = sys.stdout
    if changed:
        print_change(change, host, out)
        print("\nThe result:", file=out)
    print_report(files, project_dir, home, plan, [k for k, _ in core.resolve_env(files)], out, sandbox)
    if not changed:
        return
    out.flush()
    _confirm(ns.yes)
    write_change(change, host)
    print(f"Wrote {change.pfile}.", file=out)
