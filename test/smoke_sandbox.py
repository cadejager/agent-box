"""Real sandbox launches. Run via python3 -m unittest test.smoke_sandbox.

Set AGTBOX_SMOKE_BACKEND=podman or =container for rootless Podman or Apple Container.
"""
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from agtbox.discovery import discover_sandboxes
from agtbox.home import Home

SHIM = Path(__file__).resolve().parents[1] / "bin" / "agtbox.py"
BACKEND = os.environ.get("AGTBOX_SMOKE_BACKEND", "bwrap")

CHECK = r"""
set -eu
[[ "$PWD" == "$1" && "$HOME" == "$2" ]]
[[ ! -e "$HOME/.ssh/id_smoke" && ! -v SMOKE_PRIVATE ]]
[[ "$SMOKE_PUBLIC" == "$4" ]]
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
    def test_two_launches(self):
        self.assertIn(BACKEND, ("bwrap", "container", "podman"))
        self.assertNotEqual(os.geteuid(), 0, "run the smoke test as an ordinary user")
        if BACKEND != "bwrap":  # a build here would leave an image without the user's CA certs
            self.assertTrue(discover_sandboxes()[BACKEND]().image_exists(),
                            f"build the image first: bin/agtbox.py build -s {BACKEND}")
        self.addCleanup(os.umask, os.umask(0o022))  # a group-writable home is refused

        # Podman machines typically share the host home with the Linux guest.
        parent = Path.home() if BACKEND != "bwrap" else None
        lines = " dummy=token\nsecond line "
        public = " dummy=token \"'# " if BACKEND != "bwrap" else lines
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
        env.update(HOME=str(home), SMOKE_PRIVATE="hidden", SMOKE_PUBLIC=public)
        if BACKEND == "podman":
            # The client still needs its host connection settings and image store.
            env.setdefault("XDG_CONFIG_HOME", str(Path.home() / ".config"))
            env.setdefault("XDG_DATA_HOME", str(Path.home() / ".local/share"))

        def launch(command, *args, status=0):
            result = subprocess.run(
                [sys.executable, str(SHIM), command, "-s", BACKEND, *args],
                cwd=cwd, env=env, stdin=subprocess.DEVNULL, capture_output=True, check=False,
                text=True, timeout=60)
            self.assertEqual(result.returncode, status, result.stdout + result.stderr)
            return result.stderr

        for cwd, label in ((project, "parent"), (child, "child")):
            launch("config", "-y", "-r", str(reference.parent))
            launch("bash", "--", "-c", CHECK, "smoke", str(cwd), str(home), label, public,
                   status=37)
            self.assertEqual((cwd / "written").read_text(), label + "\n")
            self.assertEqual((Path(box.root) / "persist").read_text(), label + "\n")
            self.assertFalse((home / "persist").exists())
            self.assertEqual(reference.read_text(), "original")
            self.assertEqual(key.read_text(), "synthetic key")

        if BACKEND != "bwrap":  # an env file can't hold a line break
            env["SMOKE_PUBLIC"] = lines
            err = launch("bash", "--", "-c", "true", status=1)
            self.assertIn("SMOKE_PUBLIC has a line break", err)
            self.assertNotIn("dummy", err)
