import io
import os
import re
import shutil
import tempfile
import unittest
from pathlib import Path

from agtbox.config import ConfigFile
from agtbox.mounts import (
    BUILTIN,
    HOST,
    LAYER_NAMES,
    PROJECT,
    PROJECT_DIR,
    SANDBOX,
    SKILL,
    Block,
    Mount,
    Plan,
    blocks_from,
    check_blocks,
    is_within,
    plan,
    print_tree,
)


def M(dst, kind, src=None, **kw):
    if src is None and kind in ("rw", "ro"):
        src = dst
    return Mount(dst=dst, kind=kind, src=src, **kw)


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
        self.assertEqual([BUILTIN, SANDBOX, HOST, PROJECT_DIR, PROJECT, SKILL],
                         list(range(1, 7)))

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

    def test_parent_of_a_block_that_does_not_exist_yet_is_refused(self):
        (self.t / ".local").mkdir()
        b = [Block(str(self.t / ".local/share"), False, "c")]
        with self.assertRaises(SystemExit):
            check_blocks([(str(self.t / ".local"), "-r")], b)

    def test_block_under_a_symlinked_home_matches_the_real_path(self):
        (self.t / "gpfs/u/.config/gh").mkdir(parents=True)
        (self.t / "u").symlink_to(self.t / "gpfs/u")
        b = [Block(str(self.t / "u/.config"), False, "c")]
        with self.assertRaises(SystemExit):
            check_blocks([(str(self.t / "gpfs/u/.config"), "-r")], b)
        check_blocks([(str(self.t / "gpfs/u/.config/gh"), "-r")], b)


