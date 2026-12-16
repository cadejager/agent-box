"""The Agent Box home: one persistent dir mounted as the sandbox's $HOME."""
import os
import pwd
import stat
import sys
from dataclasses import dataclass

from agtbox import core
from agtbox.mounts import BUILTIN, Mount

# Fills in what /etc/skel has and the home lacks; -n never overwrites.
SKEL_CMD = ["/bin/sh", "-c", 'if [ -d /etc/skel ]; then cp -an /etc/skel/. "$HOME"/; fi']


def username():
    try:
        return pwd.getpwuid(os.getuid()).pw_name
    except KeyError:  # no passwd entry (e.g. an unmapped container uid)
        return str(os.getuid())


def check_private_dir(path, st):
    """Refuse `path` (already lstat'ed as `st`) unless it is a real dir (not a
    symlink) owned by us and not group/world-writable."""
    if stat.S_ISLNK(st.st_mode):
        raise SystemExit(f"Error: {path} is a symlink; refusing to use it.")
    if not stat.S_ISDIR(st.st_mode):
        raise SystemExit(f"Error: {path} is not a directory.")
    if st.st_uid != os.getuid():
        raise SystemExit(f"Error: {path} is owned by another user.")
    if st.st_mode & 0o022:
        raise SystemExit(f"Error: {path} is group- or world-writable; refusing to use it.")


def ensure_private_tree(base, levels):
    """Create/validate each level under `base` (not `base` itself): a real dir
    (not a symlink) owned by us, not group/world-writable. Returns the full path."""
    path = base
    for level in levels:
        path = os.path.join(path, level)
        try:
            st = os.lstat(path)
        except FileNotFoundError:
            try:
                os.mkdir(path, 0o700)
            except FileExistsError:  # a concurrent launch made it first
                st = os.lstat(path)
            else:
                os.chmod(path, 0o700)  # defeat umask
                continue
        check_private_dir(path, st)
    return path


def ensure_home_dir(root, rel, mode=0o777, replace_links=False):
    """Walk the home-relative `rel` from `root` one component at a time through
    no-follow dir fds, creating missing ones (`mode` on creation, umask applies).
    A component that is a symlink is refused, or deleted with `replace_links`;
    one that is not a directory is refused."""
    flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
    fd = os.open(root, flags)
    path = root
    try:
        for part in [p for p in rel.split("/") if p]:
            path = os.path.join(path, part)
            try:
                st = os.stat(part, dir_fd=fd, follow_symlinks=False)
            except FileNotFoundError:
                st = None
            if st is not None and replace_links and stat.S_ISLNK(st.st_mode):
                try:
                    os.unlink(part, dir_fd=fd)
                except FileNotFoundError:
                    pass  # removed concurrently
                st = None
            if st is None:
                try:
                    os.mkdir(part, mode, dir_fd=fd)
                except FileExistsError:
                    pass  # created concurrently: validated below like any other
                st = os.stat(part, dir_fd=fd, follow_symlinks=False)
            if stat.S_ISLNK(st.st_mode):
                raise SystemExit(f"Error: {path} is a symlink; refusing to use it.")
            if not stat.S_ISDIR(st.st_mode):
                raise SystemExit(f"Error: {path} is not a directory.")
            try:
                child = os.open(part, flags, dir_fd=fd)
            except OSError as e:
                raise SystemExit(f"Error: {path} changed while being checked ({e.strerror}); "
                                 f"refusing to use it.") from None
            os.close(fd)
            fd = child
    finally:
        os.close(fd)
    return path


@dataclass
class Home:
    """`base` is the configured home; the real home (mounted at $HOME) is its
    `<arch>` subdirectory, so each CPU arch gets a complete home of its own."""
    base: str
    arch: str = core.ARCH
    sandbox_home: str = core.HOME

    @property
    def root(self):
        return f"{self.base}/{self.arch}"

    @property
    def id(self):
        """Keyed on the base, so all of its arches share one /tmp dir."""
        return core.path_id(self.base, "_")

    @property
    def tmp_base(self):
        """The shared system temp dir; not ours, so never validated or created."""
        if sys.platform == "darwin":
            return os.environ.get("TMPDIR", "").rstrip("/") or "/tmp"
        return "/tmp"

    @property
    def tmp_levels(self):
        """The dirs under tmp_base that make up the sandbox's /tmp dir."""
        if sys.platform == "darwin":
            return ["agent-box", self.id]
        return [username(), "agent-box", self.id]

    @property
    def tmp_dir(self):
        return "/".join([self.tmp_base, *self.tmp_levels])

    def mount_entries(self):
        """The built-in layer: the home's /tmp dir and the home at $HOME."""
        return [Mount("/tmp", "rw", self.tmp_dir, BUILTIN, "built-in"),
                Mount(self.sandbox_home, "rw", self.root, BUILTIN, "built-in")]

    def host_path(self, sandbox_path):
        prefix = self.sandbox_home.rstrip("/") + "/"
        if not sandbox_path.startswith(prefix):
            return sandbox_path
        return f"{self.root}/{sandbox_path[len(prefix):]}"

    def prepare(self, skills_dir=""):
        """Create the home layout: the base and arch dirs private, then the
        mountpoints inside the home and the /tmp dir."""
        parent, name = os.path.split(self.base)
        os.makedirs(parent, exist_ok=True)
        ensure_private_tree(parent, [name, self.arch])
        ensure_home_dir(self.root, ".ssh", mode=0o700, replace_links=True)
        if skills_dir:
            ensure_home_dir(self.root, f"{skills_dir}/{core.SKILL_NAME}", replace_links=True)
        ensure_private_tree(self.tmp_base, self.tmp_levels)
