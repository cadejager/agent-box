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
    PROJECT,
    PROJECT_DIR,
    SANDBOX,
    SKILL,
    USER,
    Block,
    Mount,
    Plan,
    blocks_from,
    check_blocks,
    is_within,
    plan,
    print_tree,
)
from agtbox.resolve import resolve_request


def untrusted(path, kind, layer, origin):
    return resolve_request(path, kind, layer, origin, trusted=lambda p: False)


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

    def test_link_copy_checks_its_name_and_leaves_its_target_to_bind_checks(self):
        root = self.t.resolve()
        (root / "link").symlink_to("blocked")
        link = untrusted(str(root / "link"), "ro", USER, "-r")
        check_blocks([], [Block(str(root / "blocked"), True, "c")], links=[link])
        with self.assertRaises(SystemExit):
            check_blocks([], [Block(str(root / "link"), False, "c")], links=[link])

    def test_block_on_a_symlinked_path_protects_its_real_path_and_above(self):
        T = self.t.resolve()
        (T / "real").mkdir()
        (T / "blk").symlink_to(T / "real")
        b = [Block(str(T / "blk"), False, "c")]
        for p in [T / "real", T]:
            with self.subTest(p=p), self.assertRaises(SystemExit):
                check_blocks([(str(p), "-r")], b)
        check_blocks([(str(T / "real" / "x"), "-r")], b)

    def test_request_through_a_trusted_link_to_a_blocked_path_is_refused(self):
        T = self.t.resolve()
        (T / "blocked").mkdir()
        (T / "al").symlink_to(T / "blocked")
        m = resolve_request(str(T / "al"), "ro", USER, "-r", trusted=lambda p: True)
        self.assertEqual((m.dst, m.src), (str(T / "al"), str(T / "blocked")))
        with self.assertRaises(SystemExit):
            check_blocks([(m.dst, "-r"), (m.src, "-r")], [Block(str(T / "blocked"), False, "c")])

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


