# Remove Hides Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Remove hides, refuse read-only mounts inside read-write ones, and simplify the mount planner and `config` command.

**Architecture:** `configure.check_config` refuses symlinked and blocked host paths, then `mounts.plan` picks the winner for each sandbox path, checks its source, refuses read-only inside read-write, and lists mountpoints to create. One helper, `paths.at_or_inside`, answers every "is this host path at or under that one" question.

**Tech Stack:** Python 3.9+ standard library, `unittest`, ruff 0.17.7, bubblewrap.

**Spec:** `docs/superpowers/specs/2026-12-21-remove-hides-design.md`

## Global Constraints

- Branch `remove-hides`, off `origin/main`. Commits are authored by `caidejager <chris.ai.dejager@gmail.com>` and end with `Co-Authored-By: Claude Opus 5.6 <noreply@anthropic.com>`.
- Standard library only at runtime; code must import on Python 3.9.
- Source comments say what the code does. Reasons go in `CLAUDE.md`, which is revised last.
- No file in `agtbox/sandboxes/`, `agtbox/harnesses/`, `agtbox/locking.py`, `agtbox/install.py` or `agtbox/releases.py` changes.
- No migration code. A `hide` key, even empty, is refused as an unknown key.
- Errors go to stderr as `Error: …` with exit 1. Several problems of one kind are listed together, except symlinks, which are reported one at a time.
- The full check, used at the end of every task (the parts run in parallel):

```bash
for t in test/test_*.py; do m=$(basename "$t" .py); python3 -m unittest "test.$m" >"/tmp/agtbox-$m.log" 2>&1 || echo "FAIL $m" & done; uvx ruff@0.17.7 check .; wait
```

  Expected: ruff says `All checks passed!` and no `FAIL` line appears.

## Review Focus

Inputs the spec implies that are most likely to bite, each with a test in the task named:

- The project is the Agent Box repo itself, so the skill's source is inside a read-write mount: the launch must still work (Task 4).
- A blocked folder doesn't exist yet, e.g. `-r ~/.local` with no `~/.local/share`: still refused (Task 2).
- `$HOME` goes through a symlink, and the source is given by its real path: `~/.config` is still blocked (Task 2).
- A config written before this change has an empty `hide` list: `config` and a launch both refuse it, naming the file and the key (Task 1).
- A missing read-only source replaces a read-write mount whose source exists: neither is mounted (Task 3).

---

### Task 1: Remove hides and extend the built-in blocks

**Files:**
- Modify: `config.json`, `agtbox/mounts.py`, `agtbox/configure.py`, `agtbox/config.py`, `agtbox/core.py`, `agtbox/cli.py`
- Test: `test/test_mounts.py`, `test/test_configure.py`, `test/test_config.py`, `test/test_core.py`, `test/test_cli.py`, `test/test_agtbox.py`

**Interfaces:**
- Produces: `mounts.plan(entries, own_roots) -> Plan`; `configure.requested(ns) -> (rw, ro, home)`; `config.SKELETON == {"home": "", "block": [], "mounts": {"rw": [], "ro": []}, "env": []}`; `Mount` without `hidden`; `ConfigFile` without `hide`.

- [ ] **Step 1: Write the failing tests**

In `test_config.py`, `test_skeleton_shape` expects the `SKELETON` above, `'{"mounts":{"hide":[]}}'` joins the refused texts, and `test_builtin_config_is_valid_and_has_spec_entries` replaces its hide loop with:

```python
        for b in ["/h/.config", "/h/.local/share", "/h/Library",
                  "/h/Library/Application Support", "/h/snap"]:
            self.assertIn(b, c.block)
        self.assertFalse([b for b in c.block if "hidden-" in b])
```

In `test_agtbox.py` (`ConfigLayers`):

