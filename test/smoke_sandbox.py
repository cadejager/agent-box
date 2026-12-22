"""Real sandbox launches. Run via python3 -m unittest test.smoke_sandbox.

Set AGTBOX_SMOKE_BACKEND=podman to exercise rootless Podman instead.
"""
import json
import os
import platform
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from agtbox.home import Home

SHIM = Path(__file__).resolve().parents[1] / "bin" / "agtbox.py"
BACKEND = os.environ.get("AGTBOX_SMOKE_BACKEND", "bwrap")

CHECK = r"""
set -eu
[[ "$PWD" == "$1" && "$HOME" == "$2" ]]
[[ ! -e "$HOME/.ssh/id_smoke" && ! -v SMOKE_PRIVATE ]]
[[ "$SMOKE_PUBLIC" == $' dummy=token\nsecond line ' ]]
[[ "$(cat "$HOME/reference/data")" == original ]]
if (echo changed > "$HOME/reference/data") 2>/dev/null; then exit 2; fi
if [[ "$3" == child ]]; then
    [[ "$(cat "$HOME/persist")" == parent ]]
    [[ ! -e ../written ]]
fi
echo "$3" > written
echo "$3" > "$HOME/persist"
exit 37
"""


class RealSandbox(unittest.TestCase):
    def probe_bwrap(self):
        version = subprocess.check_output(["bwrap", "--version"], text=True).strip()
        probe = subprocess.run([
            "bwrap", "--unshare-pid", "--unshare-ipc", "--unshare-uts",
            "--dev", "/dev", "--proc", "/proc", "--ro-bind", "/usr", "/usr",
            "--ro-bind-try", "/lib", "/lib", "--ro-bind-try", "/lib64", "/lib64",
            "--", "/usr/bin/true",
        ], check=False, capture_output=True, text=True, timeout=15)
        if probe.returncode:
            reason = (f"{os.getenv('ImageOS', platform.system())} {os.getenv('ImageVersion', '')} "
                      f"{platform.release()} {version}: {probe.stderr.strip()}")
            if any(word in probe.stderr.lower() for word in
                   ("namespace", "not permitted", "permission denied", "can't mount proc", "/ns/ns")):
                print(f"::warning::Bubblewrap probe blocked on {reason}", flush=True)
                self.skipTest(reason)
            self.fail(reason)

    def test_two_launches(self):
        self.assertIn(BACKEND, ("bwrap", "podman"))
        self.assertNotEqual(os.geteuid(), 0, "run the smoke test as an ordinary user")
        if BACKEND == "bwrap":
            self.probe_bwrap()

        # Podman machines typically share the host home with the Linux guest.
        parent = Path.home() if BACKEND == "podman" else None
        home = Path(self.enterContext(tempfile.TemporaryDirectory(dir=parent))).resolve()
        box = Home(str(home / ".agent-box/home"), sandbox_home=str(home))
        tmp = Path(box.tmp_dir)
        self.assertFalse(os.path.lexists(tmp))
        self.addCleanup(lambda: shutil.rmtree(tmp) if tmp.exists() else None)
        stamp = Path(box.root) / ".local/lib/agent-box.stamp"
        stamp.parent.mkdir(parents=True)
        stamp.touch()
        key = home / ".ssh/id_smoke"
        key.parent.mkdir()
        key.write_text("synthetic key")
        reference = home / "reference/data"
        reference.parent.mkdir()
        reference.write_text("original")
        (home / ".agent-box/config.json").write_text(json.dumps({"env": ["SMOKE_PUBLIC"]}))
        project = home / "src"
        child = project / "sub"
        child.mkdir(parents=True)
        keep = ("PATH", "USER", "TMPDIR", "XDG_RUNTIME_DIR", "XDG_CONFIG_HOME", "XDG_DATA_HOME",
                "CONTAINER_HOST", "CONTAINER_CONNECTION", "DBUS_SESSION_BUS_ADDRESS")
        env = {name: os.environ[name] for name in keep if name in os.environ}
        env.update(HOME=str(home), SMOKE_PRIVATE="hidden", SMOKE_PUBLIC=" dummy=token\nsecond line ")
        if BACKEND == "podman":
            # The client still needs its host connection settings and image store.
            env.setdefault("XDG_CONFIG_HOME", str(Path.home() / ".config"))
            env.setdefault("XDG_DATA_HOME", str(Path.home() / ".local/share"))

        def launch(command, *args, status=0):
            result = subprocess.run(
                [sys.executable, str(SHIM), command, "-s", BACKEND, *args],
                cwd=cwd, env=env, stdin=subprocess.DEVNULL, capture_output=True, check=False,
                text=True, timeout=600 if BACKEND == "podman" else 30)
            self.assertEqual(result.returncode, status, result.stdout + result.stderr)

        for cwd, label in ((project, "parent"), (child, "child")):
            launch("config", "-y", "-r", str(reference.parent))
            launch("bash", "--", "-c", CHECK, "smoke", str(cwd), str(home), label, status=37)
            self.assertEqual((cwd / "written").read_text(), label + "\n")
            self.assertEqual((Path(box.root) / "persist").read_text(), label + "\n")
            self.assertFalse((home / "persist").exists())
            self.assertEqual(reference.read_text(), "original")
            self.assertEqual(key.read_text(), "synthetic key")
