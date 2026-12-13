import io
import os
import shutil
import tempfile
import unittest
from pathlib import Path

from agtbox.config import ConfigFile
from agtbox.mounts import (BUILTIN, HOST, PROJECT, PROJECT_DIR, SANDBOX, SKILL, USER, Block,
                           Mount, blocks_from, check_blocks, is_within)


class IsWithin(unittest.TestCase):
    def test_is_within_by_components(self):
        self.assertTrue(is_within("/a/b/c", "/a/b"))
        self.assertFalse(is_within("/a/bc", "/a/b"))
        self.assertFalse(is_within("/a/b", "/a/b"))
        self.assertTrue(is_within("/x", "/"))
        self.assertFalse(is_within("/", "/"))


class Blocks(unittest.TestCase):
    def setUp(self):
        self.t = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.t, ignore_errors=True)

    def test_layers_are_ordered(self):
        self.assertEqual([BUILTIN, SANDBOX, HOST, PROJECT_DIR, PROJECT, USER, SKILL],
                         list(range(1, 8)))

    def test_blocks_from_strips_star(self):
        f = ConfigFile(path="c.json", block=["/a", "/b/*"])
        self.assertEqual(blocks_from([f]), [Block("/a", False, "c.json"), Block("/b", True, "c.json")])

    def test_block_equal_and_ancestors_refused_inside_allowed(self):
        b = [Block("/h/.ssh", False, "c")]
        for p in ["/h/.ssh", "/h", "/"]:
            with self.subTest(p=p), self.assertRaises(SystemExit):
                check_blocks([(p, "-r")], b)
        check_blocks([("/h/.ssh/known_hosts", "-r"), ("/h/src", "-r"), ("/h/.sshx", "-r")], b)

    def test_subtree_block_refuses_inside(self):
        b = [Block("/h/.agent-box/config", True, "c")]
        with self.assertRaises(SystemExit):
            check_blocks([("/h/.agent-box/config/p.json", "-w")], b)
        check_blocks([("/h/.agent-box/configx", "-w")], b)

    def test_symlink_to_blocked_path_is_refused(self):
        real = self.t / "home"
        real.mkdir()
        (self.t / "link").symlink_to(real)
        with self.assertRaises(SystemExit):
            check_blocks([(str(self.t / "link"), "-a")], [Block(str(real), False, "c")])

    def test_symlinked_block_entry_is_matched_resolved(self):
        real = self.t / "home"
        real.mkdir()
        (self.t / "linkhome").symlink_to(real)
        with self.assertRaises(SystemExit):
            check_blocks([(str(real), "-a")], [Block(str(self.t / "linkhome"), False, "c")])

    def test_all_refusals_listed_with_origins(self):
        b = [Block("/h/.ssh", False, "builtin.json")]
        with self.assertRaises(SystemExit) as cm:
            check_blocks([("/h", "-a"), ("/", "host.json")], b)
        msg = str(cm.exception.code)
        self.assertIn("refusing to mount /h (-a)", msg)
        self.assertIn("refusing to mount / (host.json)", msg)
        self.assertIn("/h/.ssh (builtin.json)", msg)
        self.assertTrue(msg.startswith("Error: "))


if __name__ == "__main__":
    unittest.main()
