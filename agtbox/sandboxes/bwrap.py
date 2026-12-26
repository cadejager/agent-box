import grp
import os
import subprocess

from agtbox import core
from agtbox.mounts import SANDBOX, Mount, is_within
from agtbox.sandboxes.base import Sandbox


def ensure_identity_files():
    """Write ~/.agent-box/{passwd,group}: the host's files plus the current user
    and groups when missing (e.g. LDAP users), bound over /etc/{passwd,group}."""
    core.ensure_agent_box()

    def sync_file(filename, host_path, current_lines):
        try:
            with open(host_path, "r") as f:
                content = f.read().splitlines()
        except OSError:
            content = []
        for line, marker in current_lines:
            if not any(existing.startswith(f"{marker}:") for existing in content):
                content.append(line)
        core.replace_file(core.AGENT_BOX, filename, "\n".join(content) + "\n")

    username = os.environ.get("USER") or str(os.getuid())
    shell = os.environ.get("SHELL") or "/bin/bash"

    passwd_lines = [
        (f"{username}:x:{os.getuid()}:{os.getgid()}::{core.HOME}:{shell}", username),
    ]

    groups = []
    seen = set()
    for gid in [os.getgid(), *os.getgroups()]:
        if gid in seen:
            continue
        seen.add(gid)
        try:
            group = grp.getgrgid(gid)
            groups.append((f"{group.gr_name}:x:{group.gr_gid}:{','.join(group.gr_mem)}", group.gr_name))
        except KeyError:
            groups.append((f"{gid}:x:{gid}:", str(gid)))

    sync_file("passwd", "/etc/passwd", passwd_lines)
    sync_file("group", "/etc/group", groups)


def parent_dirs(mounts):
    """The dirs bwrap creates in its own root to reach each mount: ancestors that
    are neither a mount nor inside one, parent first."""
    dsts = {m.dst for m in mounts}
    covers = [m.dst for m in mounts if m.kind in ("rw", "ro", "dev", "proc")]
    out = []
    for m in mounts:
        d = os.path.dirname(m.dst)
        while d != os.path.dirname(d):
            if d not in dsts and d not in out and not any(
                    d == c or is_within(d, c) for c in covers):
                out.append(d)
            d = os.path.dirname(d)
    return sorted(out, key=lambda p: p.split("/"))


class Bwrap(Sandbox):
    name = "bwrap"
    priority = 20            # preferred over podman when available

    def env_data(self, pairs):
        words = [w for name, value in pairs for w in ("--setenv", name, value)]
        return b"".join(os.fsencode(w) + b"\0" for w in words)

    def env_args(self, fd):
        return ["--args", str(fd)]

    def mount_entries(self):
        """The system dirs, read-only; resolv.conf's real path and the SLES CA store
        so the /etc symlinks into /run and /var resolve."""
        def ro(path, src=None, optional=False, prepared=False):
            return Mount(path, "ro", src or path, SANDBOX, self.name, optional, prepared=prepared)
        out = [ro("/usr"), ro("/etc")]
        resolv = os.path.realpath("/etc/resolv.conf")
        if resolv != "/etc/resolv.conf":
            out.append(ro(resolv, optional=True))
        out += [ro("/etc/passwd", f"{core.AGENT_BOX}/passwd", prepared=True),
                ro("/etc/group", f"{core.AGENT_BOX}/group", prepared=True),
                ro("/var/lib/ca-certificates", optional=True)]
        out += [ro(p, optional=True) for p in ("/bin", "/sbin", "/lib", "/lib64")]
        out += [Mount("/dev", "dev", None, SANDBOX, self.name),
                Mount("/proc", "proc", None, SANDBOX, self.name)]
        return out

    def fmt_mount(self, m):
        if m.kind == "dev":
            return ["--dev", m.dst]
        if m.kind == "proc":
            return ["--proc", m.dst]
        if m.kind == "rw":
            return ["--bind", m.src, m.dst]
        return ["--ro-bind-try" if m.optional else "--ro-bind", m.src, m.dst]

    def prepare(self, ctx):
        ensure_identity_files()

    def base_args(self, mounts):
        dirs = [a for d in parent_dirs(mounts) for a in ("--perms", "0500", "--dir", d)]
        bw = ["--clearenv", *dirs, *self.mount_args(mounts),
              "--die-with-parent", "--unshare-pid", "--unshare-ipc", "--unshare-uts"]
        return bw

    def build_run_argv(self, ctx, cmd=None, tty=None):  # bwrap never allocates a TTY
        devices = [a for d in ctx.devices for a in ("--dev-bind", d, d)]
        bw = self.base_args(ctx.mounts) + devices + ["--chdir", ctx.project_dir]
        return ["bwrap", *bw, "--", *(cmd or self.command(ctx))]

    def install_machine(self):
        return os.uname().machine

    def install(self, ctx, script, pairs):
        ensure_identity_files()
        bw = self.base_args(ctx.install_mounts)
        argv = ["bwrap", *bw, "--", "/usr/bin/bash", "-c", script]
        with self.with_env(argv, pairs) as (argv, fd):
            subprocess.run(argv, pass_fds=(fd,), check=True)
