"""Integration test suite for the agtbox package (Agent Box launcher).

Integration tests run the launcher as a subprocess with `bwrap` and `podman`
STUBBED on PATH (each echoes the argv it WOULD exec as `ARG:<word>` lines) and a
throwaway HOME whose toolchain is pre-seeded so the one-time install is skipped.
This exercises real flag parsing, engine selection, argv construction, and exit
codes -- hermetic and offline, no real sandbox/build/network.

Run: python3 -m unittest discover -s test   (or: python3 test/test_agtbox.py)
"""
import json
import os
import shutil
import socket
import stat
import subprocess
import sys
import tempfile
import types
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO))

from agtbox import core
from agtbox.home import Home

ARCH = core.ARCH
AGTBOX = REPO / "bin" / "agtbox.py"  # the shim entry point (see ShimEntryPoint)

# A stub for both engines that tags what it was invoked for so a test can tell the
# phases apart: an install (carries AGT_NPM_PKGS) -> INST:, an image build ->
# BUILD:, anything else (the real bwrap or `podman run`) -> ARG:. `podman image
# exists` reports present (skip build); `run ... uname -m` answers the arch probe.
STUB = "#!" + sys.executable + r"""
import json, os, sys
from pathlib import Path
args = sys.argv[1:]
if os.environ.get("RAW_LOG"):
    with open(os.environ["RAW_LOG"], "a") as out:
        print(json.dumps(args), file=out)
if args[0] == "image":
    sys.exit(0)
if args[-2:] == ["uname", "-m"]:
    print("aarch64")
    sys.exit(0)
if "/etc/skel" in " ".join(args):
    print("SKEL", file=sys.stderr)
    if os.environ.get("SKEL_CHMOD"):
        os.chmod(os.environ["SKEL_CHMOD"], 0o755)
    sys.exit(3 if os.environ.get("SKEL_FAIL") else 0)
# Show the effective settings in the old logical form for the CLI assertions.
if "--args" in args:
    i = args.index("--args")
    with os.fdopen(int(args[i+1]), "rb") as f:
        args[i:i+2] = f.read().decode().split("\0")[:-1]
elif "--env-file" in args:
    i = args.index("--env-file")
    args[i:i+2] = [word for line in Path(args[i+1]).read_text().splitlines() for word in ("-e", line)]
prefix = "BUILD" if args[0] == "build" else "INST" if "AGT_NPM_PKGS" in " ".join(args) else "ARG"
for word in args:
    print(prefix + ":" + word)
sys.exit(int(os.environ.get("RUN_STATUS", 0)))
"""


class LauncherTest(unittest.TestCase):
    """Base: a throwaway HOME with stubbed engines and a pre-seeded toolchain in
    the default Agent Box home."""

    def setUp(self):
        self.tmp = Path(os.path.realpath(tempfile.mkdtemp()))
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self.home = self.tmp / "home"
        self.stub = self.tmp / "stub"
        self.app = self.tmp / "app"
        self.ro = self.tmp / "ro"
        self.rw = self.tmp / "rw"
        for d in (self.home, self.stub, self.app, self.ro, self.rw):
            d.mkdir(parents=True)
        for engine in ("bwrap", "podman"):
            p = self.stub / engine
            p.write_text(STUB)
            p.chmod(0o755)
        # Keep filesystem detection deterministic even if CI's tempdir is on NFS.
        stat_stub = self.stub / "stat"
        stat_stub.write_text("#!/bin/sh\nprintf 'ext2/ext3\\n'\n")
        stat_stub.chmod(0o755)
        # Pre-seed the toolchain so ensure_tools() skips the networked install. It
        # lives in the default home's arch subdir (<base>/<arch>).
        self.base = self.home / ".agent-box/home"
        self.root = self.base / ARCH
        self.bindir = self.root / ".local/bin"
        self.bindir.mkdir(parents=True)
        for b in ("claude", "opencode", "codex", "pi", "uv", "node"):
            self._exe(self.bindir / b)
        self.stamp = self.root / ".local/lib/agent-box.stamp"
        self.stamp.parent.mkdir(parents=True)
        self.stamp.write_text("seeded\n")
        # As Home.prepare creates them: a group/world-writable base or root is refused.
        self.base.chmod(0o700)
        self.root.chmod(0o700)
        self.tmpdir = self.home_tmp(self.base)
        self.configure()

    def configure(self, rw=(), ro=(), home=None, project=None, host=None):
        """Write the project config for `project` (default self.app) directly, as
        `create` would: same-path entries, the home resolved. `host`: the host
        config's data, written when given."""
        from agtbox.config import SKELETON, project_path
        ab = self.home / ".agent-box"
        (ab / "config").mkdir(parents=True, exist_ok=True)
        for d in (ab, ab / "config"):
            d.chmod(0o700)
        data = json.loads(json.dumps(SKELETON))
        data["home"] = os.path.realpath(home or self.base)
        for key, items in (("rw", rw), ("ro", ro)):
            data["mounts"][key] = [{"dst": str(p), "src": str(p)} for p in items]
        path = Path(project_path(os.path.realpath(project or self.app), str(ab)))
        path.write_text(json.dumps(data))
        if host is not None:
            (ab / "config.json").write_text(json.dumps(host))
        return path

    def home_tmp(self, base):
        """The real /tmp/<user>/agent-box/<home-id> for the configured home `base`;
        unique per test home, so remove just that dir afterwards."""
        tmpdir = Home(str(base)).tmp_dir
        self.addCleanup(shutil.rmtree, tmpdir, ignore_errors=True)
        return tmpdir

    def sbin(self, name):
        """A harness binary's path inside the sandbox."""
        return f"{self.home}/.local/bin/{name}"

    @staticmethod
    def _exe(path):
        path.write_text("#!/bin/sh\n")
        path.chmod(0o755)

    def _run(self, args, set_home=True, drop_home=False, path=None, env_add=None, cwd=None,
             stdin=subprocess.DEVNULL):
        env = dict(os.environ)
        env["PATH"] = path if path is not None else f"{self.stub}:{env['PATH']}"
        env["PYTHONPATH"] = str(REPO)          # make `-m agtbox` importable
        env.pop("SKEL_FAIL", None)
        if drop_home:
            env.pop("HOME", None)
        elif set_home:
            env["HOME"] = str(self.home)
        for k, v in (env_add or {}).items():
            if v is None:
                env.pop(k, None)
            else:
                env[k] = v
        if isinstance(stdin, str):
            return subprocess.run([sys.executable, "-m", "agtbox", *args], input=stdin,
                                  capture_output=True, text=True, env=env, check=False,
                                  cwd=cwd or str(self.app))
        return subprocess.run([sys.executable, "-m", "agtbox", *args], stdin=stdin,
                              capture_output=True, text=True, env=env, check=False,
                              cwd=cwd or str(self.app))

    def launch(self, *args, **kw):
        """Run agtbox; return (returncode, argv_list, stderr). argv_list is the
        ARG: words the stubbed engine was exec'd with for the harness run."""
        p = self._run(list(args), **kw)
        argv = [ln[4:] for ln in p.stdout.splitlines() if ln.startswith("ARG:")]
        return p.returncode, argv, p.stderr

    def launch_capture(self, *args, **kw):
        """Like launch() but split the stub output by phase: .argv (harness run),
        .inst (toolchain install), .build (image build)."""
        p = self._run(list(args), **kw)

        def pick(pfx):
            return [ln[len(pfx):] for ln in p.stdout.splitlines() if ln.startswith(pfx)]

        return types.SimpleNamespace(rc=p.returncode, argv=pick("ARG:"),
                                     inst=pick("INST:"), build=pick("BUILD:"), err=p.stderr)

    # convenience assertions
    def assertArg(self, argv, word):
        self.assertIn(word, argv, f"expected arg {word!r} in {argv}")

    def assertNoArg(self, argv, word):
        self.assertNotIn(word, argv, f"unexpected arg {word!r} in {argv}")

    def assertBind(self, argv, flag, src, dst):
        """bwrap: `flag src dst` appear consecutively; returns the index of dst."""
        for i in range(len(argv) - 2):
            if argv[i:i + 3] == [flag, str(src), str(dst)]:
                return i + 2
        self.fail(f"expected {flag} {src} {dst} in {argv}")


