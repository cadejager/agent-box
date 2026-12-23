import io
import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from agtbox import install


class InstallScript(unittest.TestCase):
    def test_is_syntactically_valid_bash(self):
        # install_script() is assembled from the releases.py table; a stray quote in
        # the template or a row would still break first-run install for every user
        # and no other test would notice.
        # `bash -n` parses without executing (no network/downloads).
        bash = shutil.which("bash") or "/bin/bash"
        for arch in ("x86_64", "aarch64"):
            script = install.install_script(arch)
            self.assertNotIn("@CONSTS@", script)
            self.assertNotIn("@CALLS@", script)
            r = subprocess.run([bash, "-n", "-c", script], check=False, capture_output=True, text=True)
            self.assertEqual(r.returncode, 0, r.stderr)

    def test_aux_tools_best_effort_and_stamp_last(self):
        s = install.install_script("x86_64")
        for tool in ("uv", "gh", "glab"):
            self.assertIn(f"install_tool {tool} optional bins", s)
        self.assertIn("install_tool node required tree", s)
        self.assertLess(s.index("install_tool glab"),
                        s.index('mv -f -- "${stamp_tmp}" "${AGT_STAMP}"'))

    def test_core_block_is_gated_and_npm_always_runs(self):
        s = install.install_script("x86_64")
        self.assertIn('if [ "${AGT_DO_CORE}" = "1" ]', s)        # core gated
        self.assertIn("npm", s)
        # npm install references AGT_NPM_PKGS unconditionally (outside the core gate)
        self.assertIn("${AGT_NPM_PKGS}", s)

    def test_script_uses_prefix_and_stamp_not_tools(self):
        s = install.install_script("aarch64")
        self.assertNotIn("AGT_TOOLS", s)
        self.assertIn('mv -f -- "${stamp_tmp}" "${AGT_STAMP}"', s)
        self.assertIn('"${AGT_PREFIX}/bin/npm"', s)


class AgtEnv(unittest.TestCase):
    def test_agt_env(self):
        from agtbox import core
        from agtbox.harnesses.claude import Claude
        pairs = dict(install.agt_env(Claude.packages, True))
        self.assertEqual(pairs["AGT_PREFIX"], f"{core.HOME}/.local")
        self.assertEqual(pairs["AGT_STAMP"], core.STAMP)
        self.assertNotIn("AGT_TOOLS", pairs)

    def test_carries_packages_and_do_core(self):
        from agtbox.harnesses.claude import Claude
        pairs = dict(install.agt_env(Claude.packages, do_core=True))
        self.assertEqual(pairs["AGT_NPM_PKGS"], "@anthropic-ai/claude-code")
        self.assertEqual(pairs["AGT_DO_CORE"], "1")

    def test_arch_vars_no_longer_cross_the_boundary(self):
        # Arch is substituted in Python and baked into the script literals.
        from agtbox.harnesses.claude import Claude
        pairs = dict(install.agt_env(Claude.packages, do_core=True))
        self.assertNotIn("AGT_NARCH", pairs)
        self.assertNotIn("AGT_GOARCH", pairs)


class InstallEnvContents(unittest.TestCase):
    """The install gets the run's own env (the same resolve_env result: config
    `env` included) plus the AGT_* inputs."""

    def test_run_env_plus_agt_inputs(self):
        from types import SimpleNamespace

        from agtbox.harnesses.claude import Claude
        home = SimpleNamespace(root="/nope", host_path=lambda p: "/nope/missing")
        ctx = SimpleNamespace(harness=Claude(), home=home,
                              env=[("HOME", "/h"), ("HTTPS_PROXY", "http://p")])
        sandbox = mock.Mock()
        sandbox.install_machine.return_value = "x86_64"
        with mock.patch("sys.stderr", io.StringIO()):
            install.ensure_tools(ctx, sandbox)
        pairs = sandbox.install.call_args.args[2]
        self.assertEqual(pairs[:2], ctx.env)
        self.assertEqual(dict(pairs)["AGT_NPM_PKGS"], "@anthropic-ai/claude-code")
        self.assertEqual(dict(pairs)["AGT_DO_CORE"], "1")

    def test_update_all_installs_core_and_every_package(self):
        from types import SimpleNamespace
        ctx = SimpleNamespace(env=[("HOME", "/h")])
        sandbox = mock.Mock()
        sandbox.install_machine.return_value = "x86_64"
        install.update_all(ctx, sandbox, ["a", "b"])
        pairs = dict(sandbox.install.call_args.args[2])
        self.assertEqual((pairs["AGT_NPM_PKGS"], pairs["AGT_DO_CORE"]), ("a b", "1"))
        self.assertEqual(pairs["HOME"], "/h")