class Planner(unittest.TestCase):
    def setUp(self):
        self.T = T = os.path.realpath(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, T, ignore_errors=True)
        for d in ["src/proj", "src/client-x", "cfg/gh", "own", "hd"]:
            os.makedirs(f"{T}/{d}")
        Path(f"{T}/cfg/gh/hosts.yml").write_text("token")
        Path(f"{T}/hf").write_text("")
        os.symlink(f"{T}/cfg", f"{T}/lnk")
        self.OWN, self.HD, self.HF = f"{T}/own", f"{T}/hd", f"{T}/hf"

    def plan(self, entries):
        return plan(entries, [self.OWN], self.HD, self.HF, link_roots=[self.OWN])

    def hidden(self, p):
        return [m for m in p.mounts if m.hidden]

    def test_sorted_parent_first_regardless_of_input_order(self):
        T = self.T
        p = self.plan([M(f"{T}/src/proj", "rw", layer=USER, origin="-w"),
                       M(f"{T}/src", "ro", layer=USER, origin="-r"),
                       M("/dev", "dev", layer=SANDBOX)])
        self.assertIsInstance(p, Plan)
        self.assertEqual(sorted(m.dst for m in p.mounts), sorted(["/dev", f"{T}/src", f"{T}/src/proj"]))
        dsts = [m.dst for m in p.mounts]
        self.assertLess(dsts.index(f"{T}/src"), dsts.index(f"{T}/src/proj"))

    def test_mount_through_symlink_plans_only_the_first_link(self):
        T = self.T
        os.symlink("missing", f"{T}/alias")
        self.assertEqual(untrusted(f"{T}/alias", "rw", USER, "-w"),
                         Mount(f"{T}/alias", "symlink", "missing", USER, "-w",
                               want="rw", host=f"{T}/alias"))
        with self.assertRaisesRegex(SystemExit, "not visible"):
            self.plan([untrusted(f"{T}/alias", "rw", USER, "-w")])
        with self.assertRaisesRegex(SystemExit, "does not exist"):
            self.plan([untrusted(f"{T}/alias/subdir", "rw", USER, "-w")])

    def test_link_already_visible_through_a_parent_bind(self):
        parent = M(self.T, "ro", layer=HOST)
        link = untrusted(f"{self.T}/lnk", "ro", USER, "-r")
        self.assertEqual(self.plan([parent, link]).mounts, [parent])

    def test_symlink_in_private_storage_is_planned_without_a_bind(self):
        parent = M(self.T, "rw", src=self.OWN, layer=BUILTIN)
        link = untrusted(f"{self.T}/lnk", "ro", USER, "-r")
        target = M(f"{self.T}/cfg", "ro", layer=HOST)
        p = plan([parent, target, link], [self.OWN], self.HD, self.HF, link_roots=[self.OWN])
        self.assertEqual(p.mounts, [parent, target])
        self.assertEqual(p.links, ((link, parent),))
        self.assertFalse(os.path.lexists(f"{self.OWN}/lnk"))

    def link(self, dst, text, want="ro", host=None, layer=USER):
        return Mount(dst, "symlink", text, layer, "-r" if want == "ro" else "-w",
                     want=want, host=host or dst)

    def links_in(self, p):
        return [m for m in p.mounts if m.kind == "symlink"]

    def test_bind_wins_over_a_link_at_the_same_path(self):
        T = self.T
        bind = M(f"{T}/src", "ro", layer=USER, origin="-r")
        p = self.plan([bind, self.link(f"{T}/src", "/nowhere", layer=HOST)])
        self.assertEqual(p.mounts, [bind])

    def test_link_shown_by_a_bind_is_dropped(self):
        T = self.T
        pe = M(f"{T}/pe", "ro", src=f"{T}/src", layer=USER)
        target = M(f"{T}/cfg", "ro", layer=HOST)
        link = self.link(f"{T}/pe/proj5", f"{T}/cfg", host=f"{T}/src/proj5")
        self.assertEqual(self.links_in(self.plan([pe, target, link])), [])

    def test_same_plan_whatever_the_request_order(self):
        T = self.T
        entries = [M(f"{T}/pe", "ro", src=f"{T}/src", layer=USER), M(f"{T}/cfg", "ro", layer=HOST),
                   self.link(f"{T}/pe/proj5", f"{T}/cfg", host=f"{T}/src/proj5"),
                   self.link(f"{T}/other", f"{T}/cfg/gh")]
        self.assertEqual(self.plan(entries).mounts, self.plan(entries[::-1]).mounts)

    def test_link_target_not_visible_is_an_error(self):
        T = self.T
        with self.assertRaises(SystemExit) as cm:
            self.plan([self.link(f"{T}/x", f"{T}/cfg")])
        msg = str(cm.exception.code)
        self.assertIn("not visible", msg)
        self.assertIn(f"{T}/x", msg)
        self.assertIn("owned by", msg)

    def test_dropped_link_still_checked(self):
        T = self.T
        proj = M(f"{T}/src/proj", "rw", layer=PROJECT_DIR, origin="-a")
        git = self.link(f"{T}/src/proj/.git", f"{T}/cfg")
        with self.assertRaisesRegex(SystemExit, "not visible"):
            self.plan([proj, git])

    def test_rw_link_into_read_only_target_is_an_error(self):
        T = self.T
        with self.assertRaises(SystemExit) as cm:
            self.plan([M(f"{T}/cfg", "ro", layer=HOST), self.link(f"{T}/x", f"{T}/cfg/gh", want="rw")])
        self.assertIn(f"-w {T}/cfg/gh", str(cm.exception.code))

    def test_ro_link_into_rw_target_warns(self):
        T = self.T
        p = self.plan([M(f"{T}/cfg", "rw", layer=HOST), self.link(f"{T}/x", f"{T}/cfg/gh")])
        self.assertIn(f"{T}/x", " ".join(p.warnings))
        self.assertEqual(len(self.links_in(p)), 1)

    def test_link_mode_comes_from_the_final_target_through_links(self):
        T = self.T
        os.makedirs(f"{T}/ro")
        os.symlink(f"{T}/cfg/gh", f"{T}/ro/a")
        binds = [M(f"{T}/ro", "ro", layer=HOST), M(f"{T}/cfg", "rw", layer=HOST)]
        p = self.plan(binds + [self.link(f"{T}/x", f"{T}/ro/a", want="rw")])
        self.assertEqual(p.warnings, [])
        p = self.plan(binds + [self.link(f"{T}/x", f"{T}/ro/a")])
        self.assertIn("writable", " ".join(p.warnings))

    def test_rw_link_whose_final_target_is_read_only_is_an_error(self):
        T = self.T
        os.makedirs(f"{T}/ro")
        os.symlink(f"{T}/ro", f"{T}/cfg/to-ro")
        binds = [M(f"{T}/ro", "ro", layer=HOST), M(f"{T}/cfg", "rw", layer=HOST)]
        with self.assertRaisesRegex(SystemExit, "read-only"):
            self.plan(binds + [self.link(f"{T}/x", f"{T}/cfg/to-ro", want="rw")])

    def test_link_through_a_link_to_something_unmounted_is_not_visible(self):
        T = self.T
        os.symlink(f"{T}/src/proj", f"{T}/cfg/out")
        with self.assertRaisesRegex(SystemExit, "not visible"):
            self.plan([M(f"{T}/cfg", "rw", layer=HOST), self.link(f"{T}/x", f"{T}/cfg/out")])

    def test_dangling_link_is_not_visible(self):
        T = self.T
        with self.assertRaisesRegex(SystemExit, "not visible"):
            self.plan([M(f"{T}/cfg", "rw", layer=HOST), self.link(f"{T}/x", f"{T}/cfg/gone")])

    def test_missing_user_source_in_owned_storage_is_not_created(self):
        T = self.T
        home = M(f"{T}/h", "rw", src=self.OWN, layer=BUILTIN, origin="built-in")
        p = self.plan([home, M(f"{T}/h/nothere", "ro", src=f"{self.OWN}/nothere", layer=USER, origin="-r")])
        self.assertEqual(p.mountpoints, ())
        self.assertIn("does not exist", " ".join(p.warnings))
        with self.assertRaisesRegex(SystemExit, "does not exist"):
            self.plan([home, M(f"{T}/h/nothere", "rw", src=f"{self.OWN}/nothere", layer=USER, origin="-w")])

    def test_link_with_mounts_beneath_it_is_an_error(self):
        T = self.T
        with self.assertRaisesRegex(SystemExit, "mounts beneath it"):
            self.plan([M(f"{T}/cfg", "ro", layer=HOST), self.link(f"{T}/x", f"{T}/cfg"),
                       M(f"{T}/x/y", "ro", src=f"{T}/cfg/gh", layer=USER)])

    def test_identical_links_in_one_layer_are_merged(self):
        T = self.T
        a = Mount(f"{T}/dots", "symlink", f"{T}/cfg", USER, "-r", want="ro", host=f"{T}/dots")
        b = Mount(f"{T}/dots", "symlink", f"{T}/cfg", USER, "-w", want="rw", host=f"{T}/dots")
        target = M(f"{T}/cfg", "rw", layer=HOST)
        links = [m for m in self.plan([target, a, b]).mounts if m.kind == "symlink"]
        self.assertEqual([(m.dst, m.want) for m in links], [(f"{T}/dots", "rw")])

    def test_same_path_same_layer_errors(self):
        T = self.T
        with self.assertRaises(SystemExit) as cm:
            self.plan([M(f"{T}/src", "rw", layer=USER, origin="-w"),
                       M(f"{T}/src", "ro", layer=USER, origin="-r")])
        self.assertIn("-w", str(cm.exception.code))
        self.assertIn("-r", str(cm.exception.code))

    def test_higher_layer_wins_same_path(self):
        T = self.T
        p = self.plan([M(f"{T}/src", "rw", layer=BUILTIN), M(f"{T}/src", "ro", layer=USER)])
        self.assertEqual([(m.dst, m.kind, m.layer) for m in p.mounts], [(f"{T}/src", "ro", USER)])

    def test_hide_applied_under_host_bind(self):
        T = self.T
        p = self.plan([M(f"{T}/src", "ro", layer=USER, origin="-r"),
                       M(f"{T}/src/client-x", "hide", layer=USER, origin="-x")])
        self.assertEqual([(m.dst, m.kind, m.src) for m in self.hidden(p)],
                         [(f"{T}/src/client-x", "ro", self.HD)])

    def test_hide_under_user_mount_replacing_a_builtin_one(self):
        # -r ~/.cache over the built-in per-arch ~/.cache: the hide must see the
        # user's (host) mount, not the built-in one it replaces.
        T = self.T
        os.makedirs(f"{T}/cache/foo")
        p = self.plan([M(f"{T}/cache", "rw", src=self.OWN, layer=BUILTIN),
                       M(f"{T}/cache", "ro", layer=USER, origin="-r"),
                       M(f"{T}/cache/foo", "hide", layer=USER, origin="-x")])
        self.assertEqual([m.dst for m in self.hidden(p)], [f"{T}/cache/foo"])
        self.assertEqual(p.warnings, [])

    def test_file_hide_uses_hidden_file(self):
        T = self.T
        p = self.plan([M(f"{T}/cfg", "ro", layer=USER),
                       M(f"{T}/cfg/gh/hosts.yml", "hide", layer=USER, origin="-x")])
        self.assertEqual([m.src for m in self.hidden(p)], [self.HF])

    def test_hide_not_visible_is_skipped(self):
        T = self.T
        base = M(f"{T}/src", "rw", src=self.OWN, layer=BUILTIN)
        p = self.plan([base, M(f"{T}/src/client-x", "hide", layer=USER, origin="-x")])
        self.assertEqual(self.hidden(p), [])
        self.assertEqual(len(p.warnings), 1)
        p = self.plan([base, M(f"{T}/src/client-x", "hide", layer=BUILTIN, origin="c.json")])
        self.assertEqual((self.hidden(p), p.warnings), ([], []))

    def test_hide_with_nothing_mounted_is_skipped_silently_from_config(self):
        p = self.plan([M(f"{self.T}/src/client-x", "hide", layer=BUILTIN, origin="c.json")])
        self.assertEqual((p.mounts, p.warnings), ([], []))

    def test_missing_hide_skipped(self):
        T = self.T
        ro = M(f"{T}/src", "ro", layer=USER)
        p = self.plan([ro, M(f"{T}/src/nope", "hide", layer=USER, origin="-x")])
        self.assertEqual((self.hidden(p), len(p.warnings)), ([], 1))
        p = self.plan([ro, M(f"{T}/src/nope", "hide", layer=HOST, origin="c.json")])
        self.assertEqual((self.hidden(p), p.warnings), ([], []))

    def test_cli_hide_through_a_symlink_hides_the_real_path(self):
        T = self.T
        ro = M(f"{T}/cfg", "ro", layer=USER)
        for layer, origin in ((USER, "-x"), (BUILTIN, "c.json")):
            with self.subTest(origin=origin):
                p = self.plan([ro, M(f"{T}/lnk/gh", "hide", layer=layer, origin=origin)])
                self.assertEqual([m.dst for m in self.hidden(p)], [f"{T}/cfg/gh"])

    def test_hide_is_mapped_through_a_bind_with_a_different_source(self):
        T = self.T
        p = self.plan([M(f"{T}/users", "ro", src=f"{T}/cfg", layer=USER),
                       M(f"{T}/cfg/gh", "hide", layer=BUILTIN, origin="c.json")])
        self.assertEqual([(m.dst, m.src) for m in self.hidden(p)], [(f"{T}/users/gh", self.HD)])

    def test_hide_on_a_symlink_hides_the_real_object_only(self):
        T = self.T
        p = self.plan([M(T, "ro", layer=USER), M(f"{T}/lnk", "hide", layer=BUILTIN, origin="c.json")])
        self.assertEqual([(m.dst, m.src) for m in self.hidden(p)], [(f"{T}/cfg", self.HD)])
        with self.assertRaises(SystemExit):
            self.plan([M(T, "ro", layer=USER), M(f"{T}/lnk", "hide", layer=BUILTIN, origin="c.json"),
                       M(f"{T}/cfg/gh", "ro", layer=PROJECT, origin="p.json")])

    def test_request_reaching_a_hide_through_a_root_link_is_refused(self):
        T = self.T
        with self.assertRaisesRegex(SystemExit, "hidden"):
            self.plan([M(f"{T}/alias", "ro", src=f"{T}/cfg/gh", layer=USER, origin="-r"),
                       M(f"{T}/cfg/gh", "hide", layer=HOST, origin="h.json")])

    def test_link_entry_at_or_below_a_hide_is_refused(self):
        T = self.T
        os.makedirs(f"{T}/sec")
        link = Mount(f"{T}/sec/x", "symlink", f"{T}/cfg", USER, "-r", want="ro", host=f"{T}/sec/x")
        with self.assertRaisesRegex(SystemExit, "hidden"):
            self.plan([M(f"{T}/cfg", "ro", layer=HOST), link,
                       M(f"{T}/sec", "hide", layer=BUILTIN, origin="c.json")])

    def test_project_dir_never_overrides_a_hide(self):
        T = self.T
        for dst in (f"{T}/cfg/gh", f"{T}/cfg/gh/x"):
            os.makedirs(dst, exist_ok=True)
            with self.subTest(dst=dst), self.assertRaisesRegex(SystemExit, "hidden"):
                self.plan([M(dst, "rw", layer=PROJECT_DIR, origin="-a"),
                           M(f"{T}/cfg/gh", "hide", layer=BUILTIN, origin="c.json")])

    def test_project_dir_above_a_hide_applies_the_hide(self):
        T = self.T
        p = self.plan([M(f"{T}/cfg", "rw", layer=PROJECT_DIR, origin="-a"),
                       M(f"{T}/cfg/gh", "hide", layer=BUILTIN, origin="c.json")])
        self.assertEqual([m.dst for m in self.hidden(p)], [f"{T}/cfg/gh"])

    def test_mount_inside_applied_lower_hide_errors(self):
        T = self.T
        with self.assertRaises(SystemExit) as cm:
            self.plan([M(f"{T}/cfg", "ro", layer=USER),
                       M(f"{T}/cfg/gh", "hide", layer=BUILTIN, origin="c.json"),
                       M(f"{T}/cfg/gh/hosts.yml", "ro", layer=PROJECT, origin="p.json")])
        self.assertIn(f"{T}/cfg/gh", str(cm.exception.code))
        self.assertIn("p.json", str(cm.exception.code))

    def test_mount_at_hide_path_overrides_it(self):
        T = self.T
        p = self.plan([M(f"{T}/cfg", "ro", layer=USER),
                       M(f"{T}/cfg/gh", "hide", layer=BUILTIN, origin="c.json"),
                       M(f"{T}/cfg/gh", "ro", layer=PROJECT, origin="p.json")])
        self.assertEqual(self.hidden(p), [])
        self.assertIn(M(f"{T}/cfg/gh", "ro", layer=PROJECT, origin="p.json"), p.mounts)

    def test_missing_rw_errors_missing_ro_warns_optional_silent(self):
        T = self.T
        with self.assertRaises(SystemExit) as cm:
            self.plan([M(f"{T}/nope", "rw", layer=USER, origin="-w")])
        self.assertIn("does not exist", str(cm.exception.code))
        p = self.plan([M(f"{T}/nope", "ro", layer=USER, origin="-r")])
        self.assertEqual(p.mounts, [])
        self.assertIn("does not exist; skipping it", p.warnings[0])
        p = self.plan([M(f"{T}/nope", "ro", layer=SANDBOX, optional=True)])
        self.assertEqual((p.mounts, p.warnings), ([], []))

    def test_missing_source_under_own_root_is_kept_not_created(self):
        p = self.plan([M("/sbx/x", "ro", src=f"{self.OWN}/passwd", layer=SANDBOX)])
        self.assertEqual((p.mountpoints, p.warnings, len(p.mounts)), ((), [], 1))

    def test_skill_under_a_host_bind_is_skipped_with_a_warning(self):
        T = self.T
        p = self.plan([M(f"{T}/cfg", "ro", layer=USER),
                       M(f"{T}/cfg/skills/agent-box", "ro", src=self.OWN, layer=SKILL)])
        self.assertEqual([m.dst for m in p.mounts], [f"{T}/cfg"])
        self.assertIn(f"{T}/cfg/skills/agent-box", p.warnings[0])
        self.assertFalse(os.path.lexists(f"{T}/cfg/skills"))

    def test_user_mountpoint_in_host_tree_errors(self):
        T = self.T
        with self.assertRaises(SystemExit) as cm:
            self.plan([M(f"{T}/src", "ro", layer=USER, origin="-r"),
                       M(f"{T}/src/new", "ro", src=f"{T}/cfg", layer=PROJECT, origin="p.json")])
        self.assertIn("create it or mount something narrower", str(cm.exception.code))
        self.assertFalse(os.path.lexists(f"{T}/src/new"))

    def test_mountpoint_in_owned_storage_is_listed(self):
        T = self.T
        home = M("/sbx/home", "rw", src=self.OWN, layer=BUILTIN)
        proj = M("/sbx/home/p", "rw", src=f"{T}/src/proj", layer=PROJECT_DIR)
        p = self.plan([home, proj])
        self.assertEqual((p.mountpoints, len(p.mounts)), (((proj, home),), 2))

    def test_builtin_and_skill_mountpoints_are_not_listed(self):
        home = M("/sbx/home", "rw", src=self.OWN, layer=BUILTIN)
        skill = M("/sbx/home/.c/skills/agent-box", "ro", src=self.HD, layer=SKILL)
        self.assertEqual(self.plan([home, skill]).mountpoints, ())