class BwrapArgv(LauncherTest):
    def test_locked_down_sandbox(self):
        self.configure(ro=[str(self.ro)])
        rc, argv, err = self.launch("claude", "-s", "bwrap", "--", "--resume", "X")
        self.assertEqual(rc, 0, err)
        # wiped env + read-only system binds
        self.assertArg(argv, "--clearenv")
        for d in ("/usr", "/etc"):
            self.assertArg(argv, d)
        self.assertArg(argv, "--ro-bind")
        self.assertArg(argv, "--ro-bind-try")
        self.assertArg(argv, "/sbin")
        for gone in ("/opt", "/cpe", "/uenv", "/udsl"):   # machine-specific: host config now
            self.assertNoArg(argv, gone)
        # the Agent Box home at $HOME and its own /tmp dir: no tmpfs anywhere
        self.assertBind(argv, "--bind", self.root, self.home)
        self.assertNoArg(argv, "--tmpfs")
        i = argv.index(self.tmpdir)
        self.assertEqual(argv[i + 1], "/tmp")
        self.assertEqual(argv[i - 1], "--bind")
        for flag in ("--dev", "--proc", "--die-with-parent",
                     "--unshare-pid", "--unshare-ipc", "--unshare-uts"):
            self.assertArg(argv, flag)
        # only the arch home itself: no per-arch sibling binds
        self.assertFalse([a for a in argv if f"_{ARCH}" in a])
        # env allowlist via --setenv: the short base, no routing vars
        self.assertArg(argv, "--setenv")
        self.assertNoArg(argv, "CLAUDE_CODE_DISABLE_EXPERIMENTAL_BETAS")  # none built in
        self.assertArg(argv, f"{self.home}/.local/bin:/usr/bin:/bin")
        for gone in ("npm_config_prefix", "PYTHONUSERBASE", "UV_TOOL_DIR", "npm_config_cache"):
            self.assertNoArg(argv, gone)
        # no per-harness config binds and no file binds
        for gone in (".config/agent-box", ".claude.json", ".local/share/agent-box",
                     ".cache/agent-box"):
            self.assertFalse([a for a in argv if gone in a], f"{gone} in {argv}")
        # the skill for the launched harness only, read-only
        self.assertBind(argv, "--ro-bind", core.SKILL_SRC,
                        f"{self.home}/.claude/skills/agent-box")
        self.assertNoArg(argv, f"{self.home}/.agents/skills/agent-box")
        # project + harness bin + verbatim tool args + terminator
        self.assertArg(argv, str(self.app))
        self.assertArg(argv, self.sbin("claude"))
        self.assertArg(argv, "--resume")
        self.assertArg(argv, "X")
        self.assertArg(argv, "--")
        # -r mounted read-only
        self.assertBind(argv, "--ro-bind", self.ro, self.ro)
        # things that must NOT be there
        self.assertNoArg(argv, "--unshare-net")   # network is shared
        self.assertNoArg(argv, "--symlink")        # direct binds only
        self.assertNoArg(argv, "GIT_CONFIG_GLOBAL")

    def test_mount_order(self):
        # Mounts are sorted by path: a parent always before anything inside it.
        self.configure(rw=[str(self.rw)], ro=[str(self.ro)])
        rc, argv, err = self.launch("claude", "-s", "bwrap")
        self.assertEqual(rc, 0, err)
        home = self.assertBind(argv, "--bind", self.root, self.home)
        skill = self.assertBind(argv, "--ro-bind", core.SKILL_SRC,
                                f"{self.home}/.claude/skills/agent-box")
        tmp = self.assertBind(argv, "--bind", self.tmpdir, "/tmp")
        for p in (self.app, self.rw):
            self.assertBind(argv, "--bind", p, p)
        self.assertBind(argv, "--ro-bind", self.ro, self.ro)
        self.assertLess(home, skill)
        # the project, -w and -r live under /tmp here: /tmp first
        self.assertLess(tmp, argv.index(str(self.app)))

    def test_resolv_conf_bound_for_dns(self):
        # /etc/resolv.conf is often a symlink into /run (systemd-resolved, SLES
        # netconfig), which dangles in the sandbox and breaks DNS. The launcher binds
        # the RESOLVED file at its own real path so the symlink in /etc resolves --
        # realpath(/etc/resolv.conf) is the literal file where it's a plain file, or
        # the /run target where it's a symlink.
        rc, argv, err = self.launch("claude", "-s", "bwrap")
        self.assertEqual(rc, 0, err)
        resolv = os.path.realpath("/etc/resolv.conf")
        if resolv != "/etc/resolv.conf" and os.path.exists(resolv):
            self.assertBind(argv, "--ro-bind-try", resolv, resolv)
        else:  # a plain file: already inside the /etc bind
            self.assertNoArg(argv, "/etc/resolv.conf")

    def test_ca_store_bound_for_tls(self):
        # On SLES/openSUSE the CA bundle lives in /var/lib/ca-certificates and the
        # /etc/ssl symlinks point into it; /var isn't otherwise in the sandbox, so
        # without this bind HTTPS fails "unable to get local issuer certificate".
        rc, argv, err = self.launch("claude", "-s", "bwrap")
        self.assertEqual(rc, 0, err)
        if os.path.exists("/var/lib/ca-certificates"):
            self.assertArg(argv, "/var/lib/ca-certificates")
        else:  # optional: absent on this host, so planned out (bwrap's -try would skip it)
            self.assertNoArg(argv, "/var/lib/ca-certificates")

    def test_synthetic_identity_bound(self):
        # To support LDAP-backed users, we generate synthetic passwd/group files
        # in the host-only ~/.agent-box and bind them over /etc/passwd and /etc/group.
        rc, argv, err = self.launch("claude", "-s", "bwrap")
        self.assertEqual(rc, 0, err)
        # must be bound AFTER the general /etc bind to overlay
        passwd = self.assertBind(argv, "--ro-bind", f"{self.home}/.agent-box/passwd", "/etc/passwd")
        self.assertBind(argv, "--ro-bind", f"{self.home}/.agent-box/group", "/etc/group")
        self.assertLess(argv.index("/etc"), passwd)
        self.assertEqual(stat.S_IMODE((self.home / ".agent-box").stat().st_mode), 0o700)


class PodmanArgv(LauncherTest):
    def test_run_argv(self):
        self.configure(ro=[str(self.ro)])
        rc, argv, err = self.launch("opencode", "-s", "podman", "--", "--session", "Y")
        self.assertEqual(rc, 0, err)
        # -i always; -t only when attached to a terminal. The harness captures stdout
        # (not a TTY), so this run has -i but no -t (which is what lets `bash -- -c ...`
        # work in a pipe/CI). TTY allocation is unit-tested in test_sandboxes.
        for word in ("run", "-i", "--rm", "--security-opt", "label=disable"):
            self.assertArg(argv, word)
        self.assertNoArg(argv, "-t")                 # non-TTY subprocess -> no pseudo-TTY
        self.assertNoArg(argv, "--userns=keep-id")   # run as container-root -> host user
        # env as -e K=V
        self.assertArg(argv, f"HOME={self.home}")
        self.assertArg(argv, f"PATH={self.home}/.local/bin:/usr/bin:/bin")
        # the arch home at $HOME and its /tmp dir, no per-arch siblings
        self.assertArg(argv, f"{self.root}:{self.home}")
        self.assertArg(argv, f"{self.tmpdir}:/tmp")
        self.assertFalse([a for a in argv if f"_{ARCH}" in a])
        self.assertArg(argv, f"{core.SKILL_SRC}:{self.home}/.agents/skills/agent-box:ro")
        self.assertFalse([a for a in argv if ".config/agent-box" in a])
        # same-path binds (-v src:dst), :ro for -r
        self.assertArg(argv, f"{self.app}:{self.app}")
        self.assertArg(argv, f"{self.ro}:{self.ro}:ro")
        # image, harness bin, verbatim args, terminator
        self.assertArg(argv, "agent-box")
        self.assertArg(argv, self.sbin("opencode"))
        self.assertArg(argv, "--session")
        self.assertArg(argv, "Y")
        self.assertArg(argv, "--")
        self.assertNoArg(argv, "--network")     # network shared
        self.assertNoArg(argv, "--clearenv")    # bwrap-only flag

    def test_mount_order(self):
        self.configure(rw=[str(self.rw)], ro=[str(self.ro)])
        rc, argv, err = self.launch("claude", "-s", "podman")
        self.assertEqual(rc, 0, err)
        home = argv.index(f"{self.root}:{self.home}")
        for m in [f"{core.SKILL_SRC}:{self.home}/.claude/skills/agent-box:ro"]:
            self.assertLess(home, argv.index(m))
        for m in (f"{self.app}:{self.app}", f"{self.rw}:{self.rw}", f"{self.ro}:{self.ro}:ro"):
            self.assertIn(m, argv)


class Tools(LauncherTest):
    def set_fstype(self, fstype):
        """A `stat` stub reporting `fstype` for every filesystem (GNU `stat -f`)."""
        (self.stub / "stat").write_text(f"#!/bin/sh\nprintf '{fstype}\\n'\n")

    @unittest.skipUnless(sys.platform.startswith("linux"), "uses GNU stat stub")
    def test_opencode_storage_in_both_sandboxes(self):
        data = self.root / ".local/share/opencode"
        projects = data / "projects"
        pid = core.path_id(str(self.app), "-")
        for fstype in ("ext2/ext3", "nfs"):
            self.set_fstype(fstype)
            for engine in ("bwrap", "podman"):
                with self.subTest(engine=engine, fstype=fstype):
                    rc, argv, err = self.launch("opencode", "-s", engine)
                    self.assertEqual(rc, 0, err)
                    self.assertTrue(data.is_dir())
                    # OpenCode's data is plain files in the home: no bind of its own
                    self.assertFalse([a for a in argv if ".local/share/opencode" in a])
                    self.assertArg(argv, "--chdir" if engine == "bwrap" else "-w")
                    self.assertArg(argv, "--standalone")
                    per_project = fstype == "nfs"
                    self.assertEqual(any(f"projects/{pid}.db" in arg for arg in argv), per_project)
                    self.assertEqual(any("OPENCODE_DB" in arg for arg in argv), per_project)
                    self.assertEqual("OpenCode launch lock:" in err, per_project)
                    if per_project:
                        self.assertEqual((projects / f"{pid}.path").read_text(),
                                         f"{os.path.realpath(self.app)}\n")
                        self.assertEqual(list(projects.glob("*.lock")), [])
                    else:
                        self.assertFalse(projects.exists())

    @unittest.skipUnless(sys.platform.startswith("linux"), "uses GNU stat stub")
    def test_opencode_lock_blocks_the_same_project_before_setup(self):
        self.set_fstype("nfs")
        lock = (self.root / ".local/share/opencode/projects"
                / f"{core.path_id(str(self.app), '-')}.lock")
        lock.parent.mkdir(parents=True, exist_ok=True)
        lock.write_text('{"host":"frontend-1","pid":123,"started":"earlier","project":"/other"}')
        for engine in ("bwrap", "podman"):
            with self.subTest(engine=engine):
                rc, argv, err = self.launch("opencode", "-s", engine)
                self.assertEqual(rc, 1, err)
                self.assertNoArg(argv, self.sbin("opencode"))
                self.assertIn("frontend-1", err)
                self.assertIn("project /other", err)
                self.assertIn(str(lock), err)
                self.assertIn("rm --", err)
                self.assertTrue(lock.exists())

    def test_codex_resume_subcommand(self):
        rc, argv, err = self.launch("codex", "-s", "bwrap", "--", "resume", "Z")
        self.assertEqual(rc, 0, err)
        self.assertArg(argv, self.sbin("codex"))
        self.assertArg(argv, "resume")
        self.assertArg(argv, "Z")
        self.assertBind(argv, "--ro-bind", core.SKILL_SRC,
                        f"{self.home}/.agents/skills/agent-box")

    def test_bare_tool_injects_nothing(self):
        rc, argv, err = self.launch("claude", "-s", "bwrap")
        self.assertEqual(rc, 0, err)
        for word in ("--continue", "--resume", "--fork-session"):
            self.assertNoArg(argv, word)

    def test_opencode_setup_runs_before_launch(self):
        rc, argv, err = self.launch("opencode", "-s", "bwrap")
        self.assertEqual(rc, 0, err)
        oc = self.sbin("opencode")
        first = argv.index(oc)
        self.assertEqual(argv[first:first + 5], [oc, "service", "set", "disabled", "true"])
        self.assertEqual(argv.count(oc), 2)          # setup run, then the harness run
        self.assertEqual(argv[-2:], [oc, "--standalone"])

    def test_claude_has_no_setup_run(self):
        rc, argv, err = self.launch("claude", "-s", "bwrap")
        self.assertEqual(rc, 0, err)
        self.assertEqual(argv.count(self.sbin("claude")), 1)

    def test_opencode_launched_standalone(self):
        rc, argv, err = self.launch("opencode", "-s", "bwrap", "--", "--continue")
        self.assertEqual(rc, 0, err)
        oc = self.sbin("opencode")
        i = len(argv) - 1 - argv[::-1].index(oc)
        self.assertEqual(argv[i:], [oc, "--standalone", "--continue"])