class ResolveRedirect(unittest.TestCase):
    """resolve() in redirect mode: the tag is the last path segment of where
    releases/latest lands, and a non-version landing page is a failure."""

    def _resolve(self, landing):
        tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, tmp, ignore_errors=True)
        (tmp / "curl").write_text(f"#!/bin/sh\nprintf '%s' '{landing}'\n")
        (tmp / "curl").chmod(0o755)
        env = {**os.environ, "PATH": f"{tmp}:{os.environ['PATH']}",
               "AGT_PREFIX": str(tmp / "prefix"), "AGT_STAMP": str(tmp / "stamp"),
               "AGT_NPM_PKGS": "", "AGT_DO_CORE": "0"}
        script = install.install_script("x86_64") + '\nresolve "https://x/releases/latest" "" ""\n'
        return subprocess.run([shutil.which("bash") or "/bin/bash", "-c", script],
                              capture_output=True, text=True, env=env, check=False)

    def test_tag_is_last_segment_of_redirect(self):
        r = self._resolve("https://github.com/cli/cli/releases/tag/v2.102.0")
        self.assertEqual((r.returncode, r.stdout.strip()), (0, "v2.102.0"), r.stderr)

    def test_unversioned_tag_is_accepted(self):
        r = self._resolve("https://github.com/astral-sh/uv/releases/tag/0.13.0")
        self.assertEqual((r.returncode, r.stdout.strip()), (0, "0.13.0"), r.stderr)

    def test_non_release_landing_fails(self):
        # A repo without releases redirects to .../releases, not .../tag/<v>.
        r = self._resolve("https://github.com/cli/cli/releases")
        self.assertNotEqual(r.returncode, 0)
        self.assertEqual(r.stdout, "")