```python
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
        for d in (".config/gh", ".local/share/fonts", "snap/tool",
                  "Library/Application Support/Tool"):
            (self.home / d).mkdir(parents=True)
        for d in (".config", ".local", ".local/share", "snap", "Library",
                  "Library/Application Support"):
            with self.subTest(refused=d):
                self.configure(ro=[self.home / d])
                rc, argv, err = self.launch("claude", "-s", "bwrap")
                self.assertEqual((rc, argv), (1, []), err)
                self.assertIn("refusing to mount", err)
        for d in (".config/gh", ".local/share/fonts", "snap/tool",
                  "Library/Application Support/Tool"):
            with self.subTest(allowed=d):
                self.configure(ro=[self.home / d])
                rc, argv, err = self.launch("claude", "-s", "bwrap")
                self.assertEqual(rc, 0, err)
                self.assertBind(argv, "--ro-bind", self.home / d, self.home / d)
```

In `test_cli.py`, `config -x PATH` exits 2.

- [ ] **Step 2: Run them and check they fail**

Run: `python3 -m unittest test.test_config test.test_cli test.test_agtbox.ConfigLayers`
Expected: failures in the new and changed tests only.

- [ ] **Step 3: Remove hides from the code**

- `config.json`: drop `mounts.hide` and the two `hidden-*` blocks; add the five blocks from Step 1, written with `~`.
- `config.py`: drop `hide` from `SKELETON`, `ConfigFile` and `parse`.
- `core.py`: delete `HIDDEN_DIR`, `HIDDEN_FILE`, `ensure_placeholders` and the unused `stat` import.
- `mounts.py`: delete `_resolve_hides`, `_hide_path`, `_nothing_inside_hides` and `Mount.hidden`; drop the hide cases in `_same_layer_dupes`, `_highest_per_path`, `_replaces_lower`, `_missing_winning_sources`, `_missing_mountpoints` and `print_tree`, and the two placeholder parameters.
- `configure.py`: drop hides from `layer_entries`, `check_config`, `requested` and `run_config`.
- `cli.py`: drop `-x`, the `ensure_placeholders` call and the placeholder arguments.

- [ ] **Step 4: Update the old tests**

Delete every test whose subject is a hide or a placeholder. Drop `hide=` from the `files()` and `configure()` test helpers, and the hide values from tests that only pass through them. Keep `test_override_recorded_and_printed` and `test_tree_indents_under_ancestor_entries`, using an ordinary `ro` mount where they used a hide; the first now expects `project  [overrides host ro]`.

- [ ] **Step 5: Run the full check**

Also run `grep -rniE 'hid(e|den)|placeholder' agtbox config.json`. Expected: only the unrelated "placeholder" wording in `core.arch_names` and `releases.py`.

- [ ] **Step 6: Commit** as `refactor: remove hides; block folders that mix in credentials`

---

### Task 2: One host-path comparison for blocks

**Files:**
- Modify: `agtbox/paths.py`, `agtbox/mounts.py`
- Test: `test/test_paths.py`, `test/test_mounts.py`

**Interfaces:**
- Produces: `paths.at_or_inside(path: str, parent: str) -> bool`, for host paths only. `mounts.is_within` stays, for sandbox paths.

- [ ] **Step 1: Write the failing tests**

In `test_paths.py`:

```python
class AtOrInside(PathsTest):
    def test_same_inside_and_outside(self):
        (self.tmp / "a/b").mkdir(parents=True)
        (self.tmp / "ab").mkdir()
        a = str(self.tmp / "a")
        self.assertTrue(paths.at_or_inside(a, a))
        self.assertTrue(paths.at_or_inside(f"{a}/b", a))
        self.assertTrue(paths.at_or_inside(a, "/"))
        self.assertFalse(paths.at_or_inside(a, f"{a}/b"))
        self.assertFalse(paths.at_or_inside(str(self.tmp / "ab"), a))

    def test_paths_that_do_not_exist_compare_by_name(self):
        gone = str(self.tmp / "gone")
        self.assertTrue(paths.at_or_inside(gone, gone))
        self.assertTrue(paths.at_or_inside(f"{gone}/x", gone))
        self.assertFalse(paths.at_or_inside(gone, f"{gone}/x"))

    def test_symlinks_are_resolved_on_both_sides(self):
        (self.tmp / "real/x").mkdir(parents=True)
        (self.tmp / "link").symlink_to(self.tmp / "real")
        self.assertTrue(paths.at_or_inside(str(self.tmp / "link/x"), str(self.tmp / "real")))
        self.assertTrue(paths.at_or_inside(str(self.tmp / "real/x"), str(self.tmp / "link")))

    def test_two_names_for_one_directory_match(self):
        # What a case-insensitive filesystem reports for ~/library and ~/Library.
        for d in ("Library", "library"):
            (self.tmp / d / "x").mkdir(parents=True)
        real = os.path.samefile
        with mock.patch.object(paths.os.path, "samefile",
                               side_effect=lambda a, b: real(a, b) or a.lower() == b.lower()):
            self.assertTrue(paths.at_or_inside(str(self.tmp / "library/x"),
                                               str(self.tmp / "Library")))
```

