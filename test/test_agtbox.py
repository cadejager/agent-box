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
STUB = r"""#!/usr/bin/env bash
prefix=ARG
# The skeleton copy runs as a captured command (stdout swallowed): flag it on
# stderr, which the launcher passes through. SKEL_FAIL makes it fail.
case " $* " in
  *"/etc/skel"*) echo SKEL >&2; if [ -n "${SKEL_CHMOD:-}" ]; then chmod 755 "$SKEL_CHMOD"; fi; if [ -n "${SKEL_FAIL:-}" ]; then exit 3; fi ;;
esac
case " $* " in *AGT_NPM_PKGS*) prefix=INST ;; esac
case "$1" in
  image) exit 0 ;;
  build) printf 'BUILD:%s\n' "$@"; exit 0 ;;
  run)
    case " $* " in
      *" uname -m "*) echo aarch64; exit 0 ;;
    esac ;;
esac
printf "${prefix}:%s\n" "$@"
exit 0
"""


class LauncherTest(unittest.TestCase):
    """Base: a throwaway HOME with stubbed engines and a pre-seeded toolchain in
    the default Agent Box home."""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp()).resolve()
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

    def _run(self, args, set_home=True, drop_home=False, path=None, env_add=None, cwd=None):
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
        return subprocess.run([sys.executable, "-m", "agtbox", *args],
                              capture_output=True, text=True, env=env, check=False,
                              cwd=cwd)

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
        rc, argv, err = self.launch("-s", "bwrap", "-a", str(self.app),
                                    "-r", str(self.ro), "claude", "--", "--resume", "X")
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
        rc, argv, err = self.launch("-s", "bwrap", "-a", str(self.app), "-w", str(self.rw),
                                    "-r", str(self.ro), "claude")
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
        rc, argv, err = self.launch("-s", "bwrap", "-a", str(self.app), "claude")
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
        rc, argv, err = self.launch("-s", "bwrap", "-a", str(self.app), "claude")
        self.assertEqual(rc, 0, err)
        if os.path.exists("/var/lib/ca-certificates"):
            self.assertArg(argv, "/var/lib/ca-certificates")
        else:  # optional: absent on this host, so planned out (bwrap's -try would skip it)
            self.assertNoArg(argv, "/var/lib/ca-certificates")

    def test_synthetic_identity_bound(self):
        # To support LDAP-backed users, we generate synthetic passwd/group files
        # in the host-only ~/.agent-box and bind them over /etc/passwd and /etc/group.
        rc, argv, err = self.launch("-s", "bwrap", "-a", str(self.app), "claude")
        self.assertEqual(rc, 0, err)
        # must be bound AFTER the general /etc bind to overlay
        passwd = self.assertBind(argv, "--ro-bind", f"{self.home}/.agent-box/passwd", "/etc/passwd")
        self.assertBind(argv, "--ro-bind", f"{self.home}/.agent-box/group", "/etc/group")
        self.assertLess(argv.index("/etc"), passwd)
        self.assertEqual(stat.S_IMODE((self.home / ".agent-box").stat().st_mode), 0o700)