class Planner(unittest.TestCase):
    def setUp(self):
        self.T = T = os.path.realpath(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, T, ignore_errors=True)
        for d in ["src/proj", "src/client-x", "cfg/gh", "own"]:
            os.makedirs(f"{T}/{d}")
        Path(f"{T}/cfg/gh/hosts.yml").write_text("token")
        Path(f"{T}/hf").write_text("")
        self.OWN = f"{T}/own"

    def plan(self, entries):
        return plan(entries, [self.OWN])

    def test_sorted_parent_first_regardless_of_input_order(self):
        T = self.T
        p = self.plan([M(f"{T}/src/proj", "rw", layer=PROJECT, origin="p.json"),
                       M(f"{T}/src", "ro", layer=HOST, origin="c.json"),
                       M("/dev", "dev", layer=SANDBOX)])
        self.assertIsInstance(p, Plan)
        self.assertEqual(sorted(m.dst for m in p.mounts), sorted(["/dev", f"{T}/src", f"{T}/src/proj"]))
        dsts = [m.dst for m in p.mounts]
        self.assertLess(dsts.index(f"{T}/src"), dsts.index(f"{T}/src/proj"))

    def test_same_path_same_layer_errors(self):
        T = self.T
        with self.assertRaises(SystemExit) as cm:
            self.plan([M(f"{T}/src", "rw", layer=PROJECT, origin="a.json"),
                       M(f"{T}/src", "ro", layer=PROJECT, origin="b.json")])
        self.assertIn("a.json", str(cm.exception.code))
        self.assertIn("b.json", str(cm.exception.code))

    def test_higher_layer_wins_same_path(self):
        T = self.T
        p = self.plan([M(f"{T}/src", "rw", layer=BUILTIN), M(f"{T}/src", "ro", layer=PROJECT)])
        self.assertEqual([(m.dst, m.kind, m.layer) for m in p.mounts], [(f"{T}/src", "ro", PROJECT)])

    def test_missing_rw_src_overridden_by_a_higher_layer_is_fine(self):
        T = self.T
        p = self.plan([M(f"{T}/src", "rw", src=f"{T}/gone", layer=HOST),
                       M(f"{T}/src", "rw", layer=PROJECT)])
        self.assertEqual([(m.dst, m.layer) for m in p.mounts], [(f"{T}/src", PROJECT)])

    def test_missing_optional_rw_src_is_dropped(self):
        p = self.plan([M(f"{self.T}/gone", "rw", layer=SANDBOX, optional=True)])
        self.assertEqual((p.mounts, p.warnings), ([], []))

    def test_missing_rw_src_that_wins_is_refused(self):
        T = self.T
        with self.assertRaises(SystemExit) as cm:
            self.plan([M(f"{T}/src", "ro", layer=HOST),
                       M(f"{T}/src", "rw", src=f"{T}/gone", layer=PROJECT)])
        self.assertIn(f"{T}/gone", str(cm.exception.code))
        self.assertIn("does not exist", str(cm.exception.code))

    def test_missing_own_src_gets_a_dir_mountpoint(self):
        p = self.plan([M("/sbx", "rw", src=self.OWN, layer=BUILTIN),
                       M("/sbx/home", "rw", src=f"{self.OWN}/not-yet/arch", layer=BUILTIN, prepared=True)])
        self.assertEqual(p.create, [(self.OWN, "home", True)])

    def test_override_recorded_and_printed(self):
        T = self.T
        p = self.plan([M(f"{T}/cfg", "ro", layer=HOST),
                       M(f"{T}/cfg/gh", "ro", layer=HOST, origin="c.json"),
                       M(f"{T}/cfg/gh", "rw", layer=PROJECT, origin="p.json")])
        self.assertEqual((p.overrides[f"{T}/cfg/gh"].kind, p.overrides[f"{T}/cfg/gh"].layer),
                         ("ro", HOST))
        self.assertNotIn(f"{T}/cfg", p.overrides)
        out = io.StringIO()
        print_tree(p, "/nowhere", out)
        line = next(ln for ln in out.getvalue().splitlines() if ln.strip().startswith("gh "))
        self.assertTrue(line.endswith("project  [overrides host ro]"), line)

    def test_every_tree_line_names_its_layer(self):
        T = self.T
        p = self.plan([M(f"{T}/src", "ro", layer=HOST), M("/dev", "dev", layer=SANDBOX),
                       M(f"{T}/src", "rw", layer=PROJECT)])
        out = io.StringIO()
        print_tree(p, "/nowhere", out)
        names = sorted(LAYER_NAMES.values(), key=len, reverse=True)
        for line in out.getvalue().splitlines():
            bare = re.sub(r"  \[overrides [^]]+\]$", "", line)
            self.assertTrue(any(bare.endswith(n) for n in names), line)

    def test_missing_rw_errors_missing_ro_warns_optional_silent(self):
        T = self.T
        with self.assertRaises(SystemExit) as cm:
            self.plan([M(f"{T}/nope", "rw", layer=PROJECT, origin="p.json")])
        self.assertIn("does not exist", str(cm.exception.code))
        p = self.plan([M(f"{T}/nope", "ro", layer=HOST, origin="c.json")])
        self.assertEqual(p.mounts, [])
        self.assertIn(f"does not exist; not mounting {T}/nope", p.warnings[0])
        p = self.plan([M(f"{T}/nope", "ro", layer=SANDBOX, optional=True)])
        self.assertEqual((p.mounts, p.warnings), ([], []))

    def test_missing_ro_over_a_lower_entry_whose_src_is_missing_too_is_dropped(self):
        T = self.T
        p = self.plan([M("/x", "ro", src=f"{T}/gone1", layer=HOST, origin="c.json"),
                       M("/x", "ro", src=f"{T}/gone2", layer=PROJECT, origin="p.json")])
        self.assertEqual((p.mounts, len(p.warnings)), ([], 1))

    def test_missing_ro_over_a_missing_optional_sandbox_entry_is_dropped(self):
        T = self.T
        p = self.plan([M("/lib64", "ro", src=f"{T}/gone1", layer=SANDBOX, optional=True),
                       M("/lib64", "ro", src=f"{T}/gone2", layer=PROJECT, origin="p.json")])
        self.assertEqual((p.mounts, len(p.warnings)), ([], 1))

    def test_missing_ro_under_a_higher_entry_is_dropped(self):
        T = self.T
        p = self.plan([M("/x", "ro", src=f"{T}/gone", layer=HOST, origin="c.json"),
                       M("/x", "rw", src=f"{T}/src/proj", layer=PROJECT, origin="p.json")])
        self.assertEqual([(m.dst, m.kind) for m in p.mounts], [("/x", "rw")])

    def test_missing_source_under_own_root_is_kept_not_created(self):
        p = self.plan([M("/sbx/x", "ro", src=f"{self.OWN}/passwd", layer=SANDBOX, prepared=True)])
        self.assertEqual((p.create, p.warnings, len(p.mounts)), ([], [], 1))

    def test_missing_user_sources_in_managed_storage(self):
        src = f"{self.OWN}/missing"
        with self.assertRaisesRegex(SystemExit, "does not exist"):
            self.plan([M("/data", "rw", src=src, layer=PROJECT)])
        result = self.plan([M("/data", "ro", src=src, layer=HOST)])
        self.assertFalse(result.mounts)
        self.assertEqual(len(result.warnings), 1)

    def test_recheck_before_replacing_empty_file(self):
        target = Path(self.OWN) / "data"
        target.touch()
        entries = [M("/h", "rw", src=self.OWN),
                   M("/h/data", "rw", src=f"{self.T}/src", layer=PROJECT)]
        pending = self.plan(entries)
        target.write_text("new content")
        with self.assertRaisesRegex(SystemExit, "changed"):
            pending.prepare_mountpoints()
        self.assertEqual(target.read_text(), "new content")
        target.write_text("")
        os.link(target, target.with_name("other"))
        with self.assertRaisesRegex(SystemExit, "cannot replace"):
            self.plan(entries)

    def test_special_mountpoint_is_never_replaced(self):
        target = Path(self.OWN) / "data"
        os.mkfifo(target)
        with self.assertRaisesRegex(SystemExit, "cannot replace"):
            self.plan([M("/h", "rw", src=self.OWN),
                       M("/h/data", "rw", src=f"{self.T}/hf", layer=PROJECT)])
        self.assertTrue(target.is_fifo())

    def test_builtin_mountpoint_in_host_tree_goes_to_create(self):
        T = self.T
        p = self.plan([M(f"{T}/cfg", "ro", layer=HOST),
                       M(f"{T}/cfg/skills/agent-box", "ro", src=self.OWN, layer=SKILL)])
        self.assertEqual(p.create, [(f"{T}/cfg", "skills/agent-box", True)])
        self.assertEqual([m.dst for m in p.mounts], [f"{T}/cfg", f"{T}/cfg/skills/agent-box"])

    def test_user_mountpoint_in_host_tree_errors(self):
        T = self.T
        with self.assertRaises(SystemExit) as cm:
            self.plan([M(f"{T}/src", "ro", layer=HOST),
                       M(f"{T}/src/new", "ro", src=f"{T}/cfg", layer=PROJECT, origin="p.json")])
        self.assertIn("create it or mount something narrower", str(cm.exception.code))

    def test_user_mountpoint_in_project_tree_errors(self):
        T = self.T
        with self.assertRaises(SystemExit) as cm:
            self.plan([M(f"{T}/src", "rw", layer=PROJECT_DIR),
                       M(f"{T}/src/new", "ro", src=f"{T}/cfg", layer=PROJECT, origin="p.json")])
        self.assertIn("create it or mount something narrower", str(cm.exception.code))

    def test_mountpoint_in_own_root_is_created_for_any_layer(self):
        T = self.T
        p = self.plan([M("/sbx/home", "rw", src=self.OWN, layer=BUILTIN),
                       M("/sbx/home/data", "rw", src=f"{T}/src/proj", layer=PROJECT)])
        self.assertEqual((p.create, len(p.mounts)), ([(self.OWN, "data", True)], 2))

    def test_mountpoint_in_own_root_under_a_ro_parent_is_created(self):
        T = self.T
        p = self.plan([M("/sbx/ro", "ro", src=self.OWN, layer=HOST),
                       M("/sbx/ro/data", "rw", src=f"{T}/src/proj", layer=PROJECT)])
        self.assertEqual(p.create, [(self.OWN, "data", True)])

    def test_file_mountpoint_in_own_root_is_a_file(self):
        T = self.T
        p = self.plan([M("/sbx/home", "rw", src=self.OWN, layer=BUILTIN),
                       M("/sbx/home/.gitconfig", "ro", src=f"{T}/hf", layer=PROJECT)])
        self.assertEqual(p.create, [(self.OWN, ".gitconfig", False)])

    def test_symlink_in_writable_mountpoint_refused(self):
        T = self.T
        os.symlink("/", f"{self.OWN}/data")
        with self.assertRaises(SystemExit) as cm:
            self.plan([M("/sbx/home", "rw", src=self.OWN, layer=BUILTIN),
                       M("/sbx/home/data", "rw", src=f"{T}/src/proj", layer=PROJECT)])
        self.assertIn("contains a symlink", str(cm.exception.code))

    def test_symlink_parent_component_refused(self):
        T = self.T
        os.symlink(f"{T}/cfg", f"{self.OWN}/a")
        with self.assertRaises(SystemExit) as cm:
            self.plan([M("/sbx/home", "rw", src=self.OWN, layer=BUILTIN),
                       M("/sbx/home/a/gh", "ro", src=f"{T}/src/proj", layer=PROJECT)])
        self.assertIn("contains a symlink", str(cm.exception.code))

    def test_symlink_in_project_tree_mountpoint_refused(self):
        T = self.T
        os.symlink(f"{T}/cfg", f"{T}/src/proj/l")
        with self.assertRaises(SystemExit) as cm:
            self.plan([M(f"{T}/src/proj", "rw", layer=PROJECT_DIR),
                       M(f"{T}/src/proj/l", "ro", src=f"{T}/cfg", layer=PROJECT)])
        self.assertIn("contains a symlink", str(cm.exception.code))

    def test_symlink_under_a_ro_parent_refused(self):
        T = self.T
        os.symlink(f"{T}/src", f"{T}/cfg/l")
        with self.assertRaises(SystemExit) as cm:
            self.plan([M(f"{T}/cfg", "ro", layer=HOST),
                       M(f"{T}/cfg/l", "ro", src=f"{T}/src", layer=PROJECT)])
        self.assertIn("contains a symlink", str(cm.exception.code))

    def test_sandbox_mountpoints_not_walked(self):
        T = self.T
        os.symlink(f"{T}/hf", f"{T}/cfg/passwd")
        p = self.plan([M(f"{T}/cfg", "ro", layer=SANDBOX),
                       M(f"{T}/cfg/passwd", "ro", src=f"{T}/hf", layer=SANDBOX)])
        self.assertEqual(len(p.mounts), 2)


    def test_sandbox_mount_under_a_user_mount_is_walked(self):
        T = self.T
        os.symlink(f"{T}/cfg", f"{T}/src/proj/lib")
        with self.assertRaises(SystemExit) as cm:
            self.plan([M(f"{T}/var", "rw", src=f"{T}/src/proj", layer=PROJECT),
                       M(f"{T}/var/lib/ca", "ro", src=f"{T}/hf", layer=SANDBOX)])
        self.assertIn("contains a symlink", str(cm.exception.code))

    def test_missing_ro_over_a_lower_rw_mounts_neither(self):
        T = self.T
        p = self.plan([M("/x", "rw", src=f"{T}/src/proj", layer=HOST, origin="c.json"),
                       M("/x", "ro", src=f"{T}/gone", layer=PROJECT, origin="p.json")])
        self.assertEqual(p.mounts, [])
        self.assertEqual(p.warnings,
                         [f"{T}/gone (p.json, project layer) does not exist; not mounting /x"])

    def test_ro_inside_rw_on_the_host_is_refused(self):
        T = self.T
        rw = M(f"{T}/src", "rw", layer=PROJECT_DIR, origin="project dir")
        for name, ro in {
            "same place": M(f"{T}/src/proj", "ro", layer=PROJECT, origin="p.json"),
            "mapped elsewhere": M("/x", "ro", src=f"{T}/src/proj", layer=PROJECT, origin="p.json"),
            "same source": M("/x", "ro", src=f"{T}/src", layer=PROJECT, origin="p.json"),
            "host layer": M("/x", "ro", src=f"{T}/src/proj", layer=HOST, origin="p.json"),
        }.items():
            with self.subTest(name), self.assertRaises(SystemExit) as cm:
                self.plan([rw, ro])
            self.assertIn(f"{ro.src} (p.json, ", str(cm.exception.code))
            self.assertIn(f"is read-only but inside {T}/src, mounted read-write (project dir, ",
                          str(cm.exception.code))

    def test_ro_of_something_in_the_agent_box_home_is_refused(self):
        os.mkdir(f"{self.OWN}/x")
        with self.assertRaises(SystemExit):
            self.plan([M("/sbx/home", "rw", src=self.OWN, layer=BUILTIN),
                       M("/x", "ro", src=f"{self.OWN}/x", layer=PROJECT)])

    def test_ro_from_elsewhere_inside_a_rw_sandbox_path_is_fine(self):
        T = self.T
        p = self.plan([M("/sbx/home", "rw", src=self.OWN, layer=BUILTIN),
                       M("/sbx/home/data", "ro", src=f"{T}/cfg", layer=PROJECT)])
        self.assertEqual([m.kind for m in p.mounts], ["rw", "ro"])

    def test_ro_replacing_the_rw_mount_and_rw_inside_ro_are_fine(self):
        T = self.T
        self.plan([M(f"{T}/src", "rw", layer=PROJECT_DIR), M(f"{T}/src", "ro", layer=PROJECT)])
        self.plan([M(f"{T}/src", "ro", layer=HOST), M(f"{T}/src/proj", "rw", layer=PROJECT_DIR)])

    def test_agent_box_own_ro_mounts_are_not_checked(self):
        T = self.T
        p = self.plan([M(f"{T}/src", "rw", layer=PROJECT_DIR),
                       M("/skill", "ro", src=f"{T}/src/proj", layer=SKILL),
                       M("/sys", "ro", src=f"{T}/src/client-x", layer=SANDBOX)])
        self.assertEqual(len(p.mounts), 3)