class SkipPathEndToEnd(unittest.TestCase):
    """Run the real generated script with curl/tar stubbed: nodejs.org answers, the
    auxiliary hosts fail. The script must warn, skip all three, still write .stamp,
    and exit 0 -- otherwise a blocked host stops the core toolchain completing."""

    def _stub_dir(self, tmp):
        stub = tmp / "stub"
        stub.mkdir()
        # curl: serve node's index.json, fail (7) for anything else.
        (stub / "curl").write_text(
            '#!/bin/sh\n'
            'for a in "$@"; do\n'
            '  case "$a" in\n'
            '    *nodejs.org*) echo \'[{"version":"v20.0.0","lts":"Iron"}]\'; exit 0 ;;\n'
            '  esac\n'
            'done\n'
            'exit 7\n')
        # tar: accept whatever it is handed, so node's "download" succeeds.
        # Must drain stdin: a consumer that exits early gives the upstream `echo` in
        # the stub curl a SIGPIPE, pipefail fails the pipeline, and the test is racy.
        # Fake tar populates its -C dir like a node tarball after --strip-components=1.
        (stub / "tar").write_text(
            '#!/bin/sh\ncat >/dev/null\n'
            'while [ $# -gt 0 ]; do [ "$1" = -C ] && d=$2; shift; done\n'
            'mkdir -p "$d/bin" "$d/lib/node_modules/npm" "$d/include/node" "$d/share"\n'
            'touch "$d/bin/node" "$d/lib/node_modules/npm/new.js" "$d/README.md" "$d/LICENSE"\n'
            'exit 0\n')
        for f in ("curl", "tar"):
            (stub / f).chmod(0o755)
        return stub

    def test_node_tree_keeps_only_listed_dirs_and_cleans_stale(self):
        def stubs(tmp):
            stub = self._stub_dir(tmp)
            # a previous install's leftovers inside the prefix
            old = tmp / "prefix" / "lib" / "node_modules" / "npm"
            old.mkdir(parents=True)
            (old / "old.js").write_text("x")
            (tmp / "prefix" / "bin").mkdir(exist_ok=True)
            (tmp / "prefix" / "bin" / "claude").write_text("keep me")
            return stub
        r, prefix = self._run(stubs)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertFalse((prefix / "lib/node_modules/npm/old.js").exists())
        self.assertTrue((prefix / "lib/node_modules/npm/new.js").exists())
        self.assertTrue((prefix / "bin/node").exists())              # merged into bin/
        self.assertFalse((prefix / "bin/bin").exists())              # not nested
        self.assertTrue((prefix / "bin/claude").exists())            # existing kept
        self.assertTrue((prefix / "include/node").is_dir())
        self.assertFalse((prefix / "README.md").exists())
        self.assertFalse((prefix / "LICENSE").exists())

    def test_blocked_aux_hosts_warn_and_still_stamp(self):
        r, tools = self._run(self._stub_dir)
        self.assertEqual(r.returncode, 0, r.stderr)
        for tool in ("uv", "gh", "glab"):
            self.assertIn(f"WARNING -- {tool} install failed", r.stderr)
        self.assertNotIn("WARNING -- node", r.stderr)         # node succeeded
        self.assertIn("skipped: uv gh glab", r.stderr)
        self.assertTrue((tools.parent / "lib" / "agent-box.stamp").exists(), r.stderr)

    def test_warning_names_the_first_host_contacted(self):
        # Derived from the URLs, so it cannot drift: each tool blames the first host
        # it contacts. None goes through an API host any more -- never astral.sh.
        r, _ = self._run(self._stub_dir)
        self.assertIn("gh install failed (github.com blocked?)", r.stderr)
        self.assertIn("uv install failed (github.com blocked?)", r.stderr)
        self.assertIn("glab install failed (gitlab.com blocked?)", r.stderr)
        self.assertNotIn("astral.sh", r.stderr)

    def test_progress_lines_are_emitted(self):
        r, _ = self._run(self._stub_dir)
        for tool in ("node", "uv", "gh", "glab"):
            self.assertIn(f"installing {tool}", r.stderr)

    def test_required_failure_is_loud_and_unstamped(self):
        def stubs(tmp):
            stub = tmp / "stub"
            stub.mkdir()
            (stub / "curl").write_text('#!/bin/sh\nexit 7\n')
            (stub / "tar").write_text('#!/bin/sh\ncat >/dev/null\nexit 0\n')
            for f in ("curl", "tar"):
                (stub / f).chmod(0o755)
            return stub
        r, tools = self._run(stubs)
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("ERROR -- node install failed", r.stderr)
        self.assertFalse((tools.parent / "lib" / "agent-box.stamp").exists())

    def _refresh(self, stub_name=None, stub="", **kw):
        """Run a core install over an existing one (stamp "old", bin/node "old"),
        with one more command stubbed. Returns the result, the stamp's text (None:
        no stamp) and bin/node's."""
        def stubs(tmp):
            d = self._stub_dir(tmp)
            if stub_name:
                (d / stub_name).write_text(stub)
                (d / stub_name).chmod(0o755)
            for name in ("lib/agent-box.stamp", "prefix/bin/node"):
                (tmp / name).parent.mkdir(parents=True)
                (tmp / name).write_text("old")
            return d
        r, tools = self._run(stubs, **kw)
        lib = tools.parent / "lib"
        stamp = lib / "agent-box.stamp"
        self.assertLessEqual(set(os.listdir(lib)), {stamp.name})  # no temp file left
        return r, stamp.read_text() if stamp.exists() else None, (tools / "bin/node").read_text()

    def test_success_renews_the_stamp(self):
        r, stamp, node = self._refresh()
        self.assertEqual((r.returncode, node), (0, ""), r.stderr)
        self.assertNotIn(stamp, (None, "", "old"))

    def test_failed_node_download_keeps_the_working_toolchain(self):
        # no version, then a version but no tarball
        for name, stub in (("curl", "#!/bin/sh\nexit 7\n"), ("tar", "#!/bin/sh\ncat >/dev/null\nexit 2\n")):
            with self.subTest(fails=name):
                r, stamp, node = self._refresh(name, stub)
                self.assertNotEqual(r.returncode, 0)
                self.assertIn("ERROR -- node install failed", r.stderr)
                self.assertEqual((stamp, node), ("old", "old"))

    def test_failed_cleanup_or_directory_creation_stops_before_copy(self):
        # The target prefix exists, so ignoring mkdir failure would still let cp succeed.
        for tool, target, expected in (
            ("mkdir", "*/node", "old"),  # work directory, before the install changes
            ("rm", "*/lib/node_modules/npm", None),
            ("rm", "*/include/node", None),
            ("mkdir", "*/prefix", None),
        ):
            with self.subTest(tool=tool, target=target):
                stub = (f'#!/bin/sh\ncase "$*" in {target}) exit 1 ;; esac\n'
                        f'exec "{shutil.which(tool)}" "$@"\n')
                r, stamp, node = self._refresh(tool, stub)
                self.assertNotEqual(r.returncode, 0, r.stderr)
                self.assertEqual((stamp, node), (expected, "old"))

    def test_failed_or_interrupted_copy_leaves_no_stamp(self):
        for end in ("exit 1", "kill -TERM $PPID; exit 1", "kill -HUP $PPID; exit 1", "kill -KILL $PPID; exit 1"):
            with self.subTest(end=end):
                r, stamp, _ = self._refresh("cp", f"#!/bin/sh\n{end}\n")
                self.assertNotEqual(r.returncode, 0)
                self.assertIsNone(stamp)

    def test_interruption_during_the_optional_tools_leaves_no_stamp(self):
        curl = ('#!/bin/sh\ncase "$*" in *nodejs.org*) echo \'[{"version":"v20.0.0","lts":"x"}]\'; exit 0 ;; esac\n'
                'kill -TERM 0\n')
        r, stamp, node = self._refresh("curl", curl)
        self.assertNotEqual(r.returncode, 0)
        self.assertEqual((stamp, node), (None, ""))

    def test_failed_stamp_write_leaves_no_stamp(self):
        for name in ("date", "mv"):
            with self.subTest(fails=name):
                r, stamp, _ = self._refresh(name, "#!/bin/sh\nexit 1\n")
                self.assertNotEqual(r.returncode, 0)
                self.assertIsNone(stamp)

    def test_missing_stamp_requests_core_setup(self):
        from types import SimpleNamespace

        from agtbox.harnesses.claude import Claude
        home = SimpleNamespace(root="/box", host_path=lambda p: "/nonexistent")
        ctx = SimpleNamespace(home=home, harness=Claude(), env=[])
        sandbox = mock.Mock()
        sandbox.install_machine.return_value = "x86_64"
        with mock.patch("sys.stderr", io.StringIO()):
            install.ensure_tools(ctx, sandbox)
        self.assertEqual(dict(sandbox.install.call_args.args[2])["AGT_DO_CORE"], "1")

    def test_unremovable_stamp_stops_before_the_tools_change(self):
        def stubs(tmp):
            (tmp / "lib/agent-box.stamp").mkdir(parents=True)
            (tmp / "prefix/bin").mkdir(parents=True)
            (tmp / "prefix/bin/node").write_text("old")
            return self._stub_dir(tmp)
        r, tools = self._run(stubs)
        self.assertNotEqual(r.returncode, 0)
        self.assertEqual((tools / "bin/node").read_text(), "old")

    def test_npm_failure_preserves_core_stamp(self):
        def stubs(tmp):
            (tmp / "lib").mkdir()
            (tmp / "lib/agent-box.stamp").write_text("old")
            npm = tmp / "prefix/bin/npm"
            npm.parent.mkdir(parents=True)
            npm.write_text("#!/bin/sh\nexit 8\n")
            npm.chmod(0o755)
            return self._stub_dir(tmp)
        for do_core in ("0", "1"):
            r, tools = self._run(stubs, AGT_DO_CORE=do_core, AGT_NPM_PKGS="fake")
            self.assertEqual(r.returncode, 8, r.stderr)
            stamp = (tools.parent / "lib/agent-box.stamp").read_text()
            self.assertTrue(stamp)
            self.assertEqual(stamp == "old", do_core == "0")

    def _run(self, make_stubs, **overrides):
        bash = shutil.which("bash") or "/bin/bash"
        tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, tmp, ignore_errors=True)
        stub = make_stubs(tmp)
        tools = tmp / "prefix"
        (tools / "bin").mkdir(parents=True, exist_ok=True)
        env = {**os.environ,
               "PATH": f"{stub}:{os.environ['PATH']}",
               "TMPDIR": str(tmp),
               "AGT_PREFIX": str(tools),
               "AGT_STAMP": str(tmp / "lib" / "agent-box.stamp"),
               "AGT_NPM_PKGS": "",
               "AGT_DO_CORE": "1", **overrides}
        r = subprocess.run([bash, "-c", install.install_script("x86_64")],
                           capture_output=True, text=True, env=env, check=False,
                           start_new_session=True)  # a stub may signal its whole group
        return r, tools


if __name__ == "__main__":
    unittest.main()