class PodmanArgv(LauncherTest):
    def test_configured_symlink_is_copied_into_the_private_home(self):
        link = self.home / "alias"
        link.symlink_to(self.ro)
        (self.home / ".agent-box/config.json").write_text(json.dumps({
            "mounts": {"ro": ["~/alias"]},
        }))
        rc, argv, err = self.launch("-s", "podman", "-a", str(self.app), "-r", str(self.ro), "bash")
        self.assertEqual(rc, 0, err)
        self.assertEqual(os.readlink(self.root / "alias"), str(self.ro))
        self.assertArg(argv, f"{self.ro}:{self.ro}:ro")

    def test_run_argv(self):
        rc, argv, err = self.launch("-s", "podman", "-a", str(self.app),
                                    "-r", str(self.ro), "opencode", "--", "--session", "Y")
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
        rc, argv, err = self.launch("-s", "podman", "-a", str(self.app), "-w", str(self.rw),
                                    "-r", str(self.ro), "claude")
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
                    rc, argv, err = self.launch("-s", engine, "-a", str(self.app), "opencode")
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
                rc, argv, err = self.launch("-s", engine, "-a", str(self.app), "opencode")
                self.assertEqual(rc, 1, err)
                self.assertNoArg(argv, self.sbin("opencode"))
                self.assertIn("frontend-1", err)
                self.assertIn("project /other", err)
                self.assertIn(str(lock), err)
                self.assertIn("rm --", err)
                self.assertTrue(lock.exists())

    def test_codex_resume_subcommand(self):
        rc, argv, err = self.launch("-a", str(self.app), "-s", "bwrap",
                                    "codex", "--", "resume", "Z")
        self.assertEqual(rc, 0, err)
        self.assertArg(argv, self.sbin("codex"))
        self.assertArg(argv, "resume")
        self.assertArg(argv, "Z")
        self.assertBind(argv, "--ro-bind", core.SKILL_SRC,
                        f"{self.home}/.agents/skills/agent-box")

    def test_bare_tool_injects_nothing(self):
        rc, argv, err = self.launch("-s", "bwrap", "-a", str(self.app), "claude")
        self.assertEqual(rc, 0, err)
        for word in ("--continue", "--resume", "--fork-session"):
            self.assertNoArg(argv, word)

    def test_opencode_setup_runs_before_launch(self):
        rc, argv, err = self.launch("-s", "bwrap", "-a", str(self.app), "opencode")
        self.assertEqual(rc, 0, err)
        oc = self.sbin("opencode")
        first = argv.index(oc)
        self.assertEqual(argv[first:first + 5], [oc, "service", "set", "disabled", "true"])
        self.assertEqual(argv.count(oc), 2)          # setup run, then the harness run
        self.assertEqual(argv[-2:], [oc, "--standalone"])

    def test_claude_has_no_setup_run(self):
        rc, argv, err = self.launch("-s", "bwrap", "-a", str(self.app), "claude")
        self.assertEqual(rc, 0, err)
        self.assertEqual(argv.count(self.sbin("claude")), 1)

    def test_opencode_launched_standalone(self):
        rc, argv, err = self.launch("-s", "bwrap", "-a", str(self.app),
                                    "opencode", "--", "--continue")
        self.assertEqual(rc, 0, err)
        oc = self.sbin("opencode")
        i = len(argv) - 1 - argv[::-1].index(oc)
        self.assertEqual(argv[i:], [oc, "--standalone", "--continue"])


class Pi(LauncherTest):
    """pi's native-code dirs need no binds of their own: the whole home is per arch."""

    def test_no_per_arch_binds(self):
        for engine in ("bwrap", "podman"):
            with self.subTest(engine=engine):
                rc, argv, err = self.launch("-s", engine, "-a", str(self.app), "pi")
                self.assertEqual(rc, 0, err)
                self.assertFalse([a for a in argv if ".pi/agent" in a])
                self.assertArg(argv, self.sbin("pi"))

    def test_other_harnesses_do_not_get_pi_paths(self):
        rc, argv, err = self.launch("-s", "bwrap", "-a", str(self.app), "claude")
        self.assertEqual(rc, 0, err)
        self.assertFalse([a for a in argv if ".pi/" in a])

    def test_args_pass_through_without_setup_run(self):
        rc, argv, err = self.launch("-s", "bwrap", "-a", str(self.app),
                                    "pi", "--", "--session", "S1")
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
                rc, argv, err = self.launch("-s", engine, "-a", str(self.app), "pi",
                                            env_add=keys)
                self.assertEqual(rc, 0, err)
                for k, v in keys.items():
                    self.assertFalse([a for a in argv if k in a or v in a],
                                     f"{k} leaked into {engine} argv")


class Bash(LauncherTest):
    """`bash` is a launchable "tool" that drops an audit shell INTO the sandbox: the
    system /usr/bin/bash, not a toolchain binary (so AGENT_BIN points at it directly)."""

    def test_bwrap_shell(self):
        rc, argv, err = self.launch("-s", "bwrap", "-a", str(self.app),
                                    "-r", str(self.ro), "bash", "--", "-c", "echo hi")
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
        rc, argv, err = self.launch("-s", "podman", "-a", str(self.app), "bash")
        self.assertEqual(rc, 0, err)
        self.assertArg(argv, "agent-box")        # the image
        self.assertArg(argv, "/usr/bin/bash")