class Pi(LauncherTest):
    """pi's native-code dirs need no binds of their own: the whole home is per arch."""

    def test_no_per_arch_binds(self):
        for engine in ("bwrap", "podman"):
            with self.subTest(engine=engine):
                rc, argv, err = self.launch("pi", "-s", engine)
                self.assertEqual(rc, 0, err)
                self.assertFalse([a for a in argv if ".pi/agent" in a])
                self.assertArg(argv, self.sbin("pi"))

    def test_other_harnesses_do_not_get_pi_paths(self):
        rc, argv, err = self.launch("claude", "-s", "bwrap")
        self.assertEqual(rc, 0, err)
        self.assertFalse([a for a in argv if ".pi/" in a])

    def test_args_pass_through_without_setup_run(self):
        rc, argv, err = self.launch("pi", "-s", "bwrap", "--", "--session", "S1")
        self.assertEqual(rc, 0, err)
        pi = self.sbin("pi")
        self.assertEqual(argv.count(pi), 1)           # no setup run
        self.assertEqual(argv[argv.index(pi):], [pi, "--session", "S1"])

    def test_no_api_keys_forwarded(self):
        # pi relies on /login (auth.json); exported keys must not reach it.
        keys = {"ANTHROPIC_API_KEY": "sek-a", "OPENAI_API_KEY": "sek-o",
                "GEMINI_API_KEY": "sek-g", "ANTHROPIC_OAUTH_TOKEN": "sek-t"}
        for engine in ("bwrap", "podman"):
            with self.subTest(engine=engine):
                rc, argv, err = self.launch("pi", "-s", engine, env_add=keys)
                self.assertEqual(rc, 0, err)
                for k, v in keys.items():
                    self.assertFalse([a for a in argv if k in a or v in a],
                                     f"{k} leaked into {engine} argv")


class Bash(LauncherTest):
    """`bash` is a launchable "tool" that drops an audit shell INTO the sandbox: the
    system /usr/bin/bash, not a toolchain binary (so AGENT_BIN points at it directly)."""

    def test_bwrap_shell(self):
        self.configure(ro=[str(self.ro)])
        rc, argv, err = self.launch("bash", "-s", "bwrap", "--", "-c", "echo hi")
        self.assertEqual(rc, 0, err)
        # the locked-down sandbox is the same as for the harnesses
        self.assertArg(argv, "--clearenv")
        for d in ("/usr", "/etc"):
            self.assertArg(argv, d)
        self.assertBind(argv, "--bind", self.root, self.home)   # the same shared home
        self.assertArg(argv, str(self.ro))                    # -r still mounted
        self.assertFalse([a for a in argv if a.endswith("/skills/agent-box")])  # no skill
        # the program is the system shell, NOT ~/.local/bin/bash
        self.assertArg(argv, "/usr/bin/bash")
        self.assertNoArg(argv, self.sbin("bash"))
        # and -- -c "echo hi" passes through verbatim after the bin
        bin_i = argv.index("/usr/bin/bash")
        self.assertEqual(argv[bin_i + 1:], ["-c", "echo hi"])

    def test_podman_shell(self):
        rc, argv, err = self.launch("bash", "-s", "podman")
        self.assertEqual(rc, 0, err)
        self.assertArg(argv, "agent-box")        # the image
        self.assertArg(argv, "/usr/bin/bash")


class HomeFlag(LauncherTest):
    """The project config's home: any home dir; a fresh one is created private. The skeleton copy
    (never overwriting) runs on every launch."""

    def test_fresh_home_is_created_private_with_skeleton(self):
        for engine in ("bwrap", "podman"):
            with self.subTest(engine=engine):
                box = self.tmp / f"homes-{engine}/box"
                tmpdir = self.home_tmp(box)
                self.configure(home=box)
                r = self.launch_capture("claude", "-s", engine)
                self.assertEqual(r.rc, 0, r.err)
                for d in (box, box / ARCH, box / ARCH / ".ssh"):
                    self.assertEqual(stat.S_IMODE(d.stat().st_mode), 0o700, d)
                self.assertEqual(r.err.count("SKEL"), 1)
                self.assertTrue(r.inst, "a fresh home has no toolchain yet")
                if engine == "bwrap":
                    self.assertBind(r.argv, "--bind", box / ARCH, self.home)
                else:
                    self.assertArg(r.argv, f"{box / ARCH}:{self.home}")
                    self.assertArg(r.argv, f"{tmpdir}:/tmp")
                self.assertFalse([a for a in r.argv if str(self.root) in a])
                again = self.launch_capture("claude", "-s", engine)
                self.assertEqual(again.rc, 0, again.err)

    def test_home_stays_0700_after_skeleton_copy(self):
        for fail in (False, True):
            with self.subTest(skel_fail=fail):
                box = self.tmp / f"chmod-{fail}"
                self.home_tmp(box)
                self.configure(home=box)
                env = {"SKEL_CHMOD": str(box / ARCH)}
                if fail:
                    env["SKEL_FAIL"] = "1"
                r = self.launch_capture("bash", "-s", "bwrap", env_add=env)
                self.assertEqual(r.rc, 0, r.err)
                self.assertEqual(stat.S_IMODE((box / ARCH).stat().st_mode), 0o700)

    def test_existing_home_gets_skeleton_every_launch(self):
        # cp -an never overwrites, so re-running it is how a home whose first
        # launch died before the copy still gets one.
        for _ in range(2):
            r = self.launch_capture("claude", "-s", "bwrap")
            self.assertEqual(r.rc, 0, r.err)
            self.assertEqual(r.err.count("SKEL"), 1)

    def test_skeleton_failure_warns_and_launches(self):
        box = self.tmp / "skelfail"
        self.home_tmp(box)
        self.configure(home=box)
        r = self.launch_capture("bash", "-s", "bwrap", env_add={"SKEL_FAIL": "1"})
        self.assertEqual(r.rc, 0, r.err)
        self.assertIn("Agent Box: warning: couldn't copy /etc/skel into the home.", r.err)
        self.assertArg(r.argv, "/usr/bin/bash")


class Passthrough(LauncherTest):
    def test_dash_leading_harness_arg_passes_through(self):
        # everything after `--` reaches the harness verbatim, incl. `-`-leading args
        rc, argv, err = self.launch("codex", "-s", "podman", "--", "--weird-flag")
        self.assertEqual(rc, 0, err)
        self.assertArg(argv, "--weird-flag")

    def test_double_dash_separates_harness_args(self):
        # `agtbox <harness> -- <harness args>`: the args after `--` go to the harness.
        rc, argv, err = self.launch("claude", "-s", "bwrap", "--", "--resume", "X")
        self.assertEqual(rc, 0, err)
        bin_i = argv.index(self.sbin("claude"))
        # the user's `--` is consumed by the split; only --resume X follow the bin
        # (the `--` present in argv is bwrap's own arg terminator, before the bin)
        self.assertEqual(argv[bin_i + 1:], ["--resume", "X"])


class Volumes(LauncherTest):
    def test_v_and_r_distinct_paths(self):
        self.configure(rw=[str(self.rw)], ro=[str(self.ro)])
        rc, argv, err = self.launch("claude", "-s", "podman")
        self.assertEqual(rc, 0, err)
        self.assertArg(argv, f"{self.rw}:{self.rw}")
        self.assertArg(argv, f"{self.ro}:{self.ro}:ro")

    def test_same_path_v_and_r_is_an_error(self):
        self.configure(rw=[str(self.ro)], ro=[str(self.ro)])
        rc, argv, err = self.launch("claude", "-s", "podman")
        self.assertEqual(rc, 1)
        self.assertIn("given twice in the project layer", err)
        self.assertEqual(argv, [])