In `test_mounts.py` (`Blocks`), replacing `test_block_ignores_case_and_unicode_form_on_macos`:

```python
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
```

- [ ] **Step 2: Run them and check they fail**

Run: `python3 -m unittest test.test_paths test.test_mounts`
Expected: `AttributeError: … 'at_or_inside'`. The two new block tests already pass; they pin behaviour across the change.

- [ ] **Step 3: Implement `at_or_inside` in `paths.py`**

Resolve both with `os.path.realpath`. Starting at `path` and going up to `/`, return True when the current path equals `parent` by name or `os.path.samefile` says so. An `OSError` from `samefile` counts as "not the same".

- [ ] **Step 4: Use it in `mounts.py`**

`_refuses(block, path)` becomes `at_or_inside(block.path, path)`, or, for a `/*` block, `at_or_inside(path, block.path)`. Delete `rel_under`, `_key`, `CASE_INSENSITIVE` and the unused imports.

- [ ] **Step 5: Run the full check, then commit** as `refactor: compare host paths with one samefile-based helper`

---

### Task 3: Pick winners first, then check sources

**Files:**
- Modify: `agtbox/mounts.py`
- Test: `test/test_mounts.py`

**Interfaces:**
- Produces: `_check_sources(entries, own_roots, warnings) -> list`, called in `plan()` right after `_highest_per_path`.

- [ ] **Step 1: Change the tests**

`test_missing_ro_over_a_lower_entry_is_refused` becomes:

```python
    def test_missing_ro_over_a_lower_rw_mounts_neither(self):
        T = self.T
        p = self.plan([M("/x", "rw", src=f"{T}/src/proj", layer=HOST, origin="c.json"),
                       M("/x", "ro", src=f"{T}/gone", layer=PROJECT, origin="p.json")])
        self.assertEqual(p.mounts, [])
        self.assertEqual(p.warnings,
                         [f"{T}/gone (p.json, project layer) does not exist; skipping it"])
```

`test_missing_ro_over_a_lower_entry_whose_src_is_missing_too_is_dropped` now expects one warning, not two: only the winner is checked. The other missing-source tests stay as they are, including `test_missing_rw_src_overridden_by_a_higher_layer_is_fine` and `test_missing_rw_src_that_wins_is_refused`.

- [ ] **Step 2: Run them and check they fail**

Run: `python3 -m unittest test.test_mounts`
Expected: exactly those two tests fail.

- [ ] **Step 3: Implement `_check_sources`**

For each entry whose source is missing (`_missing` is unchanged): `optional` is dropped silently, `rw` is an error, and `ro` is dropped with the warning above. Report all errors together. Delete `_missing_sources`, `_replaces_lower` and `_missing_winning_sources`.

- [ ] **Step 4: Run the full check, then commit** as `refactor(mounts): resolve overrides before checking sources`

---

### Task 4: Refuse read-only inside read-write

**Files:**
- Modify: `agtbox/mounts.py`
- Test: `test/test_mounts.py`, `test/test_agtbox.py`

**Interfaces:**
- Consumes: `paths.at_or_inside` (Task 2), `_check_sources` (Task 3).
- Produces: `_no_ro_inside_rw(entries) -> None`, called in `plan()` right after `_check_sources`.

- [ ] **Step 1: Write the failing tests** in `test_mounts.py` (`Planner`)

```python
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
```

In `test_agtbox.py` (`ConfigLayers`):

```python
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
```

- [ ] **Step 2: Run them and check they fail**

Run: `python3 -m unittest test.test_mounts test.test_agtbox.ConfigLayers`
Expected: only the three "refused" tests fail.

- [ ] **Step 3: Implement `_no_ro_inside_rw`**