class HomeFlag(LauncherTest):
    """-H/--home: any home dir; a fresh one is created private. The skeleton copy
    (never overwriting) runs on every launch."""

    def test_fresh_home_is_created_private_with_skeleton(self):
        for engine, flag in (("bwrap", "-H"), ("podman", "--home")):
            with self.subTest(engine=engine):
                box = self.tmp / f"homes-{engine}/box"
                tmpdir = self.home_tmp(box)
                r = self.launch_capture("-s", engine, flag, str(box), "-a", str(self.app),
                                        "claude")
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
                again = self.launch_capture("-s", engine, flag, str(box), "-a", str(self.app),
                                            "claude")
                self.assertEqual(again.rc, 0, again.err)

    def test_home_stays_0700_after_skeleton_copy(self):
        for fail in (False, True):
            with self.subTest(skel_fail=fail):
                box = self.tmp / f"chmod-{fail}"
                self.home_tmp(box)
                env = {"SKEL_CHMOD": str(box / ARCH)}
                if fail:
                    env["SKEL_FAIL"] = "1"
                r = self.launch_capture("-s", "bwrap", "-H", str(box), "-a", str(self.app),
                                        "bash", env_add=env)
                self.assertEqual(r.rc, 0, r.err)
                self.assertEqual(stat.S_IMODE((box / ARCH).stat().st_mode), 0o700)

    def test_existing_home_gets_skeleton_every_launch(self):
        # cp -an never overwrites, so re-running it is how a home whose first
        # launch died before the copy still gets one.
        for _ in range(2):
            r = self.launch_capture("-s", "bwrap", "-a", str(self.app), "claude")
            self.assertEqual(r.rc, 0, r.err)
            self.assertEqual(r.err.count("SKEL"), 1)

    def test_skeleton_failure_warns_and_launches(self):
        box = self.tmp / "skelfail"
        self.home_tmp(box)
        r = self.launch_capture("-s", "bwrap", "-H", str(box), "-a", str(self.app), "bash",
                                env_add={"SKEL_FAIL": "1"})
        self.assertEqual(r.rc, 0, r.err)
        self.assertIn("Agent Box: warning: couldn't copy /etc/skel into the home.", r.err)
        self.assertArg(r.argv, "/usr/bin/bash")

    def test_relative_home_is_resolved(self):
        box = self.tmp / "rel/box"
        self.home_tmp(box)
        r = self.launch_capture("-s", "bwrap", "-H", "rel/box", "-a", str(self.app), "bash",
                                cwd=str(self.tmp))
        self.assertEqual(r.rc, 0, r.err)
        self.assertBind(r.argv, "--bind", f"{os.path.realpath(box)}/{ARCH}", self.home)


class Passthrough(LauncherTest):
    def test_dash_leading_harness_arg_passes_through(self):
        # everything after `--` reaches the harness verbatim, incl. `-`-leading args
        rc, argv, err = self.launch("-s", "podman", "-a", str(self.app),
                                    "codex", "--", "--weird-flag")
        self.assertEqual(rc, 0, err)
        self.assertArg(argv, "--weird-flag")

    def test_double_dash_separates_harness_args(self):
        # `agtbox <harness> -- <harness args>`: the args after `--` go to the harness.
        rc, argv, err = self.launch("-s", "bwrap", "-a", str(self.app),
                                    "claude", "--", "--resume", "X")
        self.assertEqual(rc, 0, err)
        bin_i = argv.index(self.sbin("claude"))
        # the user's `--` is consumed by the split; only --resume X follow the bin
        # (the `--` present in argv is bwrap's own arg terminator, before the bin)
        self.assertEqual(argv[bin_i + 1:], ["--resume", "X"])