class ConfigLayers(LauncherTest):
    """The JSON config layers, blocks and the config report."""

    def setUp(self):
        super().setUp()
        self.src = self.tmp / "src"
        for d in ("proj", "client-x/a"):
            (self.src / d).mkdir(parents=True)
        self.ab = self.home / ".agent-box"

    def write_host(self, data):
        self.ab.mkdir(exist_ok=True)
        (self.ab / "config.json").write_text(json.dumps(data))

    def test_launch_from_home_is_refused_before_anything_is_created(self):
        self.configure(project=self.home)
        for sb in ("bwrap", "podman"):
            with self.subTest(sandbox=sb):
                rc, argv, err = self.launch("claude", "-s", sb, cwd=str(self.home))
                self.assertEqual(rc, 1, err)
                self.assertIn("refusing to mount", err)
                self.assertEqual(argv, [])

    def test_home_set_to_the_real_home_is_refused(self):
        self.configure(home=self.home)
        rc, argv, err = self.launch("claude", "-s", "bwrap")
        self.assertEqual(rc, 1, err)
        self.assertIn("refusing to mount", err)
        self.assertEqual(argv, [])

    def test_host_config_block_refuses_a_flag(self):
        self.write_host({"block": [str(self.ro)]})
        self.configure(ro=[str(self.ro)])
        rc, argv, err = self.launch("claude", "-s", "bwrap")
        self.assertEqual(rc, 1, err)
        self.assertIn(str(self.ab / "config.json"), err)
        self.assertEqual(argv, [])

    def test_flag_order_does_not_matter(self):
        self.configure(rw=[str(self.src / "proj")], ro=[str(self.src)])
        a = self.launch("claude", "-s", "bwrap")
        self.configure(rw=[str(self.src / "proj")], ro=[str(self.src)])
        b = self.launch("claude", "-s", "bwrap")
        self.assertEqual((a[0], b[0]), (0, 0), a[2] + b[2])
        self.assertEqual(a[1], b[1])
        self.assertLess(self.assertBind(a[1], "--ro-bind", self.src, self.src),
                        self.assertBind(a[1], "--bind", self.src / "proj", self.src / "proj"))

    def test_missing_ro_under_the_home_base_warns(self):
        # Only the arch home is Agent Box's own: another arch's missing dir under
        # the base is a plain missing ro mount, skipped with a warning.
        box = self.tmp / "box"
        self.home_tmp(box)
        other = box / ("riscv64" if ARCH != "riscv64" else "x86_64")
        self.configure(home=box, ro=[other])
        rc, argv, err = self.launch("bash", "-s", "bwrap")
        self.assertEqual(rc, 0, err)
        self.assertIn("does not exist; not mounting ", err)
        self.assertNoArg(argv, str(other))

    def test_host_config_adds_ro_mount_and_missing_ro_warns(self):
        self.write_host({"mounts": {"ro": [{"dst": str(p), "src": str(p)}
                                          for p in (self.ro, self.tmp / "missing")]}})
        rc, argv, err = self.launch("claude", "-s", "bwrap")
        self.assertEqual(rc, 0, err)
        self.assertBind(argv, "--ro-bind", self.ro, self.ro)
        self.assertIn("does not exist; not mounting ", err)
        self.assertNoArg(argv, str(self.tmp / "missing"))

    def test_missing_rw_errors(self):
        self.configure(rw=[str(self.tmp / "missing")])
        rc, argv, err = self.launch("claude", "-s", "bwrap")
        self.assertEqual(rc, 1, err)
        self.assertEqual(argv, [])

    def test_launch_without_config_fails_and_creates_nothing(self):
        other = self.tmp / "unconfigured"
        other.mkdir()
        shutil.rmtree(self.ab)
        for sb in ("bwrap", "podman"):
            rc, argv, err = self.launch("claude", "-s", sb, cwd=str(other))
            self.assertEqual(rc, 1, err)
            self.assertEqual(err, f"Error: no Agent Box config for {other}.\n"
                                  f"Run `agtbox.py config` there to set one up.\n")
            self.assertEqual(argv, [])
        self.assertFalse(self.ab.exists())

    def test_launch_from_subdir_of_configured_project_is_refused(self):
        sub = self.app / "sub"
        sub.mkdir()
        rc, _argv, err = self.launch("claude", "-s", "bwrap", cwd=str(sub))
        self.assertEqual(rc, 1, err)
        self.assertIn(f"no Agent Box config for {sub}.", err)

    def test_project_flag_selects_the_project(self):
        other = self.tmp / "elsewhere"
        other.mkdir()
        rc, argv, err = self.launch("claude", "-s", "bwrap", "-p", str(self.app), cwd=str(other))
        self.assertEqual(rc, 0, err)
        self.assertEqual(argv[argv.index("--chdir") + 1], str(self.app))

    def test_bad_project_json_errors(self):
        pfile = self.configure()
        pfile.write_text("{")
        rc, argv, err = self.launch("claude", "-s", "bwrap")
        self.assertEqual(rc, 1, err)
        self.assertIn(str(pfile), err)
        self.assertEqual(argv, [])

    def test_old_project_config_without_home_is_refused(self):
        from agtbox.config import SKELETON
        self.configure().write_text(json.dumps(SKELETON))
        rc, _argv, err = self.launch("claude", "-s", "bwrap")
        self.assertEqual(rc, 1, err)
        self.assertIn("agtbox.py config", err)

    def test_symlinked_src_refused_at_launch(self):
        link = self.tmp / "link"
        link.symlink_to(self.ro)
        self.configure(ro=[link])
        rc, argv, err = self.launch("claude", "-s", "bwrap")
        self.assertEqual(rc, 1, err)
        self.assertIn(f"Error: {link} (mounted at {link}", err)
        self.assertIn(f"contains a symlink: {link}", err)
        self.assertEqual(argv, [])

    def test_symlinked_home_refused_at_launch(self):
        real = self.tmp / "realbox"
        real.mkdir()
        link = self.tmp / "linkbox"
        link.symlink_to(real)
        pfile = self.configure()
        data = json.loads(pfile.read_text())
        data["home"] = str(link)
        pfile.write_text(json.dumps(data))
        rc, _argv, err = self.launch("claude", "-s", "bwrap")
        self.assertEqual(rc, 1, err)
        self.assertIn(f"{link} (home, ", err)

    def test_symlink_planted_in_home_mountpoint_refused(self):
        data = self.tmp / "data"
        data.mkdir()
        pfile = self.configure()
        cfg = json.loads(pfile.read_text())
        cfg["mounts"]["rw"] = [{"dst": "~/data", "src": str(data)}]
        pfile.write_text(json.dumps(cfg))
        (self.root / "data").symlink_to("/")
        rc, argv, err = self.launch("claude", "-s", "bwrap")
        self.assertEqual(rc, 1, err)
        self.assertIn(f"{self.root / 'data'} (mountpoint for {self.home / 'data'}) "
                      f"contains a symlink: {self.root / 'data'}", err)
        self.assertEqual(argv, [])

    def test_mapped_mount_lands_at_its_dst_and_mountpoint_is_created(self):
        data = self.tmp / "data"
        data.mkdir()
        pfile = self.configure()
        cfg = json.loads(pfile.read_text())
        cfg["mounts"]["rw"] = [{"dst": "~/data", "src": str(data)}]
        pfile.write_text(json.dumps(cfg))
        rc, argv, err = self.launch("claude", "-s", "bwrap")
        self.assertEqual(rc, 0, err)
        self.assertBind(argv, "--bind", data, self.home / "data")
        self.assertTrue((self.root / "data").is_dir())

    def test_hand_written_dst_over_a_system_mount_is_launched(self):
        pfile = self.configure()
        cfg = json.loads(pfile.read_text())
        cfg["mounts"]["ro"] = [{"dst": "/usr", "src": str(self.ro)}]
        pfile.write_text(json.dumps(cfg))
        rc, argv, err = self.launch("claude", "-s", "bwrap")
        self.assertEqual(rc, 0, err)
        self.assertBind(argv, "--ro-bind", self.ro, "/usr")

    def test_home_from_project_config_gets_arch_subdir(self):
        other = self.tmp / "other"
        self.home_tmp(other)
        self.configure(home=other, host={"home": str(self.tmp / "ignored")})
        r = self.launch_capture("claude", "-s", "bwrap")
        self.assertEqual(r.rc, 0, r.err)
        self.assertBind(r.argv, "--bind", other / ARCH, self.home)

    def test_skill_mounted_inside_ro_dot_claude(self):
        dot = self.home / ".claude"
        dot.mkdir()
        self.configure(ro=[str(dot)])
        rc, argv, err = self.launch("claude", "-s", "bwrap")
        self.assertEqual(rc, 0, err)
        skill = self.assertBind(argv, "--ro-bind", core.SKILL_SRC, dot / "skills/agent-box")
        self.assertLess(self.assertBind(argv, "--ro-bind", dot, dot), skill)
        self.assertTrue((dot / "skills/agent-box").is_dir())

    def test_config_without_flags_has_no_side_effects(self):
        p = self._run(["config", "-s", "bwrap"])
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertIn("/tmp", p.stdout)
        self.assertIn("project dir", p.stdout)
        self.assertIn(f"project: {self.app}", p.stdout)
        self.assertFalse([ln for ln in p.stdout.splitlines() if ln.startswith("ARG:")])
        self.assertFalse(self.root.joinpath(".ssh").exists())

    def test_config_needs_no_sandbox(self):
        empty = self.tmp / "nobin"
        empty.mkdir()
        p = self._run(["config"], path=str(empty))
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertIn("sandbox: none (its own mounts are added at launch)", p.stdout)
        self.assertIn("project dir", p.stdout)
        p = self._run(["config", "-s", "bwrap"])
        self.assertIn("sandbox: bwrap", p.stdout)

    def test_config_unconfigured_previews_a_new_config(self):
        other = self.tmp / "unconfigured"
        other.mkdir()
        p = self._run(["config", "-s", "bwrap"], cwd=str(other))
        self.assertEqual(p.returncode, 1, p.stderr)   # no terminal to confirm on
        self.assertIn("(new)", p.stdout)
        self.assertIn("project dir", p.stdout)

    def test_config_prints_layers_and_overrides(self):
        self.configure(rw=[self.app], ro=[self.ro])
        p = self._run(["config", "-s", "bwrap"])
        self.assertEqual(p.returncode, 0, p.stderr)
        rel = os.path.relpath(self.app, "/tmp")   # shown under its parent, /tmp
        app = next(ln for ln in p.stdout.splitlines() if ln.strip().startswith(rel + " "))
        self.assertTrue(app.rstrip().endswith("project  [overrides project dir rw]"), app)
        self.assertIn("env: HOME PATH PIP_BREAK_SYSTEM_PACKAGES", p.stdout)
        self.assertIn("(not present)", p.stdout)      # no host config written

    def test_config_shows_the_arch_home(self):
        p = self._run(["config", "-s", "bwrap"])
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertIn(f"~/.agent-box/home/{ARCH} ", p.stdout)   # tree shows $HOME as ~
        self.assertNotIn(f"_{ARCH}", p.stdout)

    def test_a_hide_key_is_refused_even_when_empty(self):
        path = self.configure()
        data = json.loads(path.read_text())
        data["mounts"]["hide"] = []
        path.write_text(json.dumps(data))
        for args in (["claude", "-s", "bwrap"], ["config", "-s", "bwrap"]):
            with self.subTest(args=args):
                rc, argv, err = self.launch(*args)
                self.assertEqual((rc, argv), (1, []), err)
                self.assertIn(str(path), err)
                self.assertIn("unknown key 'hide'", err)

    def test_mixed_credential_folders_are_blocked_but_named_paths_inside_are_not(self):
        for d in (".config/gh", ".local/share/fonts", "snap/tool", ".docker/cli-plugins",
                  "Library/Application Support/Tool",
                  "Library/Application Support/Google/Tool"):
            (self.home / d).mkdir(parents=True)
        for d in (".config", ".local", ".local/share", "snap", ".docker", "Library",
                  "Library/Application Support", "Library/Application Support/Google"):
            with self.subTest(refused=d):
                self.configure(ro=[self.home / d])
                rc, argv, err = self.launch("claude", "-s", "bwrap")
                self.assertEqual((rc, argv), (1, []), err)
                self.assertIn("refusing to mount", err)
        for d in (".config/gh", ".local/share/fonts", "snap/tool", ".docker/cli-plugins",
                  "Library/Application Support/Tool",
                  "Library/Application Support/Google/Tool"):
            with self.subTest(allowed=d):
                self.configure(ro=[self.home / d])
                rc, argv, err = self.launch("claude", "-s", "bwrap")
                self.assertEqual(rc, 0, err)
                self.assertBind(argv, "--ro-bind", self.home / d, self.home / d)

    def test_project_making_a_host_ro_mount_writable_is_refused(self):
        self.write_host({"mounts": {"ro": [{"dst": "/ref", "src": str(self.src / "client-x")}]}})
        self.configure(project=self.src)
        rc, argv, err = self.launch("claude", "-s", "bwrap", cwd=str(self.src))
        self.assertEqual((rc, argv), (1, []), err)
        self.assertIn("is read-only but inside", err)

    def test_the_agent_box_repo_itself_can_be_the_project(self):
        self.configure(project=REPO)
        rc, argv, err = self.launch("claude", "-s", "bwrap", cwd=str(REPO))
        self.assertEqual(rc, 0, err)
        self.assertBind(argv, "--bind", REPO, REPO)

    def test_skill_placeholder_is_private_but_skill_is_mounted_read_only(self):
        self.assertFalse((self.root / ".claude").exists())
        rc, argv, err = self.launch("claude", "-s", "bwrap")
        self.assertEqual(rc, 0, err)
        mp = self.root / ".claude/skills/agent-box"
        self.assertEqual(stat.S_IMODE(mp.stat().st_mode), 0o700)
        self.assertBind(argv, "--ro-bind", core.SKILL_SRC, self.home / ".claude/skills/agent-box")

    def test_symlink_planted_above_the_skill_mountpoint_refused(self):
        outside = self.tmp / "outside"
        outside.mkdir()
        (self.root / ".claude").symlink_to(outside)
        rc, argv, err = self.launch("claude", "-s", "bwrap")
        self.assertEqual((rc, argv), (1, []), err)
        self.assertIn(f"contains a symlink: {self.root / '.claude'}", err)
        self.assertEqual(list(outside.iterdir()), [])


