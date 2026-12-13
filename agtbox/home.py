"""The Agent Box home: one persistent dir mounted as the sandbox's $HOME."""
import os
import pwd
import stat
import sys
from dataclasses import dataclass

from agtbox import core

SKEL_CMD = ["/bin/sh", "-c", 'if [ -d /etc/skel ]; then cp -a /etc/skel/. "$HOME"/; fi']


def username():
    return pwd.getpwuid(os.getuid()).pw_name


def ensure_private_tree(base, levels):
    """Create/validate each level under `base` (not `base` itself): a real dir
    (not a symlink) owned by us, not group/world-writable. Returns the full path."""
    path = base
    for level in levels:
        path = os.path.join(path, level)
        try:
            st = os.lstat(path)
        except FileNotFoundError:
            os.mkdir(path, 0o700)
            os.chmod(path, 0o700)  # defeat umask
            continue
        if stat.S_ISLNK(st.st_mode):
            raise SystemExit(f"Error: {path} is a symlink; refusing to use it.")
        if not stat.S_ISDIR(st.st_mode):
            raise SystemExit(f"Error: {path} is not a directory.")
        if st.st_uid != os.getuid():
            raise SystemExit(f"Error: {path} is owned by another user.")
        if st.st_mode & 0o022:
            raise SystemExit(f"Error: {path} is group- or world-writable; refusing to use it.")
    return path


@dataclass
class Home:
    root: str
    arch: str = core.ARCH
    sandbox_home: str = core.HOME

    @property
    def id(self):
        return core.path_id(self.root, "_")

    @property
    def tmp_base(self):
        """The shared system temp dir; not ours, so never validated or created."""
        if sys.platform == "darwin":
            return os.environ.get("TMPDIR", "").rstrip("/") or "/tmp"
        return "/tmp"

    @property
    def tmp_dir(self):
        if sys.platform == "darwin":
            return f"{self.tmp_base}/agent-box/{self.id}"
        return f"{self.tmp_base}/{username()}/agent-box/{self.id}"

    def _tmp_split(self):
        """(base, levels) of tmp_dir. A tmp_dir outside tmp_base (tests) is
        validated from its last two levels down."""
        rel = os.path.relpath(self.tmp_dir, self.tmp_base)
        if rel.startswith(".."):
            base = os.path.dirname(os.path.dirname(self.tmp_dir))
            return base, [os.path.basename(os.path.dirname(self.tmp_dir)), self.id]
        return self.tmp_base, rel.split("/")

    def arch_binds(self, paths):
        return [core.Bind(f"{self.root}/{p}_{self.arch}", f"{self.sandbox_home}/{p}")
                for p in paths]

    def host_path(self, sandbox_path, paths):
        prefix = self.sandbox_home.rstrip("/") + "/"
        if not sandbox_path.startswith(prefix):
            return sandbox_path
        rel = sandbox_path[len(prefix):]
        for p in sorted(paths, key=len, reverse=True):
            if rel == p or rel.startswith(p + "/"):
                return f"{self.root}/{p}_{self.arch}{rel[len(p):]}"
        return f"{self.root}/{rel}"

    def prepare(self, paths, skills_dir=""):
        """Create the home layout; True iff the home root did not exist before."""
        new = not os.path.exists(self.root)
        os.makedirs(self.root, mode=0o700, exist_ok=True)
        if new:
            os.chmod(self.root, 0o700)
        for p in paths:
            os.makedirs(f"{self.root}/{p}_{self.arch}", exist_ok=True)
            os.makedirs(f"{self.root}/{p}", exist_ok=True)
        os.makedirs(f"{self.root}/.ssh", mode=0o700, exist_ok=True)
        if skills_dir:
            os.makedirs(f"{self.root}/{skills_dir}/{core.SKILL_NAME}", exist_ok=True)
        ensure_private_tree(*self._tmp_split())
        return new
