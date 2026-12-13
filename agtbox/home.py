"""The Agent Box home: one persistent dir mounted as the sandbox's $HOME."""
import os
import pwd
import stat
import sys
from dataclasses import dataclass

from agtbox import core

# -n: never overwrite, so a retry (marker lost or deleted) can't clobber edits.
SKEL_CMD = ["/bin/sh", "-c", 'if [ -d /etc/skel ]; then cp -an /etc/skel/. "$HOME"/; fi']
# Home-relative; written once the skeleton copy succeeded. A launch that dies
# before then (failed podman image build, Ctrl-C) leaves it absent, so the next
# launch copies again.
SKEL_MARKER = ".local/state/agent-box/skeleton-done"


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
            except FileExistsError:
                # A concurrent launch (e.g. a Slurm array) made it first:
                # validate theirs like any existing level.
                st = os.lstat(path)
            else:
                os.chmod(path, 0o700)  # defeat umask
                continue
        check_private_dir(path, st)
    return path


def ensure_home_dir(root, rel, mode=0o777):
    """Walk the home-relative `rel` from `root` one component at a time with lstat,
    creating missing ones (`mode` on creation, umask applies). The home is
    agent-writable, so refuse any component that is a symlink or not a directory:
    following one would mount, or create, host paths outside the home."""
    path = root
    for part in [p for p in rel.split("/") if p]:
        path = os.path.join(path, part)
        try:
            st = os.lstat(path)
        except FileNotFoundError:
            try:
                os.mkdir(path, mode)
            except FileExistsError:
                pass  # created concurrently: validated below like any other
            st = os.lstat(path)
        if stat.S_ISLNK(st.st_mode):
            raise SystemExit(f"Error: {path} is a symlink; refusing to use it.")
        if not stat.S_ISDIR(st.st_mode):
            raise SystemExit(f"Error: {path} is not a directory.")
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

    def needs_skeleton(self):
        # lexists: a planted symlink counts as done and is never followed.
        return not os.path.lexists(os.path.join(self.root, SKEL_MARKER))

    def mark_skeleton_done(self):
        parent = ensure_home_dir(self.root, os.path.dirname(SKEL_MARKER))
        path = os.path.join(parent, os.path.basename(SKEL_MARKER))
        try:
            os.close(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_NOFOLLOW, 0o644))
        except OSError as e:  # a symlink planted since needs_skeleton(): leave it
            print(f"Agent Box: warning: couldn't write {path}: {e}", file=sys.stderr)

    def prepare(self, paths, skills_dir=""):
        """Create the home layout; True iff the home root did not exist before."""
        new = not os.path.exists(self.root)
        os.makedirs(self.root, mode=0o700, exist_ok=True)
        if new:
            os.chmod(self.root, 0o700)
        # Others could plant symlinks in a root they can write; the inner dirs are
        # ours alone once the root is (their umask modes don't matter).
        check_private_dir(self.root, os.lstat(self.root))
        for p in paths:
            ensure_home_dir(self.root, f"{p}_{self.arch}")
            ensure_home_dir(self.root, p)
        ensure_home_dir(self.root, ".ssh", mode=0o700)
        if skills_dir:
            ensure_home_dir(self.root, f"{skills_dir}/{core.SKILL_NAME}")
        ensure_private_tree(*self._tmp_split())
        return new