class Devices(LauncherTest):
    def setUp(self):
        super().setUp()
        path = self.configure(host={"devices": ["/dev/null"]})
        data = json.loads(path.read_text())
        data["devices"] = ["/dev/null", "/dev/zero"]
        path.write_text(json.dumps(data))

    def test_launch_passes_them_to_each_sandbox(self):
        rc, argv, err = self.launch("claude", "-s", "bwrap")
        self.assertEqual(rc, 0, err)
        self.assertBind(argv, "--dev-bind", "/dev/null", "/dev/null")
        self.assertBind(argv, "--dev-bind", "/dev/zero", "/dev/zero")
        self.assertEqual(argv.count("--dev-bind"), 2)
        rc, argv, err = self.launch("claude", "-s", "podman")
        self.assertEqual(rc, 0, err)
        self.assertEqual(argv.count("--device"), 2)
        self.assertArg(argv, "keep-groups")

    def test_install_gets_none(self):
        self.stamp.unlink()
        for sandbox, option in (("bwrap", "--dev-bind"), ("podman", "--device")):
            with self.subTest(sandbox=sandbox):
                run = self.launch_capture("claude", "-s", sandbox)
                self.assertTrue(run.inst, run.err)
                self.assertNotIn(option, run.inst)


class MountpointReuse(LauncherTest):
    """Consecutive launcher processes with the same persistent home."""

    def run_project(self, project):
        rc, argv, err = self.launch("bash", "-s", "bwrap", cwd=project)
        self.assertEqual(rc, 0, err)
        self.assertBind(argv, "--bind", project, project)

    def test_parent_then_child_then_parent(self):
        parent = self.home / "src"
        child = parent / "project"
        child.mkdir(parents=True)
        for project in (parent, child):
            self.configure(project=project)
        self.run_project(parent)
        self.assertEqual(stat.S_IMODE((self.root / "src").stat().st_mode), 0o700)
        self.run_project(child)
        self.assertTrue((self.root / "src/project").is_dir())
        self.run_project(parent)
        self.assertTrue((self.root / "src/project").is_dir())

    def test_old_read_only_placeholder_stops_with_the_chmod_command(self):
        for name, deep in (("src", "src/project"), ("lib", "lib/a/b")):
            with self.subTest(deep=deep):
                old, project = self.root / name, self.home / deep
                old.mkdir(mode=0o500)
                self.addCleanup(old.chmod, 0o700)
                project.mkdir(parents=True)
                self.configure(project=project)
                rc, argv, err = self.launch("bash", "-s", "bwrap", cwd=project)
                self.assertEqual((rc, argv), (1, []), err)
                self.assertIn(f"chmod 700 {old}\n", err)
                self.assertNotIn("Traceback", err)
                self.assertEqual(stat.S_IMODE(old.stat().st_mode), 0o500)
                old.chmod(0o700)
                self.run_project(project)

    def test_sibling_mounts_share_a_new_parent(self):
        sources = [self.home / "src" / name for name in ("one", "two")]
        for source in sources:
            source.mkdir(parents=True)
        self.configure(rw=sources)
        self.run_project(self.app)
        for source in sources:
            self.assertTrue((self.root / "src" / source.name).is_dir())

    def test_wrong_type_leftover_is_refused_and_kept(self):
        src, mp = self.home / "data", self.root / "data"
        src.touch()
        self.configure(rw=[src])
        self.run_project(self.app)
        inode = mp.stat().st_ino
        src.unlink()
        src.mkdir()
        for run in (["config", "-s", "bwrap"], ["bash", "-s", "bwrap"]):
            r = self._run(run)
            self.assertEqual(r.returncode, 1, r.stderr)
            self.assertIn(f"the mountpoint {mp} is a file, but the mount needs a directory", r.stderr)
        self.assertEqual(mp.stat().st_ino, inode)

    def test_nonempty_placeholders_survive_type_conflicts(self):
        for name in ("directory", "file"):
            with self.subTest(target=name):
                src, mp = self.home / name, self.root / name
                self.configure(rw=[src])
                if name == "directory":
                    src.mkdir()
                    marker = mp
                else:
                    mp.mkdir()
                    src.touch()
                    marker = mp / "saved"
                marker.write_text("keep")
                rc, argv, err = self.launch("bash", "-s", "bwrap")
                self.assertEqual((rc, argv), (1, []), err)
                self.assertIn(str(mp), err)
                self.assertEqual(marker.read_text(), "keep")

    def test_empty_external_project_file_survives_type_conflict(self):
        existing = self.app / "empty"
        existing.touch()
        config = self.configure()
        data = json.loads(config.read_text())
        data["mounts"]["rw"] = [{"dst": str(existing), "src": str(self.rw)}]
        config.write_text(json.dumps(data))
        rc, argv, err = self.launch("bash", "-s", "bwrap")
        self.assertEqual((rc, argv), (1, []), err)
        self.assertIn(str(existing), err)
        self.assertTrue(existing.is_file())

    def test_socket_mounts_over_an_existing_socket(self):
        path = self.app / "s"
        with socket.socket(socket.AF_UNIX) as s:
            s.bind(str(path))
        self.configure(rw=[path])
        rc, argv, err = self.launch("bash", "-s", "bwrap")
        self.assertEqual(rc, 0, err)
        self.assertBind(argv, "--bind", path, path)


