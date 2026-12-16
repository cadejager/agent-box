# Mount ordering, hide, block and JSON config layers — Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** One planner builds every sandbox mount from layered JSON config + CLI flags, sorted parent-before-child, with `-x` hides, a block list, and `--print-mounts`.

**Architecture:** `agtbox/config.py` loads/validates the three JSON files (built-in `config.json` in the repo, `~/.agent-box/config.json`, `~/.agent-box/config/<dir>_<hash>.json`) and resolves the home (pass 1). `agtbox/mounts.py` holds the `Mount` entry type, block checks, the pure-ish planner (rules 0–6) and the tree printer (pass 2). Sandboxes only supply their sandbox-layer entries and render one `Mount` to argv; `cli.main` wires it together and carries the finished lists on `RunContext`.

**Tech Stack:** Python 3.9 stdlib (`json`, `os`, `dataclasses`), `unittest`.

**Spec:** `docs/superpowers/specs/2026-12-12-mount-ordering-hide-design.md` — read it first; this plan does not repeat its rationale.

## Global Constraints

- Python 3.9 floor, stdlib only. No YAML/TOML: config is strict JSON.
- Branch `mount-ordering-hide`, stacked on `agent-box-home` (PR #54); the PR targets `agent-box-home`.
- Commits authored as `caidejager` (already configured), message ends with `Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>`.
- Test command: `python3 -m unittest discover -s test` — the whole suite must pass at the end of every task.
- Config paths: absolute, `~`, or `~/…` (expands to `core.HOME`); anything else → error.
- `block` is top-level; `mounts` holds `rw`, `ro`, `hide`. Allowed top-level keys: `home`, `block`, `mounts`. Unknown key / wrong type / invalid JSON → exit 1 naming the file (and key).
- Error messages start `Error: `; warnings start `Agent Box: warning: `; both to stderr; errors exit 1 before anything is created or any sandbox runs.
- Placeholders: `~/.agent-box/hidden-dir` (empty dir) and `~/.agent-box/hidden-file` (empty file), mode 0000.
- Missing mount source: `rw` → error; `ro` → warning + skip; optional (bwrap `-try`) → silent skip.

## Review Focus

- A launch from `$HOME` with no `-a`, under either sandbox, must exit 1 with `refusing to mount` before the home or any skeleton is created (Task 6 test).
- `-a` given as a symlink pointing at `$HOME`, and a `$HOME` that is itself a symlink, must still be refused (Task 2 test).
- `-r ~/src -w ~/src/proj` and `-w ~/src/proj -r ~/src` must give identical bwrap argv with the proj bind after the src bind (Task 6 test).
- An invalid project config JSON must exit 1 naming the file before any dir is created (Task 6 test).
- Two launches creating the same skeleton at once must not crash: skeleton write uses `O_EXCL` and treats `FileExistsError` as success (Task 1 test).

---

## File Structure

| File | Responsibility |
|---|---|
| `config.json` (new, repo root) | built-in layer: default home, blocks, default hides |
| `agtbox/config.py` (new) | read/validate/expand one file; skeleton creation; load the three layers; resolve home |
| `agtbox/mounts.py` (new) | `Mount`, layer constants, `Block`, block checks, `plan()`, `print_tree()` |
| `agtbox/core.py` | placeholders constants + `ensure_placeholders()`; `skill_mount` returns a `Mount`; drop `Bind`, `normalize_paths` |
| `agtbox/home.py` | `Home.mount_entries()` replaces `Home.arch_binds()` |
| `agtbox/context.py` | `RunContext.mounts`, `RunContext.install_mounts` replace `arch_binds`/`skill`/`volumes`/`ro_volumes` |
| `agtbox/sandboxes/base.py` | abstract `mount_entries()` + `fmt_mount()`; `mount_args()`; drop `arch_args`/`bind_args`/`fmt_bind` |
| `agtbox/sandboxes/bwrap.py`, `podman.py` | sandbox-layer entries, renderers; argv from `ctx.mounts`/`ctx.install_mounts`; bwrap drops `/udsl` `/opt` `/cpe` `/uenv` |
| `agtbox/cli.py` | `-x`, `--print-mounts`, two-pass flow |
| `test/test_config.py`, `test/test_mounts.py` (new); `test/test_sandboxes.py`, `test/test_core.py`, `test/test_home.py`, `test/test_agtbox.py`, `test/test_cli.py` | tests |
| `README.md`, `CLAUDE.md`, `TODO.md` | docs |

---

### Task 1: Config files (`agtbox/config.py`, `config.json`)

**Files:**
- Create: `config.json`, `agtbox/config.py`, `test/test_config.py`

**Interfaces:**
- Produces:
  - `SKELETON: dict` = `{"home": "", "block": [], "mounts": {"rw": [], "ro": [], "hide": []}}`
  - `BUILTIN_PATH: str` = repo-root `config.json` (derived from `__file__`, like `core.SKILL_SRC`)
  - `@dataclass ConfigFile: path: str; home: Optional[str]; block: list[str]; rw: list[str]; ro: list[str]; hide: list[str]` — all paths already `~`-expanded; `home` is `None` when `""`/absent; `block` entries keep a trailing `/*`.
  - `parse(text: str, path: str, home_dir: str) -> ConfigFile` — raises `SystemExit("Error: <path>: …")` on invalid JSON, unknown key, wrong type, relative path, or a `*` that isn't a trailing `/*`.
  - `load(path: str, home_dir: str, create: bool) -> ConfigFile` — missing file: write `SKELETON` (`json.dumps(…, indent=2) + "\n"`, mode 0600, `O_CREAT|O_EXCL|O_NOFOLLOW`; `FileExistsError` → read the other launch's file) when `create`, else return an empty `ConfigFile`.
  - `project_path(app_dir: str, agent_box: str) -> str` = `f"{agent_box}/config/{core.path_id(app_dir, '_')}.json"` (`app_dir` already realpath'd)
  - `load_layers(app_dir: str, home_dir: str, agent_box: str, create: bool) -> tuple[ConfigFile, ConfigFile, ConfigFile]` — (built-in, host, project). Built-in missing/unreadable → `SystemExit`. When `create`, the `config/` dir is made with `home.ensure_private_tree(agent_box, ["config"])`.
  - `resolve_home(files: Sequence[ConfigFile], cli_home: Optional[str]) -> str` — pass 1: `cli_home` if given, else the last file (highest layer) with a `home`; returns `os.path.realpath` of it.

- [ ] **Step 1: Write `config.json`** with `"home": "~/.agent-box/home"`; `"block"`: `~`, `~/.agent-box`, `~/.agent-box/config.json`, `~/.agent-box/config/*`, `~/.agent-box/hidden-dir`, `~/.agent-box/hidden-file`, `/run/*`, `/var/run/*`, `/proc/*`, `/System`, `/Library`, `/Applications`, `/Volumes`; `"mounts": {"rw": [], "ro": [], "hide": [...]}` with exactly the spec's built-in hide list (keys and logins, OS credential stores, browser profiles, container state and sockets — copy the four bullet groups verbatim from the spec's "Built-in `hide` list").

- [ ] **Step 2: Write failing tests** in `test/test_config.py` (use `tempfile` dirs; `home_dir="/h"` for parse tests):

```python
def test_skeleton_round_trips_to_empty(self):
    c = parse(json.dumps(SKELETON), "f.json", "/h")
    self.assertEqual((c.home, c.block, c.rw, c.ro, c.hide), (None, [], [], [], []))
def test_tilde_expands_and_star_kept(self):
    c = parse('{"home":"~/b","block":["~","~/x/*"],"mounts":{"ro":["/uenv"]}}', "f", "/h")
    self.assertEqual((c.home, c.block, c.ro), ("/h/b", ["/h", "/h/x/*"], ["/uenv"]))
def test_errors(self):  # each → SystemExit whose text contains "f.json"
    for text in ['{', '{"hom":""}', '{"mounts":{"block":[]}}', '{"mounts":{"rw":"x"}}',
                 '{"mounts":{"ro":["rel/path"]}}', '{"block":["/a*b"]}', '{"block":["/a/*/b"]}',
                 '{"home":3}', '[]']:
        with self.assertRaises(SystemExit) as cm: parse(text, "f.json", "/h")
        self.assertIn("f.json", str(cm.exception.code))
def test_load_creates_skeleton_0600_only_when_asked(self): ...  # create=False → no file; create=True → file == SKELETON json, mode 0o600
def test_load_existing_file_raced_in_is_read(self): ...  # patch os.open to raise FileExistsError after writing a file with "home":"/z" → returns home "/z"
def test_builtin_config_is_valid_and_has_spec_entries(self):
    c = load(BUILTIN_PATH, "/h", create=False)
    self.assertEqual(c.home, "/h/.agent-box/home")
    for b in ["/h", "/h/.agent-box/config/*", "/run/*", "/proc/*"]: self.assertIn(b, c.block)
    for h in ["/h/.ssh", "/h/.config/gh", "/h/.config/google-chrome", "/h/.mozilla"]: self.assertIn(h, c.hide)
    self.assertEqual((c.rw, c.ro), ([], []))
def test_project_path_uses_path_id(self):
    self.assertRegex(project_path("/src/my proj", "/h/.agent-box"), r"^/h/\.agent-box/config/my_proj_[0-9a-f]{12}\.json$")
def test_resolve_home_precedence(self):  # cli beats files; highest file wins; None skipped
```

(The `my_proj` expectation must match whatever `core.path_id` sanitizes a space to — check `core.path_id` and adjust the regex, don't change `path_id`.)

- [ ] **Step 3: Run** `python3 -m unittest test.test_config -v` → FAIL (module missing).
- [ ] **Step 4: Implement `agtbox/config.py`** per the Interfaces block. Validate with explicit `isinstance` checks; reject a JSON `true`/number where a string is expected.
- [ ] **Step 5: Run** `python3 -m unittest discover -s test` → all PASS.
- [ ] **Step 6: Commit** `feat(config): JSON config layers with skeletons and a built-in config.json`.

---

### Task 2: `Mount` entries and block checks (`agtbox/mounts.py`, part 1)

**Files:**
- Create: `agtbox/mounts.py`, `test/test_mounts.py`

**Interfaces:**
- Produces:
  - Layer constants `BUILTIN, SANDBOX, HOST, PROJECT_DIR, PROJECT, USER, SKILL = range(1, 8)`; `LAYER_NAMES = {1: "built-in", 2: "sandbox", 3: "host", 4: "project dir", 5: "project", 6: "user", 7: "skill"}`.
  - `@dataclass(frozen=True) Mount: dst: str; kind: str; src: Optional[str] = None; layer: int = BUILTIN; origin: str = ""; optional: bool = False; hidden: bool = False` — `kind` ∈ `"rw" "ro" "hide" "dev" "proc"`; after planning a hide becomes `kind="ro"`, `src=<placeholder>`, `hidden=True`. `origin` is the config file path or the flag (`"-w"`, `"-r"`, `"-x"`, `"-a"`, `"-H"`), used in messages.
  - `is_within(path: str, parent: str) -> bool` — strictly below, by components.
  - `@dataclass(frozen=True) Block: path: str; subtree: bool; origin: str`; `blocks_from(files: Sequence[ConfigFile]) -> list[Block]` (strips `/*` → `subtree=True`).
  - `check_blocks(requests: Sequence[tuple[str, str]], blocks: Sequence[Block]) -> None` — `requests` = `(path, origin)`; raises `SystemExit` listing every refusal as `Error: refusing to mount <path> (<origin>): it is or contains blocked <entry> (<block origin>)`. Compare every form in `{path, realpath(path)}` with every form in `{block.path, realpath(block.path)}`: refused if equal, request is an ancestor of the block, or (`subtree` and request inside the block).

- [ ] **Step 1: Write failing tests** (tmp dirs for the symlink cases):

```python
def test_is_within_by_components(self):
    self.assertTrue(is_within("/a/b/c", "/a/b")); self.assertFalse(is_within("/a/bc", "/a/b"))
    self.assertFalse(is_within("/a/b", "/a/b")); self.assertTrue(is_within("/x", "/"))
def test_block_equal_and_ancestors_refused_inside_allowed(self):
    b = [Block("/h/.ssh", False, "c")]
    for p in ["/h/.ssh", "/h", "/"]:
        with self.assertRaises(SystemExit): check_blocks([(p, "-r")], b)
    check_blocks([("/h/.ssh/known_hosts", "-r"), ("/h/src", "-r")], b)  # no raise
def test_subtree_block_refuses_inside(self):
    with self.assertRaises(SystemExit): check_blocks([("/h/.agent-box/config/p.json", "-w")], [Block("/h/.agent-box/config", True, "c")])
def test_symlink_to_blocked_path_is_refused(self):  # link -> real home dir; Block(real home) refuses request "link"
def test_symlinked_block_entry_is_matched_resolved(self):  # Block("linkhome") refuses request realpath(linkhome)
def test_all_refusals_listed_with_origins(self):  # two bad requests → both paths and both origins in the message
```

- [ ] **Step 2: Run** `python3 -m unittest test.test_mounts -v` → FAIL.
- [ ] **Step 3: Implement** per Interfaces.
- [ ] **Step 4: Run** full suite → PASS.
- [ ] **Step 5: Commit** `feat(mounts): mount entries and the block check`.

---

### Task 3: The planner (`agtbox/mounts.py`, part 2)

**Files:**
- Modify: `agtbox/mounts.py`, `test/test_mounts.py`

**Interfaces:**
- Consumes: Task 2's `Mount`, `is_within`, layer constants.
- Produces:
  - `@dataclass Plan: mounts: list[Mount]; create: list[str]; warnings: list[str]` — `create` = host dirs the launcher must `mkdir -p` before launch; `warnings` = message bodies (caller prefixes and prints).
  - `plan(entries: Sequence[Mount], own_roots: Sequence[str], hidden_dir: str, hidden_file: str) -> Plan` — raises `SystemExit` (all errors of a rule listed together) for rules 1, 3 (CLI symlink), 4 and 5's errors.

Rules, in this order (spec "Rules the planner applies"; blocks are Task 2, called by the CLI):

1. Same `dst` twice within one layer → error naming both origins.
2. **Hides** (`kind == "hide"`), for host path `P = entry.dst`:
   - symlink anywhere in `P` (`os.path.realpath(P) != os.path.normpath(P)` while `lexists`): origin `"-x"` → error naming the resolved path; otherwise replace `P` by its realpath.
   - `not os.path.lexists(P)` → skip (warning only if origin `"-x"`).
   - visibility: among non-hide entries (before rule 3 drops anything) find the one at `P` or its nearest ancestor; applied only if it is `rw`/`ro` with `src` such that `join(src, relpath(P, dst)) == P`. Else skip (warning only if `"-x"`).
   - applied → `Mount(dst=P, kind="ro", src=hidden_dir if os.path.isdir(P) (lstat) else hidden_file, layer, origin, hidden=True)`.
3. Same `dst` across layers → keep the highest layer.
4. Any remaining entry strictly inside an applied hide (either direction) → error naming both paths and their layers/origins, and suggesting to mount at the hide's own path to override it.
5. Missing paths:
   - bind `src` missing: under an own root → append its dir to `create` (no error); `optional` → drop silently; `rw` → error; `ro` → warning `"<src> (<origin>) does not exist; skipping it"` and drop.
   - mountpoint: nearest remaining ancestor `A`; if `A` is a bind, host mountpoint `M = join(A.src, relpath(dst, A.dst))`; if `not lexists(M)`: under an own root, or entry layer in `(BUILTIN, SKILL)` → append `M` to `create`; otherwise → error `"<dst> (<origin>) needs <M> created inside <A.dst> (<A origin>); create it or mount something narrower"`. A hide whose mountpoint is missing can't happen (rule 2 skipped it).
6. Sort stably by `tuple(dst.split("/"))` with `"/"` → `("",)` so a parent precedes its descendants.

- [ ] **Step 1: Write failing tests**, using a tmp tree `T` with `T/src/proj`, `T/src/client-x/`, `T/cfg/gh/hosts.yml`, `T/own` (own root), and a symlink `T/lnk -> T/cfg`:

```python
def test_sorted_parent_first_regardless_of_input_order(self):
    p = plan([M(f"{T}/src/proj","rw",layer=USER), M(f"{T}/src","ro",layer=USER)], [OWN], HD, HF)
    self.assertEqual([m.dst for m in p.mounts], [f"{T}/src", f"{T}/src/proj"])
def test_same_path_same_layer_errors(self): ...           # -w X and -r X, both USER
def test_higher_layer_wins_same_path(self): ...           # BUILTIN rw X + USER ro X → one ro X
def test_hide_applied_under_host_bind(self):              # ro T/src + hide T/src/client-x (-x) → ro bind of HD at T/src/client-x, hidden=True
def test_file_hide_uses_hidden_file(self): ...            # hide T/cfg/gh/hosts.yml under ro T/cfg → src HF
def test_hide_not_visible_is_skipped(self):               # hide T/src/client-x with only an Agent Box bind (src OWN) at T/src → no hide; "-x" warns, config origin silent
def test_missing_hide_skipped(self): ...                  # warning only for "-x"
def test_cli_hide_with_symlink_errors_config_hide_resolves(self): ...  # "-x" T/lnk/gh → SystemExit naming T/cfg/gh; config origin → hide at T/cfg/gh
def test_mount_inside_applied_lower_hide_errors(self):    # ro T/cfg (USER) + hide T/cfg/gh (BUILTIN, config) + ro T/cfg/gh/hosts.yml (PROJECT) → SystemExit
def test_mount_at_hide_path_overrides_it(self): ...       # same setup but PROJECT ro T/cfg/gh → plain ro mount, no hidden entry
def test_missing_rw_errors_missing_ro_warns_optional_silent(self): ...
def test_builtin_mountpoint_in_host_tree_goes_to_create(self):  # USER ro T/cfg + SKILL ro at T/cfg/skills/agent-box (src exists) → create == [T/cfg/skills/agent-box]
def test_user_mountpoint_in_host_tree_errors(self): ...   # USER ro T/src + USER ro elsewhere mounted at missing T/src/new → SystemExit "create it or mount something narrower"
def test_mountpoint_under_own_root_goes_to_create(self): ... # BUILTIN rw OWN at /sbx/home, PROJECT_DIR rw T/src/proj at /sbx/home/p → create [OWN/p]
```

(`M(dst, kind, src=None, **kw)` = test helper building `Mount(dst, kind, src or dst, …)`; `OWN`, `HD`, `HF` live in `T`.)

- [ ] **Step 2: Run** → FAIL.
- [ ] **Step 3: Implement `plan()`**; keep each rule a small private helper.
- [ ] **Step 4: Run** full suite → PASS.
- [ ] **Step 5: Commit** `feat(mounts): planner with ordering, layers, hides and missing-path rules`.

---

### Task 4: `--print-mounts` tree printer

**Files:**
- Modify: `agtbox/mounts.py`, `test/test_mounts.py`

**Interfaces:**
- Produces: `print_tree(p: Plan, home_dir: str, out: TextIO) -> None` — one line per mount, indented two spaces per ancestor *entry* (not per path component), columns: dst (relative to its parent entry when nested, absolute at top level), kind (`hide (dir)`/`hide (file)` for hidden entries, else `kind`), `src` when it differs from `dst` (`~`-abbreviated against `home_dir`), `LAYER_NAMES[layer]`; a `create:` line per `p.create` entry at the end. ~20 lines of code.

- [ ] **Step 1: Failing test** `test_tree_indents_under_ancestor_entries`: plan with `/h` (rw, src `/h/.agent-box/home`, BUILTIN), `/h/src` (ro, USER), `/h/src/x` (hidden dir, USER), `/usr` (ro, SANDBOX) → output lines (strip trailing spaces, split columns on 2+ spaces) are exactly `["/h", "rw", "~/.agent-box/home", "built-in"]`, then `["  src", "ro", "user"]`, then `["    src/x"...]` — assert indentation `"  "` and `"    "`, `hide (dir)` present, and `/usr` sorted first.
- [ ] **Step 2: Run** → FAIL. **Step 3: Implement.** **Step 4: Run** full suite → PASS.
- [ ] **Step 5: Commit** `feat(mounts): print the planned mounts as a tree`.

---

### Task 5: Sandboxes render planned mounts

**Files:**
- Modify: `agtbox/core.py`, `agtbox/home.py`, `agtbox/context.py`, `agtbox/sandboxes/base.py`, `agtbox/sandboxes/bwrap.py`, `agtbox/sandboxes/podman.py`, `agtbox/install.py` (only if it touches removed fields), `test/test_sandboxes.py`, `test/test_core.py`, `test/test_home.py`

**Interfaces:**
- Consumes: `Mount` and layer constants (Task 2).
- Produces:
  - `core.HIDDEN_DIR = f"{AGENT_BOX}/hidden-dir"`, `core.HIDDEN_FILE = f"{AGENT_BOX}/hidden-file"`; `core.ensure_placeholders() -> None` — creates them if missing (dir via `mkdir`, file via `os.open(O_CREAT|O_EXCL|O_NOFOLLOW)`, tolerating `FileExistsError`), refuses (`SystemExit`) a symlink / wrong type / foreign owner (`os.lstat`), then `os.chmod(…, 0)` every launch.
  - `core.skill_mount(skills_dir) -> Mount` (`kind="ro"`, `layer=SKILL`, `origin="skill"`). `core.Bind` and `core.normalize_paths` are deleted.
  - `Home.mount_entries(paths) -> list[Mount]`: `/tmp` ← `tmp_dir` rw, `sandbox_home` ← `root` rw, then each per-arch sibling rw; all `layer=BUILTIN`, `origin="built-in"`. Replaces `arch_binds`.
  - `RunContext`: fields `mounts: list` and `install_mounts: list` (planned `Mount`s, already sorted) replace `arch_binds`, `skill`, `volumes`, `ro_volumes`.
  - `Sandbox.mount_entries(self) -> list[Mount]` (abstract; sandbox layer, `layer=SANDBOX`, `origin=self.name`), `Sandbox.fmt_mount(self, m: Mount) -> list[str]` (abstract), `Sandbox.mount_args(self, mounts) -> list[str]` (concatenates `fmt_mount`). `arch_args`, `bind_args`, `fmt_bind` are deleted.
  - bwrap `mount_entries`: `/usr` ro, `/etc` ro, resolv.conf realpath ro optional, `/etc/passwd` ← `AGENT_BOX/passwd` ro, `/etc/group` ← `AGENT_BOX/group` ro, `/var/lib/ca-certificates` ro optional, `/bin` `/sbin` `/lib` `/lib64` ro optional, `/dev` dev, `/proc` proc. **No** `/udsl`, `/opt`, `/cpe`, `/uenv`. Include the resolv.conf entry only when its realpath differs from `/etc/resolv.conf` (a real file is already covered by `/etc`).
  - bwrap `fmt_mount`: `rw`→`--bind src dst`; `ro`→`--ro-bind-try` if `optional` else `--ro-bind`; `dev`→`--dev dst`; `proc`→`--proc dst`.
  - podman `mount_entries` → `[]`; `fmt_mount`: `rw`→`-v src:dst`; `ro`→`-v src:dst:ro`; anything else → `ValueError` (podman gets no dev/proc entries).
  - `build_run_argv` (both): non-mount argv unchanged; mounts = `self.mount_args(ctx.mounts)`; bwrap keeps `--chdir ctx.app_dir`, podman keeps `-w ctx.app_dir`. `install` uses `ctx.install_mounts`. `Bwrap.base_args` loses all mount flags (keeps `--clearenv`, `--die-with-parent`, `--unshare-*`, env); `Podman._home_mounts` is deleted.

- [ ] **Step 1: Update tests first.** In `test/test_sandboxes.py` replace `unit_ctx`'s `arch_binds`/`skill` with a planned list built via `mounts.plan(home.mount_entries(paths) + sandbox.mount_entries() + [project, skill], …)` (or a hand-sorted `Mount` list for pure-render tests). Replace `BindArgs` with:

```python
def test_bwrap_renders_each_kind(self):
    b = Bwrap()
    self.assertEqual(b.fmt_mount(Mount("/d", "rw", "/s")), ["--bind", "/s", "/d"])
    self.assertEqual(b.fmt_mount(Mount("/d", "ro", "/s", optional=True)), ["--ro-bind-try", "/s", "/d"])
    self.assertEqual(b.fmt_mount(Mount("/dev", "dev")), ["--dev", "/dev"])
def test_podman_renders_binds_only(self):  # rw/ro forms; dev → ValueError
def test_bwrap_sandbox_layer_has_no_machine_specific_mounts(self):
    dsts = [m.dst for m in Bwrap().mount_entries()]
    for gone in ["/udsl", "/opt", "/cpe", "/uenv"]: self.assertNotIn(gone, dsts)
    self.assertEqual({m.layer for m in Bwrap().mount_entries()}, {SANDBOX})
def test_argv_mounts_follow_ctx_mounts_order(self):  # build_run_argv emits mounts exactly in ctx.mounts order, both sandboxes
def test_install_uses_install_mounts_only(self): ...
```

Adapt `BwrapArgv`/`PodmanArgv`/`RoBindFormatting` to the new fields (their invariants — locked-down flags, `--` before the command, tty handling, capture naming — stay). In `test/test_core.py` delete `BindType`/`NormalizePaths`, change `SkillMount` to expect a `Mount` with `layer == SKILL`, add `EnsurePlaceholders` (created 0000; existing re-chmodded to 0000; symlinked placeholder → `SystemExit`). In `test/test_home.py` replace `arch_binds` expectations with `mount_entries` (first `/tmp`, then home, then siblings; all rw, BUILTIN).
- [ ] **Step 2: Run** full suite → FAIL on the changed tests.
- [ ] **Step 3: Implement** per Interfaces. Leave `cli.py` building `ctx` with a temporary inline plan so the integration suite keeps running: `entries = home.mount_entries(paths) + sandbox.mount_entries() + [project rw, -w, -r, skill]`, `ctx.mounts = plan(entries, …).mounts` (Task 6 replaces this).
- [ ] **Step 4: Run** full suite → PASS (`test_agtbox.py` tests that assert the old dedupe/rw-wins warning or `/opt`/`/uenv` may be updated here to the new behavior: same path `-w`+`-r` → exit 1).
- [ ] **Step 5: Commit** `refactor(sandboxes): render one planned mount list; move machine-specific bwrap mounts out`.

---

### Task 6: CLI wiring (`-x`, `--print-mounts`, two passes)

**Files:**
- Modify: `agtbox/cli.py`, `test/test_agtbox.py`, `test/test_cli.py`

**Interfaces:**
- Consumes: Tasks 1–5.
- Produces: new flags `-x PATH` (`dest="hides"`, append, `metavar="PATH"`, help "hide a path's contents (repeatable)") and `--print-mounts` (store_true, help "print the planned mounts as a tree and exit"); `-H` default becomes `None` (help shows the built-in default from `config.json`).

`cli.main` order (replaces today's middle section):

1. parse → `resolve_sandbox` → harness.
2. `app_dir = realpath(ns.app_dir)`; `-w`/`-r` → `realpath`; `-x` → `os.path.abspath` (not resolved).
3. `files = config.load_layers(app_dir, core.HOME, core.AGENT_BOX, create=not ns.print_mounts)`.
4. Pass 1: `home_root = config.resolve_home(files, ns.home)`.
5. `blocks = mounts.blocks_from(files)`; `check_blocks([(app_dir, "-a"), (home_root, "-H" or the file that set it)] + every config/flag rw/ro path with its origin, blocks)`.
6. podman on macOS (`sandbox.name == "podman" and sys.platform == "darwin"`) and home not within `realpath(core.HOME)` → `Error: the home must be under $HOME with podman on macOS (the VM can't reach <path>)`, exit 1.
7. Pass 2: `entries` = `home.mount_entries(paths)` + built-in file's hides (`BUILTIN`) + `sandbox.mount_entries()` + host file rw/ro/hide (`HOST`) + project dir rw (`PROJECT_DIR`, origin `"-a"`) + project file (`PROJECT`) + `-w`/`-r`/`-x` (`USER`) + skill (`SKILL`, if `harness.skills_dir`). Config rw/ro sources are `realpath`'d; dst = the same path.
8. `own = [home_root, home.tmp_dir, core.AGENT_BOX]`; `p = plan(entries, own, core.HIDDEN_DIR, core.HIDDEN_FILE)`; print each `p.warnings` as `Agent Box: warning: …`.
9. `--print-mounts` → `print_tree(p, core.HOME, sys.stdout)`, exit 0 — nothing created (no `ensure_agent_box`, no `Home.prepare`, no skeletons, no placeholders).
10. `core.ensure_agent_box()`, `core.ensure_placeholders()`, `home.prepare(...)`, `os.makedirs(d, exist_ok=True)` for each `p.create`.
11. `install_mounts = plan([e for e in entries if e.layer in (BUILTIN, SANDBOX) and e.kind != "hide"], own, …).mounts` (no hides, no skill, no project or user mounts).
12. `RunContext(..., mounts=p.mounts, install_mounts=install_mounts)` → rest unchanged (rebuild, prepare, skeleton copy, `ensure_tools`, run).

- [ ] **Step 1: Write failing integration tests** in `test/test_agtbox.py` (stubbed sandboxes, throwaway HOME — reuse `LauncherTest`):

```python
def test_launch_from_home_is_refused_before_anything_is_created(self):  # both sandboxes
    for sb in ("bwrap", "podman"):
        rc, argv, err = self.launch("-s", sb, "claude", cwd=self.home)
        self.assertEqual(rc, 1); self.assertIn("refusing to mount", err); self.assertEqual(argv, [])
    self.assertFalse((self.home / ".agent-box/config").exists())
def test_flag_order_does_not_matter(self):  # -r src -w src/proj vs reversed → identical bwrap ARG lists; src bind index < proj bind index
def test_hide_under_ro_tree(self):  # -r T/src -x T/src/client-x → argv has --ro-bind <HOME>/.agent-box/hidden-dir T/src/client-x
def test_mount_inside_hide_errors(self): ...  # -r T/src -x T/src/client-x -r T/src/client-x/a → rc 1
def test_host_config_adds_ro_mount_and_missing_ro_warns(self):  # write ~/.agent-box/config.json with ro [existing, missing] → existing bound ro; "does not exist; skipping" in err; rc 0
def test_missing_rw_errors(self): ...  # -w missing → rc 1
def test_project_config_skeleton_created_and_bad_json_errors(self):  # first launch creates config/<id>.json == SKELETON; then write "{" → rc 1, file named in err, argv == []
def test_home_from_host_config_moves_per_arch_binds(self):  # host config "home": T/other → per-arch binds' sources under T/other (pass 1 → pass 2)
def test_skill_mounted_inside_ro_dot_claude(self):  # -r <HOME>/.claude (pre-created, no skills/agent-box) → rc 0, skill bind present after the .claude bind, mountpoint dir created on the host
def test_print_mounts_has_no_side_effects(self):  # --print-mounts claude → rc 0, stdout has "/tmp", no ARG lines, ~/.agent-box/config not created
def test_dash_H_blocked(self): ...  # -H <HOME> → rc 1
```

Update the existing tests that changed meaning: `test_same_path_v_and_r_rw_wins_with_warning` → same-path error; `test_missing_volume_path` → `-w` missing still exit 1 (message now "does not exist"); `test_mount_order` (both) → asserts sorted order. In `test/test_cli.py` add `-x` / `--print-mounts` to the parser test and `-H` default `None`.
- [ ] **Step 2: Run** → FAIL.
- [ ] **Step 3: Implement** the flow above; delete Task 5's temporary inline plan.
- [ ] **Step 4: Run** full suite → PASS.
- [ ] **Step 5: Manual check** on this box (real bwrap and podman): `./bin/agtbox.py --print-mounts claude`; `./bin/agtbox.py -r ~/src -x ~/src/<some dir> bash -- -c 'ls ~/src/<some dir>'` → Permission denied under bwrap, empty under podman (`-s podman`); `cd ~ && ./…/agtbox.py bash` → refused. Record results in the PR description.
- [ ] **Step 6: Commit** `feat(cli): config layers, -x hides, blocks and --print-mounts`.

---

### Task 7: Docs

**Files:**
- Modify: `README.md`, `CLAUDE.md`, `TODO.md`

- [ ] **Step 1: README** — `-x` and `--print-mounts` in usage; mount ordering and the seven layers; the three config files with the skeleton and one filled example; `block` semantics incl. trailing `/*`; every built-in block and hide entry with a one-line reason (JSON has no comments, so this is where they're explained); hide limits (name visible, hardlinks/other paths bypass, `EBUSY`, podman shows empty instead of denied); "moving from before": `/udsl` `/opt` `/cpe` `/uenv` now go in `~/.agent-box/config.json` `mounts.ro`, and the same-path `-w`+`-r` warning is now an error.
- [ ] **Step 2: CLAUDE.md** — flags line (`-x`, `--print-mounts`); architecture: `config.py`/`mounts.py`, two-pass flow, layers, rules, block/hide mechanics and placeholders, bwrap list shrinking, `RunContext.mounts`/`install_mounts`; remove the "No mount checks yet" paragraph and the `normalize_paths` dedupe mention.
- [ ] **Step 3: TODO.md** — delete items 1–3, renumber the network item to 1, drop its `<project>/.agentbox/` references (config is now `~/.agent-box/config/…`; "a network section joins the config files").
- [ ] **Step 4: Run** full suite → PASS (docs-only, sanity).
- [ ] **Step 5: Commit** `docs: config layers, hides, blocks and --print-mounts`.

Then push `mount-ordering-hide` and open the PR against `agent-box-home`.