class Volumes(LauncherTest):
    def test_v_and_r_distinct_paths(self):
        rc, argv, err = self.launch("-s", "podman", "-a", str(self.app),
                                    "-w", str(self.rw), "-r", str(self.ro), "claude")
        self.assertEqual(rc, 0, err)
        self.assertArg(argv, f"{self.rw}:{self.rw}")
        self.assertArg(argv, f"{self.ro}:{self.ro}:ro")

    def test_same_path_v_and_r_is_an_error(self):
        rc, argv, err = self.launch("-s", "podman", "-a", str(self.app),
                                    "-w", str(self.ro), "-r", str(self.ro), "claude")
        self.assertEqual(rc, 1)
        self.assertIn("given twice in the user layer", err)
        self.assertEqual(argv, [])

    @unittest.skipIf(os.geteuid() == 0, "links made by root would be trusted")
    def test_planted_link_to_hidden_path_is_never_bound(self):
        (self.home / ".ssh").mkdir()
        (self.app / ".git").symlink_to(self.home / ".ssh")
        p = self._run(["-s", "bwrap", "-a", str(self.app), "-r", str(self.app / ".git"),
                       "--print-mounts", "bash"])
        self.assertNotEqual(p.returncode, 0)
        self.assertIn("not visible", p.stderr)
        self.assertNotIn(f"{self.home}/.ssh", p.stdout)

    def test_project_dir_on_a_hidden_path_is_refused(self):
        (self.home / ".aws").mkdir()
        rc, _argv, err = self.launch("-s", "bwrap", "-a", str(self.home / ".aws"), "bash")
        self.assertNotEqual(rc, 0)
        self.assertIn("hidden", err)
        self.assertIn("the project dir can't override a hide", err)
        self.assertNotIn("higher layer", err)

    @unittest.skipIf(os.geteuid() == 0, "links made by root would be trusted")
    def test_project_dir_through_a_link_to_a_hidden_path_is_refused(self):
        (self.home / ".ssh").mkdir()
        (self.app / "sub").symlink_to(self.home / ".ssh")
        rc, _argv, err = self.launch("-s", "bwrap", "-a", str(self.app / "sub"), "bash")
        self.assertNotEqual(rc, 0)
        self.assertIn("hidden", err)

    def test_project_dir_inside_a_block_is_allowed(self):
        (self.home / "src" / "p").mkdir(parents=True)
        rc, _argv, err = self.launch("-s", "bwrap", "-a", str(self.home / "src" / "p"), "bash")
        self.assertEqual(rc, 0, err)

    @unittest.skipIf(os.geteuid() == 0, "links made by root would be trusted")
    def test_project_dir_through_own_link_opens_at_real_path(self):
        (self.tmp / "lnk").symlink_to(self.app)
        rc, argv, err = self.launch("-s", "bwrap", "-a", str(self.tmp / "lnk"), "bash")
        self.assertEqual(rc, 0, err)
        self.assertArg(argv, "--chdir")
        self.assertEqual(argv[argv.index("--chdir") + 1], str(self.app))

    def test_symlink_planted_at_a_home_mountpoint_is_replaced(self):
        (self.home / "sub").mkdir()
        (self.home / "sub" / "f").write_text("x")
        elsewhere = self.tmp / "elsewhere"
        elsewhere.mkdir()
        self.root.mkdir(parents=True, exist_ok=True)
        (self.root / "sub").symlink_to(elsewhere)
        rc, _argv, err = self.launch("-s", "bwrap", "-a", str(self.app),
                                    "-r", str(self.home / "sub" / "f"), "bash")
        self.assertEqual(rc, 0, err)
        self.assertFalse((self.root / "sub").is_symlink())
        self.assertEqual(stat.S_IMODE(os.lstat(self.root / "sub").st_mode), 0o500)
        self.assertEqual(stat.S_IMODE(os.lstat(self.root / "sub" / "f").st_mode), 0o400)
        self.assertEqual(os.listdir(elsewhere), [])
        os.chmod(self.root / "sub", 0o700)

    @unittest.skipUnless(os.path.islink("/bin") and os.lstat("/bin").st_uid == 0
                         and os.readlink("/bin") == "usr/bin", "needs a root-owned /bin -> usr/bin")
    def test_real_root_owned_link_is_followed_end_to_end(self):
        rc, argv, err = self.launch("-s", "podman", "-a", str(self.app), "-r", "/bin", "bash")
        self.assertEqual(rc, 0, err)
        self.assertArg(argv, "/usr/bin:/bin:ro")