class ConfigCommand(LauncherTest):
    """`config` with changes: resolve, validate, preview, confirm, write."""

    def setUp(self):
        super().setUp()
        self.ab = self.home / ".agent-box"
        self.proj = self.tmp / "proj"
        self.proj.mkdir()

    def pfile(self, project=None):
        from agtbox.config import project_path
        return Path(project_path(str(project or self.proj), str(self.ab)))

    def test_edit_refuses_duplicate_keys_without_rewriting(self):
        original = '{"home":"/a","block":["/sensitive"],"block":[]}'
        self.pfile().write_text(original)
        result = self._run(["config", "-y", "-H", str(self.base)], cwd=self.proj)
        self.assertEqual(result.returncode, 1)
        self.assertIn("duplicate key 'block'", result.stderr)
        self.assertEqual(self.pfile().read_text(), original)

    def run_tty(self, args, answer=None, interrupt=False, cwd=None):
        """Run agtbox with a pty as stdin; type `answer`, or send SIGINT once the
        prompt shows. Returns (rc, stdout, stderr)."""
        import pty
        import signal
        import time
        master, slave = pty.openpty()
        env = dict(os.environ, HOME=str(self.home), PYTHONPATH=str(REPO),
                   PATH=f"{self.stub}:{os.environ['PATH']}")
        proc = subprocess.Popen([sys.executable, "-m", "agtbox", *args], stdin=slave,
                                stdout=subprocess.PIPE, stderr=subprocess.PIPE, env=env,
                                cwd=cwd or str(self.proj))
        os.close(slave)
        try:
            if interrupt:
                out = b""
                deadline = time.time() + 20
                while b"Apply these changes?" not in out and time.time() < deadline:
                    out += os.read(proc.stdout.fileno(), 4096)
                while True:  # one sent just before the read starts doesn't wake it
                    proc.send_signal(signal.SIGINT)
                    try:
                        rest, err = proc.communicate(timeout=1)
                        return proc.returncode, (out + rest).decode(), err.decode()
                    except subprocess.TimeoutExpired:
                        if time.time() > deadline:
                            raise
            os.write(master, answer.encode())
            out, err = proc.communicate(timeout=20)
            return proc.returncode, out.decode(), err.decode()
        finally:
            os.close(master)

    def test_config_new_with_y_writes_0600_and_prints_warning(self):
        p = self._run(["config", "-y", "-w", str(self.rw), "-r", str(self.ro)], cwd=str(self.proj))
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertIn("WARNING: -y: applying the changes above without confirmation.", p.stderr)
        self.assertIn(f"rw  {self.rw} \u2192 {self.rw}", p.stdout)
        self.assertIn(f"will create the host config {self.ab / 'config.json'}", p.stdout)
        self.assertIn(f"project: {self.proj}", p.stdout)          # the resulting report
        self.assertIn(f"Wrote {self.pfile()}.", p.stdout)
        data = json.loads(self.pfile().read_text())
        self.assertEqual(data["home"], os.path.realpath(self.base))
        self.assertEqual(data["mounts"]["rw"], [{"dst": str(self.rw), "src": str(self.rw)}])
        self.assertEqual(data["mounts"]["ro"], [{"dst": str(self.ro), "src": str(self.ro)}])
        for f in (self.pfile(), self.ab / "config.json"):
            self.assertEqual(stat.S_IMODE(f.stat().st_mode), 0o600, f)

    def test_config_adds_a_device_once(self):
        args = ["config", "-y", "-d", "/dev/null", "-d", "/dev/null"]
        p = self._run(args, cwd=str(self.proj))
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertIn("  device  /dev/null\n", p.stdout)
        self.assertIn("\ndevices: /dev/null\n", p.stdout)
        self.assertEqual(json.loads(self.pfile().read_text())["devices"], ["/dev/null"])
        p = self._run(args, cwd=str(self.proj))
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertNotIn("Changes to", p.stdout)
        self.assertNotIn("Wrote", p.stdout)

    def test_config_refuses_a_blocked_folder_as_a_device(self):
        p = self._run(["config", "-y", "-d", str(self.home)], cwd=str(self.proj))
        self.assertEqual(p.returncode, 1)
        self.assertIn(f"refusing to mount {self.home}", p.stderr)
        self.assertFalse(self.pfile().exists())

    def test_config_new_without_tty_or_y_writes_nothing(self):
        shutil.rmtree(self.ab)
        p = self._run(["config", "-w", str(self.rw)], cwd=str(self.proj))
        self.assertEqual(p.returncode, 1, p.stderr)
        self.assertIn("rerun with -y", p.stderr)
        self.assertIn(f"rw  {self.rw}", p.stdout)                 # the preview was shown
        self.assertFalse(self.ab.exists())

    def test_config_new_prompt_no_and_eof_write_nothing(self):
        for answer in ("n\n", "\n", "\x04"):
            with self.subTest(answer=answer):
                rc, out, err = self.run_tty(["config", "-w", str(self.rw)], answer)
                self.assertEqual(rc, 1, err)
                self.assertIn("Apply these changes? [y/N]", out)
                self.assertIn("Nothing changed.", out)
                self.assertFalse(self.pfile().exists())

    def test_config_new_prompt_yes_writes(self):
        rc, _out, err = self.run_tty(["config", "-w", str(self.rw)], "y\n")
        self.assertEqual(rc, 0, err)
        self.assertNotIn("WARNING", err)
        self.assertTrue(self.pfile().exists())

    def test_ctrl_c_at_prompt_exits_130_writes_nothing(self):
        rc, _out, err = self.run_tty(["config", "-w", str(self.rw)], interrupt=True)
        self.assertEqual(rc, 130, err)
        self.assertNotIn("Traceback", err)
        self.assertFalse(self.pfile().exists())

    def test_config_again_without_flags_only_prints(self):
        self.assertEqual(self._run(["config", "-y"], cwd=str(self.proj)).returncode, 0)
        before = self.pfile().read_text()
        p = self._run(["config"], cwd=str(self.proj))
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertIn(str(self.pfile()), p.stdout)
        self.assertNotIn("Changes to", p.stdout)
        self.assertNotIn("WARNING", p.stderr)
        self.assertEqual(self.pfile().read_text(), before)

    def test_config_with_flags_creates_a_missing_config(self):
        p = self._run(["config", "-y", "-r", str(self.ro)], cwd=str(self.proj))
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertIn(f"Changes to {self.pfile()}  (new):", p.stdout)
        self.assertEqual(json.loads(self.pfile().read_text())["mounts"]["ro"],
                         [{"dst": str(self.ro), "src": str(self.ro)}])

    def test_config_existing_duplicate_dst_refused(self):
        self.configure(ro=[self.ro])
        p = self._run(["config", "-y", "-w", str(self.ro)])
        self.assertEqual(p.returncode, 1, p.stderr)
        self.assertIn(f"{self.ro} is given twice in the project layer", p.stderr)

    def test_config_existing_keeps_unrelated_keys_and_appends(self):
        pfile = self.configure(ro=[self.ro])
        data = json.loads(pfile.read_text())
        data["env"] = ["FOO=1"]
        pfile.write_text(json.dumps(data))
        p = self._run(["config", "-y", "-w", str(self.rw)])
        self.assertEqual(p.returncode, 0, p.stderr)
        data = json.loads(pfile.read_text())
        self.assertEqual(data["env"], ["FOO=1"])
        self.assertEqual([e["src"] for e in data["mounts"]["ro"]], [str(self.ro)])
        self.assertEqual([e["src"] for e in data["mounts"]["rw"]], [str(self.rw)])
        self.assertEqual(stat.S_IMODE(pfile.stat().st_mode), 0o600)

    def test_config_new_through_a_symlink_then_launch(self):
        link = self.tmp / "link"
        link.symlink_to(self.rw)
        p = self._run(["config", "-y", "-w", str(link)], cwd=str(self.proj))
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertIn(f"rw  {link} \u2192 {self.rw}  (through a symlink)", p.stdout)
        rc, argv, err = self.launch("claude", "-s", "bwrap", cwd=str(self.proj))
        self.assertEqual(rc, 0, err)
        self.assertBind(argv, "--bind", self.rw, link)
        self.assertBind(argv, "--bind", self.proj, self.proj)

    def test_dst_under_home_is_written_with_tilde(self):
        d = self.home / "data"
        d.mkdir()
        p = self._run(["config", "-y", "-r", str(d)], cwd=str(self.proj))
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertEqual(json.loads(self.pfile().read_text())["mounts"]["ro"],
                         [{"dst": "~/data", "src": str(d)}])

    def test_config_new_refuses_missing_src(self):
        p = self._run(["config", "-y", "-w", str(self.tmp / "nope")], cwd=str(self.proj))
        self.assertEqual(p.returncode, 1, p.stderr)
        self.assertIn("does not exist", p.stderr)
        self.assertFalse(self.pfile().exists())

    def test_config_new_refuses_blocked_path(self):
        p = self._run(["config", "-y", "-r", str(self.home)], cwd=str(self.proj))
        self.assertEqual(p.returncode, 1, p.stderr)
        self.assertIn("refusing to mount", p.stderr)
        self.assertFalse(self.pfile().exists())

    def test_dst_over_a_sandbox_mount_shows_in_the_tree(self):
        p = self._run(["config", "-y", "-s", "bwrap", "-r", "/usr"], cwd=str(self.proj))
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertIn("[overrides sandbox ro]", p.stdout)

    def test_home_flag_is_resolved_and_add_shows_the_change(self):
        real = self.tmp / "realbox"
        real.mkdir()
        link = self.tmp / "linkbox"
        link.symlink_to(real)
        p = self._run(["config", "-y", "-H", str(link)], cwd=str(self.proj))
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertEqual(json.loads(self.pfile().read_text())["home"], str(real))
        p = self._run(["config", "-y", "-H", str(self.base)], cwd=str(self.proj))
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertIn(f"home: {real} \u2192 {self.base}", p.stdout)

    def test_config_new_previews_overrides(self):
        p = self._run(["config", "-y", "-r", str(self.proj)], cwd=str(self.proj))
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertIn("project  [overrides project dir rw]", p.stdout.split("Wrote")[0])

    def test_config_new_starts_no_sandbox(self):
        empty = self.tmp / "empty"
        empty.mkdir()
        p = self._run(["config", "-y", "-w", str(self.rw)], cwd=str(self.proj),
                      path=f"{empty}:/usr/bin:/bin")
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertFalse([ln for ln in p.stdout.splitlines() if ln.startswith(("ARG:", "BUILD:"))])
        self.assertFalse((self.root / ".ssh").exists())

    def test_config_leaves_an_existing_host_config_alone(self):
        text = '{"env": ["MINE"]}'
        (self.home / ".agent-box/config.json").write_text(text)
        p = self._run(["config", "-y", "-r", str(self.ro)], cwd=str(self.proj))
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertNotIn("will create the host config", p.stdout)
        self.assertEqual((self.home / ".agent-box/config.json").read_text(), text)


