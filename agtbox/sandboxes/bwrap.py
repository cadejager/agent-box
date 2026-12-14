import grp
import os
import subprocess
import tempfile

from agtbox import core
from agtbox.mounts import SANDBOX, Mount
from agtbox.sandboxes.base import Sandbox


def ensure_identity_files():
    """Generate synthetic passwd/group files in the host-only AGENT_BOX dir for LDAP-backed users,
    which bwrap binds over /etc/passwd and /etc/group so the sandbox can resolve the
    invoking user/groups. Only appends the current user/groups when missing from the
    host files. bwrap-only -- podman resolves identity from the image/host mapping."""
    core.ensure_agent_box()

    def sync_file(filename, host_path, current_lines):
        dst = f"{core.AGENT_BOX}/{filename}"
        try:
            with open(host_path, "r") as f:
                content = f.read().splitlines()
        except OSError:
            content = []

        for line, marker in current_lines:
            if not any(existing.startswith(f"{marker}:") for existing in content):
                content.append(line)

        # Temp file + rename: a concurrent launch's bind keeps the old, complete
        # file instead of seeing it truncated mid-rewrite.
        fd, tmp = tempfile.mkstemp(dir=core.AGENT_BOX, prefix=f".{filename}-")
        try:
            os.close(fd)
            os.chmod(tmp, 0o644)  # mkstemp makes it 0600; bwrap binds it as /etc/{passwd,group}
            with open(tmp, "w") as f:
                f.write("\n".join(content) + "\n")
            os.replace(tmp, dst)
        except BaseException:
            try:
                os.unlink(tmp)
            except FileNotFoundError:
                pass
            raise

    username = os.environ.get("USER") or str(os.getuid())
    shell = os.environ.get("SHELL") or "/bin/bash"

    passwd_lines = [
        # core.HOME is the module constant (os.environ["HOME"], validated at import).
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


class Bwrap(Sandbox):
    name = "bwrap"
    priority = 20            # preferred over podman when available

    def fmt_env(self, pairs):
        out = []
        for k, v in pairs:
            out += ["--setenv", k, v]
        return out

    def mount_entries(self):
        """System mounts every Linux needs; machine-specific ones (/opt, /uenv,
        ...) go in the host config. The resolv.conf and CA-store entries fix
        symlinks into /run and /var (see CLAUDE.md)."""
        def ro(path, src=None, optional=False):
            return Mount(path, "ro", src or path, SANDBOX, self.name, optional)
        out = [ro("/usr"), ro("/etc")]
        resolv = os.path.realpath("/etc/resolv.conf")
        if resolv != "/etc/resolv.conf":
            out.append(ro(resolv, optional=True))
        out += [ro("/etc/passwd", f"{core.AGENT_BOX}/passwd"),
                ro("/etc/group", f"{core.AGENT_BOX}/group"),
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

    def base_args(self, env_pairs, mounts):
        bw = ["--clearenv", *self.mount_args(mounts),
              "--die-with-parent", "--unshare-pid", "--unshare-ipc", "--unshare-uts"]
        bw += self.fmt_env(env_pairs)
        return bw

    def build_run_argv(self, ctx, cmd=None, tty=None):
        # tty is accepted for interface parity: bwrap never allocates a terminal.
        # ctx.mounts is planned parent-before-child (bwrap mounts in argv order).
        bw = self.base_args(ctx.env, ctx.mounts) + ["--chdir", ctx.app_dir]
        return ["bwrap", *bw, "--", *(cmd or self.command(ctx))]

    def install_machine(self):
        return os.uname().machine        # bwrap is Linux-only: host arch == run arch

    def install(self, ctx, script, pairs):
        # Run the install in a nested bwrap with the SAME locked-down base as a real
        # run, over a minimal env, with only the built-in and sandbox mounts
        # (node is staged in /tmp, so /tmp must be the host dir). `pairs` is
        # the fully resolved install env from ensure_tools, so no env assembly here.
        # Generate the identity files ourselves so install never depends on
        # prepare() first -- base_args binds AGENT_BOX/passwd, which must exist.
        ensure_identity_files()
        bw = self.base_args(list(pairs), ctx.install_mounts)
        subprocess.run(["bwrap", *bw, "--", "/usr/bin/bash", "-c", script], check=True)