class ConfigLayers(LauncherTest):
    """The JSON config layers, blocks, hides and --print-mounts."""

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
        for sb in ("bwrap", "podman"):
            with self.subTest(sandbox=sb):
                rc, argv, err = self.launch("-s", sb, "claude", cwd=str(self.home))
                self.assertEqual(rc, 1, err)
                self.assertIn("refusing to mount", err)
                self.assertEqual(argv, [])
        self.assertFalse((self.ab / "config").exists())
        self.assertFalse((self.ab / "config.json").exists())

    def test_dash_H_on_home_is_refused(self):
        rc, argv, err = self.launch("-s", "bwrap", "-a", str(self.app), "-H", str(self.home), "claude")
        self.assertEqual(rc, 1, err)
        self.assertIn("refusing to mount", err)
        self.assertEqual(argv, [])

    def test_host_config_block_refuses_a_flag(self):
        self.write_host({"block": [str(self.ro)]})
        rc, argv, err = self.launch("-s", "bwrap", "-a", str(self.app), "-r", str(self.ro), "claude")
        self.assertEqual(rc, 1, err)
        self.assertIn(str(self.ab / "config.json"), err)
        self.assertEqual(argv, [])

    def test_flag_order_does_not_matter(self):
        a = self.launch("-s", "bwrap", "-a", str(self.app), "-r", str(self.src),
                        "-w", str(self.src / "proj"), "claude")
        b = self.launch("-s", "bwrap", "-a", str(self.app), "-w", str(self.src / "proj"),
                        "-r", str(self.src), "claude")
        self.assertEqual((a[0], b[0]), (0, 0), a[2] + b[2])
        self.assertEqual(a[1], b[1])
        self.assertLess(self.assertBind(a[1], "--ro-bind", self.src, self.src),
                        self.assertBind(a[1], "--bind", self.src / "proj", self.src / "proj"))

    def test_hide_under_ro_tree(self):
        rc, argv, err = self.launch("-s", "bwrap", "-a", str(self.app), "-r", str(self.src),
                                    "-x", str(self.src / "client-x"), "claude")
        self.assertEqual(rc, 0, err)
        hide = self.assertBind(argv, "--ro-bind", self.ab / "hidden-dir", self.src / "client-x")
        self.assertLess(self.assertBind(argv, "--ro-bind", self.src, self.src), hide)
        self.assertEqual(stat.S_IMODE(os.lstat(self.ab / "hidden-dir").st_mode), 0)
        os.chmod(self.ab / "hidden-dir", 0o700)  # let cleanup remove it

    def test_mount_inside_hide_errors(self):
        rc, argv, err = self.launch("-s", "bwrap", "-a", str(self.app), "-r", str(self.src),
                                    "-x", str(self.src / "client-x"),
                                    "-r", str(self.src / "client-x/a"), "claude")
        self.assertEqual(rc, 1, err)
        self.assertIn("inside the hidden", err)
        self.assertEqual(argv, [])

    def test_missing_ro_under_the_home_base_warns(self):
        # Only the arch home is Agent Box's own: another arch's missing dir under
        # the base is a plain missing -r, skipped with a warning.
        box = self.tmp / "box"
        self.home_tmp(box)
        other = box / ("riscv64" if ARCH != "riscv64" else "x86_64")
        rc, argv, err = self.launch("-s", "bwrap", "-H", str(box), "-a", str(self.app),
                                    "-r", str(other), "bash")
        self.assertEqual(rc, 0, err)
        self.assertIn("does not exist; skipping it", err)
        self.assertNoArg(argv, str(other))

    def test_host_config_adds_ro_mount_and_missing_ro_warns(self):
        self.write_host({"mounts": {"ro": [str(self.ro), str(self.tmp / "missing")]}})
        rc, argv, err = self.launch("-s", "bwrap", "-a", str(self.app), "claude")
        self.assertEqual(rc, 0, err)
        self.assertBind(argv, "--ro-bind", self.ro, self.ro)
        self.assertIn("does not exist; skipping it", err)
        self.assertNoArg(argv, str(self.tmp / "missing"))

    def test_missing_rw_errors(self):
        rc, argv, err = self.launch("-s", "bwrap", "-a", str(self.app),
                                    "-w", str(self.tmp / "missing"), "claude")
        self.assertEqual(rc, 1, err)
        self.assertEqual(argv, [])

    def test_project_config_skeleton_created_and_bad_json_errors(self):
        from agtbox.config import SKELETON, project_path
        rc, argv, err = self.launch("-s", "bwrap", "-a", str(self.app), "claude")
        self.assertEqual(rc, 0, err)
        pfile = Path(project_path(os.path.realpath(self.app), str(self.ab)))
        self.assertEqual(json.loads(pfile.read_text()), SKELETON)
        self.assertEqual(json.loads((self.ab / "config.json").read_text()), SKELETON)
        pfile.write_text("{")
        rc, argv, err = self.launch("-s", "bwrap", "-a", str(self.app), "claude")
        self.assertEqual(rc, 1, err)
        self.assertIn(str(pfile), err)
        self.assertEqual(argv, [])

    def test_home_from_host_config_gets_arch_subdir(self):
        other = self.tmp / "other"
        self.home_tmp(other)
        self.write_host({"home": str(other)})
        r = self.launch_capture("-s", "bwrap", "-a", str(self.app), "claude")
        self.assertEqual(r.rc, 0, r.err)
        self.assertBind(r.argv, "--bind", other / ARCH, self.home)

    def test_skill_inside_ro_dot_claude_is_skipped_without_creating_on_the_host(self):
        dot = self.home / ".claude"
        dot.mkdir()
        rc, argv, err = self.launch("-s", "bwrap", "-a", str(self.app), "-r", str(dot), "claude")
        self.assertEqual(rc, 0, err)
        self.assertIn("the bundled skill isn't mounted", err)
        self.assertNoArg(argv, core.SKILL_SRC)
        self.assertFalse((dot / "skills").exists())

    def test_skill_mounted_inside_ro_dot_claude_when_its_mountpoint_exists(self):
        dot = self.home / ".claude"
        (dot / "skills/agent-box").mkdir(parents=True)
        rc, argv, err = self.launch("-s", "bwrap", "-a", str(self.app), "-r", str(dot), "claude")
        self.assertEqual(rc, 0, err)
        skill = self.assertBind(argv, "--ro-bind", core.SKILL_SRC, dot / "skills/agent-box")
        self.assertLess(self.assertBind(argv, "--ro-bind", dot, dot), skill)

    def test_print_mounts_has_no_side_effects(self):
        p = self._run(["-s", "bwrap", "-a", str(self.app), "--print-mounts", "claude"])
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertIn("/tmp", p.stdout)
        self.assertIn("project dir", p.stdout)
        self.assertFalse([ln for ln in p.stdout.splitlines() if ln.startswith("ARG:")])
        self.assertFalse((self.ab / "config").exists())
        self.assertFalse((self.ab / "hidden-dir").exists())

    def test_print_mounts_shows_created_dirs(self):
        (self.home / "sub").mkdir()
        (self.home / "sub" / "rofile").write_text("x")
        p = self._run(["-s", "bwrap", "-a", str(self.app), "-r", str(self.home / "sub" / "rofile"),
                       "--print-mounts", "bash"])
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertIn("create: ~/sub (0500)", p.stdout)
        self.assertIn("create: ~/sub/rofile (0400)", p.stdout)

    def test_print_mounts_shows_the_arch_home(self):
        p = self._run(["-s", "bwrap", "-a", str(self.app), "--print-mounts", "claude"])
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertIn(f"~/.agent-box/home/{ARCH} ", p.stdout)   # tree shows $HOME as ~
        self.assertNotIn(f"_{ARCH}", p.stdout)