class EngineSelect(LauncherTest):
    def test_default_prefers_bwrap(self):
        # both stubs on PATH -> bwrap chosen; --clearenv is bwrap-only
        rc, argv, err = self.launch("claude")
        self.assertEqual(rc, 0, err)
        self.assertArg(argv, "--clearenv")

    def test_build_noop_under_bwrap(self):
        r = self.launch_capture("build", "-s", "bwrap")
        self.assertEqual(r.rc, 0, r.err)
        self.assertEqual((r.argv, r.build, r.inst), ([], [], []))

    def test_build_rebuilds_the_podman_image(self):
        r = self.launch_capture("build", "-s", "podman")
        self.assertEqual(r.rc, 0, r.err)
        self.assertIn("--pull=always", r.build)
        self.assertEqual(r.argv, [])

    def test_build_needs_no_project_config(self):
        other = self.tmp / "unconfigured"
        other.mkdir()
        r = self.launch_capture("build", "-s", "bwrap", cwd=str(other))
        self.assertEqual(r.rc, 0, r.err)


class ErrorCases(LauncherTest):
    # argparse owns flag/tool/engine validation: usage errors -> stderr, exit 2.
    def test_no_tool(self):
        rc, _, _ = self.launch("-s", "bwrap")
        self.assertEqual(rc, 2)

    def test_unknown_tool(self):
        rc, _, _ = self.launch("frobnicate")
        self.assertEqual(rc, 2)

    def test_unknown_flag(self):
        rc, _, _ = self.launch("-Z", "claude")
        self.assertEqual(rc, 2)

    def test_bad_engine(self):
        rc, _, _ = self.launch("claude", "-s", "bogus")
        self.assertEqual(rc, 2)

    def test_missing_optarg(self):
        rc, _, err = self.launch("claude", "-s", "bwrap", "-p")  # -p with no value
        self.assertEqual(rc, 2)
        self.assertIn("expected one argument", err)

    def test_help_exits_zero(self):
        # argparse: -h prints to stdout and exits 0 (the standard convention).
        p = self._run(["-h"])
        self.assertEqual(p.returncode, 0)
        self.assertIn("usage:", p.stdout.lower())

    def test_missing_volume_path(self):
        self.configure(rw=[str(self.tmp / "does-not-exist")])
        rc, _, err = self.launch("claude", "-s", "bwrap")
        self.assertEqual(rc, 1)
        self.assertIn("does not exist", err)

    def test_home_unset_clean_error(self):
        rc, _, err = self.launch("claude", "-s", "bwrap", drop_home=True)
        self.assertEqual(rc, 1)
        self.assertIn("HOME is not set", err)
        self.assertNotIn("Traceback", err)   # a clean message, not a crash


class InstallTrigger(LauncherTest):
    """ensure_tools(): when does first-run install fire? (toolchain is pre-seeded
    in setUp; remove pieces of it to force the trigger)."""

    def test_missing_stamp_triggers_install(self):
        self.stamp.unlink()
        r = self.launch_capture("claude", "-s", "bwrap")
        self.assertEqual(r.rc, 0, r.err)
        self.assertTrue(r.inst, "a missing .stamp must trigger install")
        self.assertIn("AGT_NPM_PKGS", r.inst)
        self.assertTrue(r.argv, "the harness should still run after install")

    def test_seeded_toolchain_skips_install(self):
        r = self.launch_capture("claude", "-s", "bwrap")
        self.assertEqual(r.rc, 0, r.err)
        self.assertFalse(r.inst, "a complete toolchain must skip install")

    def test_update_forces_install_of_every_harness(self):
        r = self.launch_capture("update", "-s", "bwrap")
        self.assertEqual(r.rc, 0, r.err)
        self.assertTrue(r.inst, "update must reinstall despite the stamp")
        self.assertIn("AGT_DO_CORE", r.inst)
        self.assertIn(f"updating the toolchain in {self.root}", r.err)
        pkgs = r.inst[r.inst.index("AGT_NPM_PKGS") + 1]
        for pkg in ("@anthropic-ai/claude-code", "@openai/codex"):
            self.assertIn(pkg, pkgs)
        self.assertEqual(r.argv, [])

    def test_update_ignores_broken_project_config_and_uses_explicit_home(self):
        self.configure().write_text("{")
        base = self.tmp / "other-home"
        self.home_tmp(base)
        for engine in ("bwrap", "podman"):
            result = self.launch_capture("update", "-s", engine, "-H", str(base))
            self.assertEqual(result.rc, 0, result.err)
            args = " ".join(result.inst)
            self.assertIn(str(base / ARCH), args)
            self.assertNotIn(str(self.app), args)
            self.assertNotIn("SKEL", result.err)
            self.assertNotIn("skills/agent-box", args)

    def test_update_gets_no_project_env_or_mounts(self):
        path = self.configure(rw=[self.rw])
        path.write_text(json.dumps({**json.loads(path.read_text()), "env": ["ONLY_HERE=1"]}))
        for engine in ("bwrap", "podman"):
            result = self.launch_capture("update", "-s", engine)
            self.assertEqual(result.rc, 0, result.err)
            args = " ".join(result.inst)
            for word in ("ONLY_HERE", str(self.rw), str(self.app)):
                self.assertNotIn(word, args)

    def test_update_needs_no_project_config(self):
        other = self.tmp / "unconfigured"
        other.mkdir()
        box = self.tmp / "upd"
        self.home_tmp(box)
        r = self.launch_capture("update", "-s", "bwrap", "-H", str(box), cwd=str(other))
        self.assertEqual(r.rc, 0, r.err)
        self.assertBind(r.inst, "--bind", box / ARCH, self.home)

    def test_missing_bin_retriggers_install(self):
        (self.bindir / "claude").unlink()
        r = self.launch_capture("claude", "-s", "bwrap")
        self.assertTrue(r.inst, "a missing CLI bin must re-trigger install")
        r2 = self.launch_capture("codex", "-s", "bwrap")
        self.assertFalse(r2.inst, "a present CLI must not trigger install")

    def test_present_nonexecutable_bin_skips_install(self):
        # The macOS/podman case: the toolchain persists but the host sees the CLI as
        # non-executable across the VM mount. Presence is enough -- executability is
        # the sandbox's concern, not the host's -- so this must NOT reinstall.
        os.chmod(self.bindir / "claude", 0o644)   # present, but no +x
        r = self.launch_capture("claude", "-s", "bwrap")
        self.assertEqual(r.rc, 0, r.err)
        self.assertFalse(r.inst, "a present CLI must not reinstall just for lacking +x")

    def test_another_arches_stamp_is_not_ours(self):
        # Two arches share one base: each has its own home, stamp included.
        other = "riscv64" if ARCH != "riscv64" else "x86_64"
        dst = self.base / other / ".local/lib/agent-box.stamp"
        dst.parent.mkdir(parents=True)
        self.stamp.rename(dst)
        r = self.launch_capture("claude", "-s", "bwrap")
        self.assertEqual(r.rc, 0, r.err)
        self.assertTrue(r.inst, "another arch's stamp must not count as installed")