Compare each `ro` entry from the `HOST` or `PROJECT` layer with every `rw` entry of any layer, using `at_or_inside(ro.src, rw.src)`. Report all errors together, in this form:
`<ro.src> (<_who(ro)>) is read-only but inside <rw.src>, mounted read-write (<_who(rw)>)`

- [ ] **Step 4: Run the full check, then commit** as `fix(mounts): refuse a read-only mount inside a read-write one`

---

### Task 5: One path walker and one config writer

**Files:**
- Modify: `agtbox/paths.py`, `agtbox/configure.py`, `agtbox/config.py`
- Test: `test/test_paths.py`, `test/test_configure.py`, `test/test_config.py`, `test/test_core.py`

**Interfaces:**
- Consumes: `paths.walk(root, rel, what="", create=False, mode=0o777) -> bool` and `core.replace_file(directory, name, text, mode=0o644)`, both existing.
- Produces: nothing new. `paths.first_symlink` and `config.write_new` are gone.

- [ ] **Step 1: Change the tests**

- `test_paths.py`: turn the `FirstSymlink` cases into calls of `paths.walk("/", path)`: a plain path returns True; a missing component returns False; a symlink in the middle or at the end is refused, naming the link; a path under a file is refused with `is not a directory`.
- `test_configure.py`: `test_every_problem_listed` becomes `test_first_symlink_is_reported`, expecting one `Error: `. The other messages keep their wording, e.g. `Error: <src> (mounted at ~/data, p.json) contains a symlink: <link>`.
- `test_config.py`: delete `test_write_new_is_exclusive_and_0600`. Move `test_concurrent_creation_never_reads_a_partial_file` onto `core.replace_file(dir, name, to_text(SKELETON), 0o600)`, also asserting mode 0600 and that no temp files remain.

- [ ] **Step 2: Run them and check they fail**

Run: `python3 -m unittest test.test_paths test.test_configure test.test_config`
Expected: `test_first_symlink_is_reported` fails (two errors, not one). The others pin existing helpers.

- [ ] **Step 3: Implement**

`check_config` calls `paths.walk("/", path, f"{what}, {origin}")` for the home and each host or project source; delete `first_symlink`. `run_config` writes both files with `core.replace_file(…, 0o600)`, and the host skeleton only if `os.path.lexists(host.path)` is false right before the write; delete `write_new` and the "created by another command meanwhile" error.

- [ ] **Step 4: Run the full check, then commit** as `refactor: one path walker, one config writer`

---

### Task 6: Split `run_config` and merge duplicates

**Files:**
- Modify: `agtbox/core.py`, `agtbox/config.py`, `agtbox/mounts.py`, `agtbox/configure.py`, `agtbox/cli.py`, `agtbox/home.py`
- Test: `test/test_core.py`, `test/test_home.py`, `test/test_configure.py`, `test/test_agtbox.py`

**Interfaces:**
- Produces, in `core.py`:
  - `tilde(path: str, home_dir: str) -> str`: `~` or `~/…` for a path at or under `home_dir`, else unchanged
  - `expand_tilde(path: str, home_dir: str) -> str`: the reverse, else unchanged
  - `refuse(errors: list) -> None`: exits with one `Error: …` line per item; does nothing for an empty list
- Produces, in `configure.py`:
  - `Change`, a dataclass: `pfile: str`, `exists: bool`, `data: dict`, `old_home: Optional[str]`, `rw: list`, `ro: list`
  - `resolve_change(ns, project_dir, builtin, host) -> Change`: reads and edits the data, and writes nothing
  - `print_change(change, host, out) -> None`
  - `write_change(change, host) -> None`
  - `plan_for(files, home, sandbox, project_dir, skills_dir) -> Plan`: the plan only, no entries
  - `install_plan(home, sandbox) -> Plan`: from `home.mount_entries() + sandbox.mount_entries()`
- Produces: `Home.prepare(self)`, without `skills_dir`.

- [ ] **Step 1: Write the failing tests**