class EngineSelect(LauncherTest):
    def test_default_prefers_bwrap(self):
        # both stubs on PATH -> bwrap chosen; --clearenv is bwrap-only
        rc, argv, err = self.launch("-a", str(self.app), "claude")
        self.assertEqual(rc, 0, err)
        self.assertArg(argv, "--clearenv")

    def test_rebuild_noop_under_bwrap(self):
        rc, argv, err = self.launch("-b", "-s", "bwrap", "-a", str(self.app), "claude")
        self.assertEqual(rc, 0, err)
        self.assertNotIn("rebuild", err.lower())              # no warning
        self.assertArg(argv, self.sbin("claude"))  # still runs

    def test_clustered_flags(self):
        # -bs podman == -b -s podman
        rc, argv, err = self.launch("-bs", "podman", "-a", str(self.app),
                                    "opencode", "--", "--session", "Y")
        self.assertEqual(rc, 0, err)
        self.assertArg(argv, "agent-box")          # podman engine
        self.assertArg(argv, self.sbin("opencode"))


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
        rc, _, _ = self.launch("-s", "bogus", "claude")
        self.assertEqual(rc, 2)

    def test_missing_optarg(self):
        rc, _, err = self.launch("-s", "bwrap", "-a")  # -a with no value
        self.assertEqual(rc, 2)
        self.assertIn("expected one argument", err)

    def test_help_exits_zero(self):
        # argparse: -h prints to stdout and exits 0 (the standard convention).
        p = self._run(["-h"])
        self.assertEqual(p.returncode, 0)
        self.assertIn("usage:", p.stdout.lower())

    def test_missing_volume_path(self):
        rc, _, err = self.launch("-s", "bwrap", "-a", str(self.app),
                                 "-w", str(self.tmp / "does-not-exist"), "claude")
        self.assertEqual(rc, 1)
        self.assertIn("does not exist", err)

    def test_home_unset_clean_error(self):
        rc, _, err = self.launch("-s", "bwrap", "claude", drop_home=True)
        self.assertEqual(rc, 1)
        self.assertIn("HOME is not set", err)
        self.assertNotIn("Traceback", err)   # a clean message, not a crash