class Tree(unittest.TestCase):
    def test_tree_indents_under_ancestor_entries(self):
        p = Plan(mounts=[
            Mount("/h", "rw", "/h/.agent-box/home", BUILTIN, "built-in"),
            Mount("/h/src", "ro", "/h/src", PROJECT, "p.json"),
            Mount("/h/src/x/y", "ro", "/h/other", PROJECT, "p.json"),
            Mount("/proc", "proc", None, SANDBOX, "bwrap"),
            Mount("/usr", "ro", "/usr", SANDBOX, "bwrap"),
        ], create=[("/h/.agent-box/home", "src", True)], warnings=[])
        out = io.StringIO()
        print_tree(p, "/h", out)
        rows = [re.split(r"\s{2,}", line.strip()) for line in out.getvalue().splitlines()]
        lines = out.getvalue().splitlines()
        self.assertEqual(rows[0], ["/h", "rw", "~/.agent-box/home", "built-in"])
        self.assertTrue(lines[1].startswith("  src "))
        self.assertEqual([c.strip() for c in rows[1]], ["src", "ro", "project"])
        self.assertTrue(lines[2].startswith("    x/y "))
        self.assertEqual([c.strip() for c in rows[2]], ["x/y", "ro", "~/other", "project"])
        self.assertEqual([c.strip() for c in rows[3]], ["/proc", "proc", "sandbox"])
        self.assertEqual([c.strip() for c in rows[4]], ["/usr", "ro", "sandbox"])
        self.assertEqual(lines[-1].split(), ["create:", "~/.agent-box/home/src", "(dir)"])


if __name__ == "__main__":
    unittest.main()
