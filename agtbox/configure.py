"""From config layers to mounts: the entries of every layer, the checks that
create, add and launch share, and the `show` report."""
import io
import os

from agtbox import core, mounts, paths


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


def system_dsts(home, sandboxes):
    """`/`, the home's own mounts and every sandbox's system mounts."""
    out = ["/"] + [m.dst for m in home.mount_entries()]
    for cls in sandboxes.values():
        out += [m.dst for m in cls().mount_entries()]
    return sorted(set(out))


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


def check_config(files, home_base, project_dir, system):
    """Blocks (project dir, home, every host/project src and dst), no dst over a
    system mount, and no symlink in the home, a host/project src or an existing
    host/project hide."""
    user = [f for f in files if f.kind in ("host", "project")]
    project = files[2]
    requests = [(project_dir, "project dir"), (home_base, f"home, {project.path}")]
    for f in user:
        for dst, src in f.rw + f.ro:
            requests += [(src, f.path), (dst, f.path)]
    mounts.check_blocks(requests, mounts.blocks_from(files))

    errors = []
    for f in user:
        for dst, _src in f.rw + f.ro:
            hit = next((s for s in system if dst == s or mounts.is_within(s, dst)), None)
            if hit is not None:
                errors.append(f"{tilde(dst)} ({f.path}) would replace the sandbox's {hit}")
    checks = [(home_base, "home", project.path)]
    for f in user:
        checks += [(src, f"src of {tilde(dst)}", f.path) for dst, src in f.rw + f.ro]
        checks += [(h, "hide", f.path) for h in f.hide if os.path.lexists(h)]
    for path, what, origin in checks:
        link = paths.first_symlink(path)
        if link is not None:
            errors.append(f"{link} is a symlink (in {what}, {origin}). "
                          f"Recreate the entry with agtbox.py add.")
    _fail(errors)


def print_show(files, project_dir, home, plan, env_names, out):
    """The config files, project, home, mount tree, env names and warnings."""
    print("config:", file=out)
    for f in files:
        print(f"  {f.kind:<8}  {f.path}{'' if f.exists else '  (not present)'}", file=out)
    print(f"project: {project_dir}", file=out)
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


def run_create_add(ns, sandboxes):
    raise SystemExit("Error: not implemented")