class InstallTrigger(LauncherTest):
    """ensure_tools(): when does first-run install fire? (toolchain is pre-seeded
    in setUp; remove pieces of it to force the trigger)."""

    def test_missing_stamp_triggers_install(self):
        self.stamp.unlink()
        r = self.launch_capture("-s", "bwrap", "-a", str(self.app), "claude")
        self.assertEqual(r.rc, 0, r.err)
        self.assertTrue(r.inst, "a missing .stamp must trigger install")
        self.assertIn("AGT_NPM_PKGS", r.inst)
        self.assertTrue(r.argv, "the harness should still run after install")

    def test_seeded_toolchain_skips_install(self):
        r = self.launch_capture("-s", "bwrap", "-a", str(self.app), "claude")
        self.assertEqual(r.rc, 0, r.err)
        self.assertFalse(r.inst, "a complete toolchain must skip install")

    def test_update_flag_forces_install(self):
        r = self.launch_capture("-u", "-s", "bwrap", "-a", str(self.app), "claude")
        self.assertEqual(r.rc, 0, r.err)
        self.assertTrue(r.inst, "-u must reinstall despite the stamp")

    def test_missing_bin_retriggers_install(self):
        (self.bindir / "claude").unlink()
        r = self.launch_capture("-s", "bwrap", "-a", str(self.app), "claude")
        self.assertTrue(r.inst, "a missing CLI bin must re-trigger install")
        r2 = self.launch_capture("-s", "bwrap", "-a", str(self.app), "codex")
        self.assertFalse(r2.inst, "a present CLI must not trigger install")

    def test_present_nonexecutable_bin_skips_install(self):
        # The macOS/podman case: the toolchain persists but the host sees the CLI as
        # non-executable across the VM mount. Presence is enough -- executability is
        # the sandbox's concern, not the host's -- so this must NOT reinstall.
        os.chmod(self.bindir / "claude", 0o644)   # present, but no +x
        r = self.launch_capture("-s", "bwrap", "-a", str(self.app), "claude")
        self.assertEqual(r.rc, 0, r.err)
        self.assertFalse(r.inst, "a present CLI must not reinstall just for lacking +x")

    def test_another_arches_stamp_is_not_ours(self):
        # Two arches share one base: each has its own home, stamp included.
        other = "riscv64" if ARCH != "riscv64" else "x86_64"
        dst = self.base / other / ".local/lib/agent-box.stamp"
        dst.parent.mkdir(parents=True)
        self.stamp.rename(dst)
        r = self.launch_capture("-s", "bwrap", "-a", str(self.app), "claude")
        self.assertEqual(r.rc, 0, r.err)
        self.assertTrue(r.inst, "another arch's stamp must not count as installed")