class InstallEnv(LauncherTest):
    """The install env is the run's env (AGENT_ENV routing + config `env`) + the
    AGT_* inputs, the same for every sandbox."""

    def setUp(self):
        super().setUp()
        self.stamp.unlink()   # force the install to run

    def test_podman_install_env(self):
        r = self.launch_capture("claude", "-s", "podman")
        self.assertEqual(r.rc, 0, r.err)
        self.assertIn(f"HOME={self.home}", r.inst)            # AGENT_ENV routing
        self.assertIn(f"AGT_PREFIX={self.home}/.local", r.inst)      # AGT_* inputs

    def test_bwrap_install_env(self):
        r = self.launch_capture("claude", "-s", "bwrap")
        self.assertEqual(r.rc, 0, r.err)
        self.assertIn("AGT_NPM_PKGS", r.inst)                 # AGT_* inputs

    def test_install_mounts_the_home_and_arch_binds_but_no_project(self):
        for sb in ("bwrap", "podman"):
            with self.subTest(sandbox=sb):
                self.configure(rw=[str(self.rw)])
                r = self.launch_capture("claude", "-s", sb)
                self.assertEqual(r.rc, 0, r.err)
                if sb == "bwrap":
                    self.assertBind(r.inst, "--bind", self.root, self.home)
                    self.assertBind(r.inst, "--bind", self.tmpdir, "/tmp")
                else:
                    self.assertIn(f"{self.root}:{self.home}", r.inst)
                    self.assertIn(f"{self.tmpdir}:/tmp", r.inst)
                self.assertFalse([a for a in r.inst if f"_{ARCH}" in a])
                for word in r.inst:
                    self.assertNotIn(str(self.app), word)
                    self.assertNotIn(str(self.rw), word)
                    self.assertNotIn("skills/agent-box", word)

    def test_configured_proxy_reaches_install_on_both_sandboxes(self):
        # Engine formats env differently (bwrap `--setenv K V`, podman `-e K=V`),
        # so match on the key prefix.
        ab = self.home / ".agent-box"
        ab.mkdir(exist_ok=True)
        (ab / "config.json").write_text(json.dumps({"env": ["HTTPS_PROXY"]}))
        for sb in ("bwrap", "podman"):
            r = self.launch_capture("claude", "-s", sb, env_add={"HTTPS_PROXY": "http://proxy:8080"})
            self.assertEqual(r.rc, 0, r.err)
            self.assertTrue(any(a.startswith("HTTPS_PROXY") for a in r.inst),
                            f"{sb}: proxy must reach the install env; got {r.inst}")

    def test_unconfigured_proxy_is_not_passed(self):
        r = self.launch_capture("claude", "-s", "podman", env_add={"HTTPS_PROXY": "http://proxy:8080"})
        self.assertEqual(r.rc, 0, r.err)
        self.assertFalse([a for a in r.inst + r.argv if "HTTPS_PROXY" in a])


class Env(LauncherTest):
    """`env` entries from the config layers: `NAME` passed only when set on the
    host, `NAME=VALUE` always; nothing harness-specific is built in; the install
    never sees them."""

    def write_host(self, env):
        ab = self.home / ".agent-box"
        ab.mkdir(exist_ok=True)
        (ab / "config.json").write_text(json.dumps({"env": env}))

    def test_secret_values_never_in_engine_arguments(self):
        self.write_host(["TOKEN", "OTHER=literal-dummy"])
        self.stamp.unlink()
        log = self.tmp / "raw"
        for engine in ("bwrap", "podman"):
            result = self.launch_capture("opencode", "-s", engine,
                                         env_add={"TOKEN": "exported-dummy", "RAW_LOG": str(log)})
            self.assertEqual(result.rc, 0, result.err)
            self.assertGreaterEqual(len(log.read_text().splitlines()), 4)
            for value in ("literal-dummy", "exported-dummy"):
                self.assertNotIn(value, log.read_text() + result.err)
                self.assertIn(value, " ".join(result.inst))
                self.assertIn(value, " ".join(result.argv))
            log.unlink()

    def test_podman_refuses_a_line_break_and_bwrap_passes_it(self):
        self.write_host(["TOKEN"])
        env = {"TOKEN": "dummy\nsecond"}
        rc, argv, err = self.launch("claude", "-s", "bwrap", env_add=env)
        self.assertEqual(rc, 0, err)
        self.assertArg(argv, "TOKEN")
        rc, argv, err = self.launch("claude", "-s", "podman", env_add=env)
        self.assertEqual((rc, argv), (1, []))
        self.assertIn("TOKEN has a line break", err)
        self.assertNotIn("dummy", err)

    def test_launch_returns_the_harness_status(self):
        for engine in ("bwrap", "podman"):
            rc, _, err = self.launch("claude", "-s", engine, env_add={"RUN_STATUS": "37"})
            self.assertEqual(rc, 37, err)

    def test_nothing_harness_specific_by_default(self):
        rc, argv, err = self.launch("claude", "-s", "bwrap", env_add={"ANTHROPIC_API_KEY": "sek"})
        self.assertEqual(rc, 0, err)
        self.assertNoArg(argv, "ANTHROPIC_API_KEY")
        self.assertNoArg(argv, "sek")

    def test_host_config_pass_bwrap(self):
        self.write_host(["ANTHROPIC_API_KEY"])
        rc, argv, err = self.launch("claude", "-s", "bwrap", env_add={"ANTHROPIC_API_KEY": "sek"})
        self.assertEqual(rc, 0, err)
        self.assertArg(argv, "ANTHROPIC_API_KEY")   # --setenv key
        self.assertArg(argv, "sek")

    def test_host_config_pass_and_set_podman(self):
        self.write_host(["ANTHROPIC_API_KEY", "CLAUDE_CODE_DISABLE_EXPERIMENTAL_BETAS=1"])
        rc, argv, err = self.launch("claude", "-s", "podman", env_add={"ANTHROPIC_API_KEY": "sek"})
        self.assertEqual(rc, 0, err)
        self.assertArg(argv, "ANTHROPIC_API_KEY=sek")
        self.assertArg(argv, "CLAUDE_CODE_DISABLE_EXPERIMENTAL_BETAS=1")

    def test_unset_var_not_passed(self):
        self.write_host(["ANTHROPIC_API_KEY"])
        rc, argv, err = self.launch("claude", "-s", "bwrap", env_add={"ANTHROPIC_API_KEY": None})  # ensure unset
        self.assertEqual(rc, 0, err)
        self.assertNoArg(argv, "ANTHROPIC_API_KEY")

    def test_config_env_reaches_the_install(self):
        self.write_host(["SOME_FLAG=1"])
        self.stamp.unlink()   # force the install to run
        r = self.launch_capture("claude", "-s", "podman")
        self.assertEqual(r.rc, 0, r.err)
        self.assertIn("SOME_FLAG=1", r.inst)

    def test_terminal_passed_by_default(self):
        rc, argv, err = self.launch("claude", "-s", "podman", env_add={"TERM": "xterm-256color"})
        self.assertEqual(rc, 0, err)
        self.assertArg(argv, "TERM=xterm-256color")

    def test_protected_name_refused(self):
        self.write_host(["PATH=/evil"])
        rc, argv, err = self.launch("claude", "-s", "bwrap")
        self.assertEqual(rc, 1, err)
        self.assertIn("PATH", err)
        self.assertEqual(argv, [])

    def test_configured_tz_wins_under_podman(self):
        self.write_host(["TZ=UTC"])
        rc, pd, err = self.launch("claude", "-s", "podman")
        self.assertEqual(rc, 0, err)
        self.assertEqual([a for a in pd if a.startswith("TZ=")], ["TZ=UTC"])

    def test_tz_in_podman_argv_not_bwrap(self):
        # bwrap never sets TZ (it inherits host time via the /etc bind).
        _, bw, _ = self.launch("claude", "-s", "bwrap")
        self.assertFalse([a for a in bw if a.startswith("TZ=")])

    @unittest.skipUnless(
        os.path.islink("/etc/localtime") and "zoneinfo" in os.readlink("/etc/localtime"),
        "needs /etc/localtime -> .../zoneinfo/<zone>")
    def test_tz_derived_under_podman(self):
        _, pd, _ = self.launch("claude", "-s", "podman")
        self.assertTrue([a for a in pd if a.startswith("TZ=")], "podman run should carry TZ")


class NoEngine(LauncherTest):
    def test_no_engine_on_path(self):
        empty = self.tmp / "empty"
        empty.mkdir()
        rc, _, err = self.launch("claude", path=str(empty))   # neither bwrap nor podman
        self.assertEqual(rc, 1)
        self.assertIn("no sandbox found", err)


class CollidingFlag(LauncherTest):
    def test_harness_arg_colliding_with_launcher_flag_passes_through(self):
        # `-a /x` after `--` goes to the harness verbatim, NOT to the launcher.
        rc, argv, err = self.launch("claude", "-s", "bwrap", "--", "-a", "/x")
        self.assertEqual(rc, 0, err)
        self.assertArg(argv, "--chdir")
        self.assertArg(argv, str(self.app))         # project is still the pre-tool -a value
        bin_i = argv.index(self.sbin("claude"))
        self.assertEqual(argv[bin_i + 1:], ["-a", "/x"])   # -a /x sits after the harness bin


class ShimEntryPoint(unittest.TestCase):
    """The `bin/agtbox.py` shim is the primary human-facing entry point, but the
    integration tests above invoke `python3 -m agtbox` (the __main__.py path), which
    does NOT exercise the shim's own `sys.path.insert` bootstrap. Run the script
    DIRECTLY with PYTHONPATH cleared, so the only thing that can make `import agtbox`
    succeed is the shim adding the repo root itself."""

    def _run_shim(self, *args):
        env = dict(os.environ)
        env.pop("PYTHONPATH", None)   # the shim must add the repo root on its own
        # cwd is a tempdir, not the repo: a bare `python3 <script>` puts the script's
        # own dir (bin/) on sys.path, never cwd, so only the shim's insert can work.
        return subprocess.run([sys.executable, str(AGTBOX), *args],
                              capture_output=True, text=True, env=env, check=False,
                              cwd=tempfile.gettempdir())

    def test_help_via_shim(self):
        p = self._run_shim("-h")
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertIn("usage:", p.stdout.lower())
        for harness in ("bash", "claude", "codex", "opencode", "pi"):
            self.assertIn(harness, p.stdout)         # dynamically-discovered harness choices
        for command in ("update", "build", "config"):
            self.assertIn(command, p.stdout)       # the commands next to the harnesses

    def test_bad_harness_via_shim_exits_2(self):
        p = self._run_shim("frobnicate")
        self.assertEqual(p.returncode, 2)          # argparse bad-choice, through the shim


if __name__ == "__main__":
    unittest.main(verbosity=2)