```python
# test_core.py
    def test_tilde_and_expand_tilde(self):
        for full, short in (("/h", "~"), ("/h/a b", "~/a b"), ("/hx", "/hx"), ("/", "/")):
            self.assertEqual(_canon_core.tilde(full, "/h"), short)
            self.assertEqual(_canon_core.expand_tilde(short, "/h"), full)

    def test_refuse_lists_every_error(self):
        _canon_core.refuse([])
        with self.assertRaises(SystemExit) as cm:
            _canon_core.refuse(["a", "b"])
        self.assertEqual(cm.exception.code, "Error: a\nError: b")
```

In `test_home.py`, `prepare()` takes no argument and doesn't create `.claude`; delete `test_symlinked_dir_above_skill_mountpoint`. In `test_agtbox.py`, a first `claude` launch still creates `<root>/.claude/skills/agent-box` with mode 0500, and a planted `<root>/.claude` symlink is still refused with nothing created behind it (extend `test_symlink_planted_in_home_mountpoint_refused` if it doesn't cover this).

- [ ] **Step 2: Run them and check they fail**

Run: `python3 -m unittest test.test_core test.test_home test.test_agtbox`
Expected: the new `core` tests, the `prepare` test and the 0500 check fail.

- [ ] **Step 3: Merge the helpers**

Replace `mounts._tilde`, `configure.tilde`, `configure._expand`, the `~` handling in `config._expand`, both `_fail(errors)` functions and `check_blocks`' own error printing. `config._fail(path, msg)` is a different helper and stays.

- [ ] **Step 4: Split `run_config` and share the install plan**

`run_config` is left with: resolve the change, validate and plan it, print, confirm, write. Its output, prompts and exit codes don't change. `_launch` and `_update` both call `configure.install_plan`; `cli._install_plan` goes. `cli._plan` returns `(home, plan)`.

- [ ] **Step 5: Run the full check, then commit** as `refactor: split run_config, merge duplicate helpers`

---

### Task 7: Docs, a real launch, and the PR

**Files:**
- Modify: `README.md`, `skills/agent-box/SKILL.md`, `TODO.md`, `CLAUDE.md` (last)

- [ ] **Step 1: README**

Remove `-x`, the Hides section, every `hide` key in the examples and the `hidden-*` files. Update the block table with the five new entries and why, and say that naming a path inside one is allowed. Describe host-path matching without the case and Unicode detail. Add the read-only-inside-read-write rule with its reason (renaming a parent folder) and the `/data/ref` example. Replace the missing-source rule with the new one. Say that a config with a `hide` key is refused until the key is deleted.

- [ ] **Step 2: The skill and TODO**

Delete the hidden-path bullet from `SKILL.md`. In `TODO.md` item 4, replace the claim about hides: the real home's socket directories are only visible if the user mounts them, and `~/.config` and `~/.local/share` are blocked as a whole.

- [ ] **Step 3: Check with real bwrap**

In the scratchpad, with a throwaway `HOME`, use `mounts.plan` and `Bwrap.base_args` to run `/bin/sh` with a read-write project inside a read-only parent. Expected: writing in the project works, and writing in the parent fails with `Read-only file system`. Then `agtbox.py config -y -r <project>/vendor` must exit 1 with `is read-only but inside`. No toolchain is downloaded.

- [ ] **Step 4: CLAUDE.md**

Rewrite the parts on hides, placeholders, planner order, path matching, config writing and `Home.prepare` to match the code. Add the reasons from the spec: why hides went, the rename loophole, why winners are picked before sources are checked, and why symlink errors come one at a time. Add why the runtime has no dependencies: the launcher runs unsandboxed with the user's privileges, so a dependency would be trusted code and add supply-chain risk; development-only tools such as ruff are fine.

- [ ] **Step 5: Final check**

Run the full check, then `grep -rniE '\bhid(e|es|den)\b|first_symlink|write_new|rel_under' README.md CLAUDE.md TODO.md skills agtbox test config.json`. Every remaining hit must be about something else, or explain the removal.

- [ ] **Step 6: Commit** as `docs: hides removed, new mount rules`

- [ ] **Step 7: Review, push and open the PR**

After the whole-branch review and its fixes, push `remove-hides` and open a PR to `main`. The description lists the behaviour changes: no hides, the new blocks, the read-only rule, the missing read-only change, and the `hide` key to delete from existing configs. Don't merge it. Then delete the `pending-stdlib-rationale` memory and its index line.