class InstallEnv(LauncherTest):
    """The install env is the run's env (AGENT_ENV routing + config `env`) + the
    AGT_* inputs, the same for every sandbox."""

    def setUp(self):
        super().setUp()
        self.stamp.unlink()   # force the install to run

    def test_podman_install_env(self):
        r = self.launch_capture("-s", "podman", "-a", str(self.app), "claude")
        self.assertEqual(r.rc, 0, r.err)
        self.assertIn(f"HOME={self.home}", r.inst)            # AGENT_ENV routing
        self.assertIn(f"AGT_PREFIX={self.home}/.local", r.inst)      # AGT_* inputs

    def test_bwrap_install_env(self):
        r = self.launch_capture("-s", "bwrap", "-a", str(self.app), "claude")
        self.assertEqual(r.rc, 0, r.err)
        self.assertIn("AGT_NPM_PKGS", r.inst)                 # AGT_* inputs

    def test_install_mounts_the_home_and_arch_binds_but_no_project(self):
        for sb in ("bwrap", "podman"):
            with self.subTest(sandbox=sb):
                r = self.launch_capture("-s", sb, "-a", str(self.app), "-w", str(self.rw),
                                        "claude")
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
            r = self.launch_capture("-s", sb, "-a", str(self.app), "claude",
                                    env_add={"HTTPS_PROXY": "http://proxy:8080"})
            self.assertEqual(r.rc, 0, r.err)
            self.assertTrue(any(a.startswith("HTTPS_PROXY") for a in r.inst),
                            f"{sb}: proxy must reach the install env; got {r.inst}")

    def test_unconfigured_proxy_is_not_passed(self):
        r = self.launch_capture("-s", "podman", "-a", str(self.app), "claude",
                                env_add={"HTTPS_PROXY": "http://proxy:8080"})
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

    def test_nothing_harness_specific_by_default(self):
        rc, argv, err = self.launch("-s", "bwrap", "-a", str(self.app), "claude",
                                    env_add={"ANTHROPIC_API_KEY": "sek"})
        self.assertEqual(rc, 0, err)
        self.assertNoArg(argv, "ANTHROPIC_API_KEY")
        self.assertNoArg(argv, "sek")

    def test_host_config_pass_bwrap(self):
        self.write_host(["ANTHROPIC_API_KEY"])
        rc, argv, err = self.launch("-s", "bwrap", "-a", str(self.app), "claude",
                                    env_add={"ANTHROPIC_API_KEY": "sek"})
        self.assertEqual(rc, 0, err)
        self.assertArg(argv, "ANTHROPIC_API_KEY")   # --setenv key
        self.assertArg(argv, "sek")

    def test_host_config_pass_and_set_podman(self):
        self.write_host(["ANTHROPIC_API_KEY", "CLAUDE_CODE_DISABLE_EXPERIMENTAL_BETAS=1"])
        rc, argv, err = self.launch("-s", "podman", "-a", str(self.app), "claude",
                                    env_add={"ANTHROPIC_API_KEY": "sek"})
        self.assertEqual(rc, 0, err)
        self.assertArg(argv, "ANTHROPIC_API_KEY=sek")
        self.assertArg(argv, "CLAUDE_CODE_DISABLE_EXPERIMENTAL_BETAS=1")

    def test_unset_var_not_passed(self):
        self.write_host(["ANTHROPIC_API_KEY"])
        rc, argv, err = self.launch("-s", "bwrap", "-a", str(self.app), "claude",
                                    env_add={"ANTHROPIC_API_KEY": None})  # ensure unset
        self.assertEqual(rc, 0, err)
        self.assertNoArg(argv, "ANTHROPIC_API_KEY")

    def test_config_env_reaches_the_install(self):
        self.write_host(["SOME_FLAG=1"])
        self.stamp.unlink()   # force the install to run
        r = self.launch_capture("-s", "podman", "-a", str(self.app), "claude")
        self.assertEqual(r.rc, 0, r.err)
        self.assertIn("SOME_FLAG=1", r.inst)

    def test_terminal_passed_by_default(self):
        rc, argv, err = self.launch("-s", "podman", "-a", str(self.app), "claude",
                                    env_add={"TERM": "xterm-256color"})
        self.assertEqual(rc, 0, err)
        self.assertArg(argv, "TERM=xterm-256color")

    def test_protected_name_refused(self):
        self.write_host(["PATH=/evil"])
        rc, argv, err = self.launch("-s", "bwrap", "-a", str(self.app), "claude")
        self.assertEqual(rc, 1, err)
        self.assertIn("PATH", err)
        self.assertEqual(argv, [])

    def test_configured_tz_wins_under_podman(self):
        self.write_host(["TZ=UTC"])
        rc, pd, err = self.launch("-s", "podman", "-a", str(self.app), "claude")
        self.assertEqual(rc, 0, err)
        self.assertEqual([a for a in pd if a.startswith("TZ=")], ["TZ=UTC"])

    def test_tz_in_podman_argv_not_bwrap(self):
        # bwrap never sets TZ (it inherits host time via the /etc bind).
        _, bw, _ = self.launch("-s", "bwrap", "-a", str(self.app), "claude")
        self.assertFalse([a for a in bw if a.startswith("TZ=")])

    @unittest.skipUnless(
        os.path.islink("/etc/localtime") and "zoneinfo" in os.readlink("/etc/localtime"),
        "needs /etc/localtime -> .../zoneinfo/<zone>")
    def test_tz_derived_under_podman(self):
        _, pd, _ = self.launch("-s", "podman", "-a", str(self.app), "claude")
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
        rc, argv, err = self.launch("-s", "bwrap", "-a", str(self.app),
                                    "claude", "--", "-a", "/x")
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
        for flag in ("-s", "-w", "-u", "-H", "--home"):
            self.assertIn(flag, p.stdout)          # renamed/new flags surfaced

    def test_bad_harness_via_shim_exits_2(self):
        p = self._run_shim("frobnicate")
        self.assertEqual(p.returncode, 2)          # argparse bad-choice, through the shim


if __name__ == "__main__":
    unittest.main(verbosity=2)