class Tree(unittest.TestCase):
    def test_tree_indents_under_ancestor_entries(self):
        src = os.path.realpath(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, src, ignore_errors=True)
        home = Mount("/h", "rw", "/h/.agent-box/home", BUILTIN, "built-in")
        p = Plan(mounts=[
            Mount("/h", "rw", "/h/.agent-box/home", BUILTIN, "built-in"),
            Mount("/h/src", "ro", "/h/src", USER, "-r"),
            Mount("/h/src/x/y", "ro", "/h/.agent-box/hidden-dir", USER, "-x", hidden=True),
            Mount("/proc", "proc", None, SANDBOX, "bwrap"),
            Mount("/usr", "ro", "/usr", SANDBOX, "bwrap"),
        ], warnings=[], mountpoints=((Mount("/h/new/x", "ro", src, USER, "-r"), home),
                                     (Mount("/h/new/z", "ro", src, USER, "-r"), home)))
        out = io.StringIO()
        print_tree(p, "/h", out)
        rows = [re.split(r"\s{2,}", line.strip()) for line in out.getvalue().splitlines()]
        lines = out.getvalue().splitlines()
        self.assertEqual(rows[0], ["/h", "rw", "~/.agent-box/home", "built-in"])
        self.assertTrue(lines[1].startswith("  src "))
        self.assertEqual([c.strip() for c in rows[1]], ["src", "ro", "user"])
        self.assertTrue(lines[2].startswith("    x/y "))
        self.assertIn("hide (dir)", lines[2])
        self.assertNotIn("hidden-dir", lines[2])
        self.assertEqual([c.strip() for c in rows[3]], ["/proc", "proc", "sandbox"])
        self.assertEqual([c.strip() for c in rows[4]], ["/usr", "ro", "sandbox"])
        self.assertEqual([ln.split() for ln in lines[-3:]],
                         [["create:", "~/new", "(0500)"], ["create:", "~/new/x", "(0500)"],
                          ["create:", "~/new/z", "(0500)"]])


class TreeLinks(unittest.TestCase):
    def test_print_mounts_link_text_is_repr(self):
        p = Plan(mounts=[Mount("/alias", "symlink", "-x y\nz", USER, "-r")], warnings=[])
        out = io.StringIO()
        print_tree(p, "/h", out)
        self.assertIn(repr("-x y\nz"), out.getvalue())
        self.assertEqual(len(out.getvalue().splitlines()), 1)


if __name__ == "__main__":
    unittest.main()
