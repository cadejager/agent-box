# Mapped Mounts Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Move mount configuration out of the launch into `create`/`add`, store
every mount as `{"dst", "src"}` with symlinks resolved once and confirmed by the
user, and make a launch refuse any symlink in a user-configured host path.

**Architecture:** argparse subcommands (one per command and per harness). A new
`agtbox/configure.py` owns turning config layers into `Mount`s, the checks that
`create`/`add`/launch share, the preview/prompt/write of `create`/`add`, and
`show`. A new `agtbox/paths.py` holds the `lstat` walks (no-symlink check from
`/`, mountpoint check/create). `mounts.plan` places hides by host path, walks
mountpoints inside writable binds, and records overrides.

**Tech Stack:** Python 3.9+ stdlib only, `unittest`.

**Spec:** `docs/superpowers/specs/2026-12-17-mapped-mounts-design.md`

## Global Constraints

- Python 3.9 compatible (the HPC host), stdlib only.
- Tests: `python3 -m unittest discover -s test`; the suite is green after every task.
- Branch `mapped-mounts` (from `origin/main` at `c7f7dfe`). Commits authored as
  `caidejager`, ending with `Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>`.
- Source comments say **what** the code does; rationale goes in `CLAUDE.md`,
  revised **last** (Task 8).
- Every existing filesystem safety check stays: private-tree checks,
  `O_NOFOLLOW`/`O_EXCL` writes, blocks, hides, mount order.
- No migration code. Old configs are refused with a message saying how to recreate them.
- Config files are written mode 0600.
- `-y` warning text, verbatim: `WARNING: -y: applying the changes above without confirmation.`
- Prompt text, verbatim: `Apply these changes? [y/N]`
- Unconfigured launch, verbatim (two lines):
  `Error: no Agent Box config for <dir>.` / `` Run `agtbox.py create` there to set one up. ``
- `show` unconfigured, verbatim: `<dir> is not configured for Agent Box` (exit 1).
- Symlink refusal, shape: `Error: <path> is a symlink (in <what>, <file>). Recreate the entry with agtbox.py add.`
- Layer names shown: `built-in`, `sandbox`, `host`, `project dir`, `project`, `skill`.
- Must survive the `cli._main` rewrite: the podman-on-macOS "home under `$HOME`"
  check, the install plan of built-in + sandbox mounts only, `KeyboardInterrupt` → exit 130,
  the `/etc/skel` copy and its `chmod 0700` in a `finally`.

## Review Focus

1. **A file bind whose mountpoint is missing in the home** (`-r ~/.gitconfig`-style
   mapped file): the launcher must create an empty **file** mountpoint, not a dir
   (bwrap can't bind a file onto a dir). → Task 2 / Task 4 tests.
2. **`create` with no TTY on stdin and no `-y`** (e.g. run from a script): exit 1
   and write **nothing**, not even the host skeleton. → Task 6 test.
3. **EOF or Ctrl-C at the prompt**: treated as "no" (EOF) or exit 130 (Ctrl-C),
   nothing written. → Task 6 test.
4. **Launching from a subdirectory of a configured project**: refused with the
   unconfigured error (the spec keys on the exact resolved dir); the message must
   name the resolved dir so the user sees why. → Task 5 test.
5. **`-x` of a path that doesn't exist yet** (a `.env` the user expects later):
   written as `realpath(PATH)`, with a preview warning that nothing is hidden
   until it exists. → Task 6 test.

---

## File structure

- Create `agtbox/paths.py`: `first_symlink`, `mountpoint_exists`, `ensure_mountpoint`.
- Create `agtbox/configure.py`: `layer_entries`, `system_dsts`, `check_config`,
  `print_show`, and (Task 6) `run_create_add` with its helpers.
- Modify `agtbox/config.py`: new entry shape, no skeleton-on-load, `write_new`, `default_home`, `to_text`.
- Modify `agtbox/mounts.py`: drop `USER`, hides by host path, writable-tree
  mountpoint walk, `Plan.overrides`, `print_tree` marks.
- Modify `agtbox/cli.py`: subparsers; launch/update/build/show/create/add dispatch.
- Modify `agtbox/install.py`: `agt_env(packages, do_core)`, `ensure_tools(ctx, sandbox)`, `update_all`.
- Modify `agtbox/context.py`, `agtbox/harnesses/opencode.py`, `agtbox/sandboxes/{bwrap,podman}.py`: `app_dir` → `project_dir`.
- Tests: new `test/test_paths.py`, `test/test_configure.py`; rewrite parts of
  `test_config.py`, `test_mounts.py`, `test_cli.py`, `test_agtbox.py`, `test_install.py`.
- Docs: `README.md`, `skills/agent-box/SKILL.md`, `CLAUDE.md`.

---

### Task 1: Rename `app_dir` → `project_dir`

**Files:**
- Modify: `agtbox/context.py`, `agtbox/cli.py`, `agtbox/config.py` (`project_path(project_dir, …)`, `load_layers(project_dir, …)`), `agtbox/harnesses/opencode.py`, `agtbox/sandboxes/bwrap.py`, `agtbox/sandboxes/podman.py`
- Test: `test/test_opencode.py`, `test/test_sandboxes.py`

**Interfaces:**
- Produces: `RunContext.project_dir: Optional[str]` (default `None`, moved after `env` with a default so `update` can omit it); `RunContext.harness` also accepts `None` (update has no harness).

- [ ] **Step 1:** `git grep -n app_dir` and rename every hit (code, tests, docstrings). Keep the `-a` flag itself for now (removed in Task 5); its `dest` becomes `project_dir`.
- [ ] **Step 2:** Run `python3 -m unittest discover -s test`. Expected: all pass, and `git grep -n app_dir` prints nothing.
- [ ] **Step 3:** Commit `refactor: rename app_dir to project_dir`.

---

### Task 2: `agtbox/paths.py` — the lstat walks

**Files:**
- Create: `agtbox/paths.py`
- Test: `test/test_paths.py`

**Interfaces:**
- Produces:
  - `first_symlink(path: str) -> Optional[str]`: `lstat` each component of the absolute normalized `path` from `/`; return the first component path that is a symlink; return `None` if none, or when a component is missing (`FileNotFoundError`) or a parent is not a dir (`NotADirectoryError`) — the walk stops there. Creates nothing.
  - `mountpoint_exists(root: str, rel: str) -> bool`: walk `rel` under `root` with `lstat`; raise `SystemExit("Error: <path> is a symlink; refusing to use it.")` for a symlink component (final included) and `SystemExit("Error: <path> is not a directory.")` for a non-dir **parent** component; return `False` at the first missing component, `True` if the whole path exists. `root` itself is not checked.
  - `ensure_mountpoint(root: str, rel: str, is_dir: bool) -> str`: `home.ensure_home_dir(root, dirname(rel))` for the parents, then the final component: symlink → refuse; exists with the wrong type (dir vs not-dir) → `SystemExit("Error: <path> is not a directory.")` / `"... is a directory."`; missing → `os.mkdir(path, 0o755)` or create an empty file with `O_WRONLY|O_CREAT|O_EXCL|O_NOFOLLOW`, mode `0o600` (`FileExistsError` → re-`lstat` and validate as existing). Returns the full path.

- [ ] **Step 1: Write the failing tests** in `test/test_paths.py` (tmp dirs, real symlinks):
  - `test_first_symlink_none_for_plain_path` — `first_symlink(str(tmp/"a/b"))` with real dirs → `None`; note `tmp` itself must be `realpath`'d in setUp (macOS `/tmp` is a link).
  - `test_first_symlink_finds_middle_component` — `tmp/link -> tmp/real`, `first_symlink(tmp/"link/x")` == `str(tmp/"link")`.
  - `test_first_symlink_final_component` — the path itself is a link → that path.
  - `test_first_symlink_stops_at_missing` — `tmp/"missing/link"` → `None`.
  - `test_mountpoint_exists_true_false` — existing `a/b` → `True`; `a/zz/b` → `False`.
  - `test_mountpoint_exists_refuses_symlink_parent_and_final` — both raise `SystemExit` whose message contains `"is a symlink"`.
  - `test_mountpoint_exists_refuses_file_parent` — `a` is a file, `a/b` → `"is not a directory"`.
  - `test_ensure_mountpoint_creates_dirs_and_file` — `ensure_mountpoint(root, "x/y", True)` makes dirs; `ensure_mountpoint(root, "x/f", False)` makes an empty regular file mode `0o600`.
  - `test_ensure_mountpoint_refuses_symlink_and_wrong_type` — final link → `"is a symlink"`; existing dir with `is_dir=False` → `"is a directory"`.
- [ ] **Step 2:** `python3 -m unittest test.test_paths -v` → FAIL (module missing).
- [ ] **Step 3:** Implement `agtbox/paths.py` with the three functions above (imports `ensure_home_dir` from `agtbox.home`).
- [ ] **Step 4:** `python3 -m unittest test.test_paths -v` → PASS; full suite → PASS.
- [ ] **Step 5:** Commit `feat(paths): lstat walks for symlink checks and mountpoints`.

---

### Task 3: Config format — `{"dst", "src"}` entries

**Files:**
- Modify: `agtbox/config.py`, `agtbox/cli.py` (`layer_entries` only, to keep the suite green), `config.json` (only if needed: its `rw`/`ro` are empty)
- Test: `test/test_config.py`, `test/test_agtbox.py` (tests that write host/project config with string `rw`/`ro` entries)

**Interfaces:**
- Produces:
  - `ConfigFile.rw` / `.ro`: `list[tuple[str, str]]` of `(dst, src)`, both expanded. `.hide`: `list[str]`. `.home`: `Optional[str]`. `ConfigFile.kind: str` — `"builtin"`, `"host"` or `"project"`.
  - `parse(text: str, path: str, home_dir: str, kind: str) -> ConfigFile`.
  - `load(path: str, home_dir: str, kind: str) -> ConfigFile` — no `create` parameter; a missing file → empty `ConfigFile(path, kind=kind)`; `ConfigFile.exists: bool` records whether it was on disk.
  - `load_layers(project_dir: str, home_dir: str, agent_box: str) -> tuple[ConfigFile, ConfigFile, ConfigFile]` — reads only, never creates.
  - `write_new(path: str, data: dict) -> None` — today's `_write_skeleton` generalized: temp file (mode 0600) + `os.link`; raises `FileExistsError` if `path` exists (callers decide).
  - `to_text(data: dict) -> str` — `json.dumps(data, indent=2) + "\n"`.
  - `default_home(builtin: ConfigFile, host: ConfigFile) -> str` — `realpath(host.home or builtin.home)`.
  - `SKELETON` unchanged in shape (`rw`/`ro` empty lists).
- Removed: `resolve_home`, `_write_skeleton`, `load(..., create)`.

Parsing rules (the values the tests pin):
- `rw`/`ro` entry must be an object with exactly the keys `dst` and `src`, both strings. A string entry → `Error: <file>: mounts.rw: "<entry>" is an old-format entry; entries are now {"dst": ..., "src": ...}. Recreate it with agtbox.py create or add.` Any other shape → `mounts.rw: expected {"dst": ..., "src": ...}`.
- `dst`: absolute, `~` or `~/…` (expands to `home_dir`, i.e. `core.HOME`), every layer.
- `src`, `hide`: `~` allowed only when `kind == "builtin"`; in host/project they must start with `/` → `mounts.rw: src "<v>" must be an absolute path`.
- `home`: `~/…` allowed in built-in and host; in project it must be absolute.
- Paths are `os.path.normpath`'d after expansion.

- [ ] **Step 1: Write the failing tests** (replace the string-entry tests in `test/test_config.py`):
  - `test_mapping_entries_parse_and_expand` — host config `{"mounts": {"rw": [{"dst": "~/data", "src": "/gpfs/u/data"}]}}` with `home_dir="/home/u"` → `c.rw == [("/home/u/data", "/gpfs/u/data")]`.
  - `test_old_string_entry_has_specific_message` — `{"mounts": {"ro": ["/opt"]}}` → `SystemExit` containing `"old-format entry"` and the file path.
  - `test_entry_needs_exactly_dst_and_src` — missing `src`, extra key, non-string → error naming `mounts.rw`.
  - `test_tilde_src_and_hide_only_in_builtin` — `"src": "~/x"` with kind `host` → error `"must be an absolute path"`; same with kind `builtin` → expanded. Same pair for `hide`.
  - `test_project_home_must_be_absolute` — kind `project`, `"home": "~/h"` → error; kind `host` → expanded.
  - `test_load_never_creates` — `load` of a missing path returns `exists=False` and the file is still absent.
  - `test_write_new_is_exclusive_and_0600` — first call creates mode `0o600` with `to_text(data)` contents; second raises `FileExistsError` and leaves the first contents.
  - `test_default_home_prefers_host_and_resolves` — host `home` via a symlinked dir → `realpath` of it; no host home → built-in's.
  - Delete the tests for `resolve_home` and skeleton-on-load (`test_load_creates_skeleton_0600_only_when_asked`, `test_load_layers_creates_host_and_project_skeletons`, `test_load_existing_file_raced_in_is_read`); keep `test_concurrent_skeleton_creation_never_reads_a_partial_file` re-pointed at `write_new`.
- [ ] **Step 2:** `python3 -m unittest test.test_config -v` → FAIL.
- [ ] **Step 3:** Implement the config changes. In `cli.py`, change `layer_entries` to build `Mount(dst, kind, src, layer, f.path)` from the tuples (no `realpath`), keep launch-time flags working, and replace the `create=True` skeleton call with `config.write_new` of `SKELETON` for host and project ignoring `FileExistsError` (temporary; Task 5 removes it). `resolve_home` callers use `-H` else `project.home or host.home or builtin.home`, `realpath`'d (temporary; Task 5 replaces it).
- [ ] **Step 4:** Update `test/test_agtbox.py` config-writing tests (`ConfigLayers`, `Env`, etc.) to the mapping shape. Run the full suite → PASS.
- [ ] **Step 5:** Commit `feat(config): mounts are {"dst", "src"} entries`.

---

### Task 4: Planner — hides by host path, writable-tree mountpoints, overrides

**Files:**
- Modify: `agtbox/mounts.py`, `agtbox/cli.py` (consume the new `Plan.create`)
- Test: `test/test_mounts.py`

**Interfaces:**
- Consumes: `paths.mountpoint_exists`, `paths.ensure_mountpoint` (Task 2).
- Produces:
  - `Plan.create: list[tuple[str, str, bool]]` — `(root, rel, is_dir)`; the caller runs `paths.ensure_mountpoint(*c)` for each, after `Home.prepare`.
  - `Plan.overrides: dict[str, Mount]` — winner `dst` (normalized) → the highest replaced entry at that `dst`.
  - `plan(entries, own_roots, hidden_dir, hidden_file) -> Plan` — same signature.
  - `print_tree(p: Plan, home_dir: str, out)` — every row ends with the layer name, then `[overrides <layer> <kind>]` when `dst` is in `p.overrides` (`<kind>` is `hide` for a hidden placeholder, else the mount kind). `create:` lines become `create: <root>/<rel> (dir|file)` with `~` shortening.
  - `LAYER_NAMES` without `USER`; `USER` itself stays until Task 5 removes the flags (then delete it there).

Rules:
- **Hides** (`_resolve_hides`): a hide's host path is `realpath(h.dst)` for `BUILTIN` hides, else `h.dst` as-is. Skip silently if it doesn't exist (`lexists`). `visible = _highest_per_path(binds)`; for each `b` in `visible` with kind `rw`/`ro`, not hidden, and `hide == b.src or is_within(hide, b.src)`: `place = normpath(join(b.dst, relpath(hide, b.src)))`; keep it only if `_nearest(visible, place) is b` (nothing deeper shows something else there). Each placement becomes `Mount(place, "ro", HIDDEN_DIR|HIDDEN_FILE, h.layer, h.origin, hidden=True)`. Delete `_shows_host` and every `-x`-specific warning/error.
- **Overrides**: `_highest_per_path(entries, overrides=None)` fills `overrides[dst]` with the highest losing entry when a dict is passed; `plan` passes `Plan.overrides`.
- **Mountpoints** (`_missing_mountpoints(entries, own_roots, create)`): for each `e`, `parent = _nearest(others, e.dst)`; skip unless parent kind is `rw`/`ro`. `rel = relpath(e.dst, parent.dst)`, `mp = join(parent.src, rel)`, `is_dir = e.hidden and e.src == hidden_dir or os.path.isdir(e.src)` (a hidden placeholder's type comes from its src; a missing src was already dropped or kept as own).
  - Parent `rw`: `exists = paths.mountpoint_exists(parent.src, rel)` (refuses links). If missing: under `own_roots` (any layer) or `e.layer in (BUILTIN, SKILL)` → `create.append((parent.src, rel, is_dir))`; else the existing "needs … created inside …" error.
  - Parent `ro`: as main — `lexists(mp)` → fine; under `own_roots` → fine (sandbox creates); `BUILTIN`/`SKILL` → `create.append(...)`; else error.

- [ ] **Step 1: Write the failing tests** in `test/test_mounts.py` (replace the `-x`-specific and old mountpoint tests):
  - `test_hide_placed_through_mapped_bind` — bind `Mount("/home/u/data", "rw", str(tmp/"gpfs/data"), PROJECT)`, hide `str(tmp/"gpfs/data/.env")` (exists) in `PROJECT` → a hidden mount at `/home/u/data/.env` with src `HIDDEN_FILE`.
  - `test_hide_placed_at_every_bind_that_shows_it` — two binds of the same src at different dsts → two placements.
  - `test_hide_not_placed_where_a_deeper_bind_shows_something_else` — bind `/a`←`tmp/a`, bind `/a/b`←`tmp/x`, hide `tmp/a/b/c` → no placement.
  - `test_builtin_hide_is_realpathed_config_hide_is_not` — `tmp/link -> tmp/real`; a `BUILTIN` hide of `tmp/link/s` under a bind of `tmp/real` is placed; the same as `HOST` is not.
  - `test_missing_or_invisible_hide_is_skipped_silently` — `plan(...).warnings == []`.
  - `test_override_recorded_and_printed` — built-in hide at `/h/.ssh` overridden by a `PROJECT` rw bind at the same dst → `p.overrides["/h/.ssh"].hidden`; `print_tree` line for it ends with `project  [overrides built-in hide]`.
  - `test_every_tree_line_names_its_layer` — each printed row ends with a name from `LAYER_NAMES` (optionally followed by the override mark).
  - `test_mountpoint_in_own_root_is_created_for_any_layer` — home bind `Mount(HOME, "rw", root, BUILTIN)`, `PROJECT` bind at `HOME + "/data"` → `p.create == [(root, "data", True)]`.
  - `test_file_mountpoint_in_own_root_is_a_file` — the src is a file → `is_dir` is `False`.
  - `test_symlink_in_writable_mountpoint_refused` — `root/data -> /elsewhere` → `SystemExit` with `"is a symlink"`.
  - `test_symlink_parent_component_refused` — `root/a -> tmp/x`, mount at `HOME/a/b` → refused.
  - `test_user_mountpoint_in_project_tree_errors` — keep main's test (rw `PROJECT_DIR` parent, missing, `PROJECT` layer → "needs … created inside").
  - `test_builtin_mountpoint_in_host_tree_goes_to_create` — updated to the tuple shape.
  - `test_ro_parent_not_walked` — ro parent whose mountpoint path has a symlink component → no error (main's behavior).
- [ ] **Step 2:** `python3 -m unittest test.test_mounts -v` → FAIL.
- [ ] **Step 3:** Implement. In `cli.py` replace `os.makedirs(d)` over `plan.create` with `paths.ensure_mountpoint(*c)`.
- [ ] **Step 4:** Full suite → PASS (fix integration expectations that printed `create:` or relied on `-x` warnings).
- [ ] **Step 5:** Commit `feat(mounts): hides by host path, writable-tree mountpoint walk, override marks`.

---

### Task 5: Command line — subcommands, launch checks, `show`, `update`, `build`

**Files:**
- Create: `agtbox/configure.py` (shared pieces)
- Modify: `agtbox/cli.py`, `agtbox/install.py`, `agtbox/mounts.py` (delete `USER`)
- Test: `test/test_cli.py`, `test/test_configure.py`, `test/test_install.py`, `test/test_agtbox.py`

**Interfaces:**
- Consumes: `config.load_layers`, `config.default_home` (Task 3); `paths.first_symlink`, `paths.ensure_mountpoint` (Tasks 2, 4); `mounts.plan`, `Plan.overrides` (Task 4).
- Produces:
  - `cli.COMMANDS = ("update", "build", "show", "create", "add")`.
  - `cli.build_parser(sandbox_names, harness_names) -> argparse.ArgumentParser` — `add_subparsers(dest="command", required=True)`; a parent parser with `-s` (`dest="sandbox"`, choices) and `-p/--project` (`dest="project"`, default `None` → `os.getcwd()` at use). Harness subparsers and `show` take `-s -p`; `update` takes `-s -H/--home`; `build` takes `-s`; `create`/`add` take `-p -H -w -r -x -y` (`-w`/`-r`/`-x` append to `rw`/`ro`/`hide`). The harness subparser help says to pass harness args after `--`.
  - `configure.layer_entries(files, home: Home, sandbox, project_dir: str, skills_dir: str) -> list[Mount]` — moved from `cli`; built-in/sandbox/host/project/project-dir/skill only.
  - `configure.system_dsts(home: Home, sandboxes) -> list[str]` — `"/"` plus every `dst` of `home.mount_entries()` and of each sandbox's `mount_entries()` (every discovered sandbox class, instantiated).
  - `configure.check_config(files, home_base: str, project_dir: str, system: list[str]) -> None` — exits 1 listing every problem:
    1. `mounts.check_blocks` over `(project_dir, "project dir")`, `(home_base, "home")` and every host/project `(src, origin)` and `(dst, origin)`;
    2. every host/project `dst` that equals or contains an entry of `system` → `Error: <dst> (<file>) would replace the sandbox's <s>`;
    3. `paths.first_symlink` over the home base, every host/project `src` and every host/project hide that `lexists` → the spec's symlink message, `<what>` being `src of <dst>`, `hide` or `home`.
  - `configure.print_show(files, project_dir, home: Home, plan, env_names, out)` — prints the config files in use (each path, `(not present)` for a missing host file), `project: <dir>`, `home: <base> (<root>)`, the tree (`mounts.print_tree`), `env: NAME …` and `warning: …` lines.
  - `install.agt_env(packages: list[str], do_core: bool)`; `install.ensure_tools(ctx, sandbox)` (no `force`); `install.update_all(ctx, sandbox, packages)` — always core + the given packages.

Launch (`cli._launch(ns, extra, sandboxes, harnesses)`), in order:
1. `project_dir = realpath(ns.project or os.getcwd())`; the project config must exist, else the verbatim unconfigured error (exit 1).
2. `files = config.load_layers(...)`; `project.home` missing → `Error: <file>: no home set; this config predates agtbox.py create. Remove it and run agtbox.py create.`
3. `home = Home(project.home)`; `check_config(files, project.home, project_dir, system_dsts(...))`.
4. macOS podman home check (unchanged text).
5. `plan` / install plan (built-in + sandbox, no hides) as today; print warnings.
6. `core.ensure_agent_box()`, `core.ensure_placeholders()`, `home.prepare(harness.skills_dir)`, `ensure_mountpoint` for `plan.create`.
7. env, `RunContext`, `sandbox.prepare`, skel copy + `chmod` in `finally`, `ensure_tools`, `harness.run`. No config file is written.

`show`: same steps 1–5 without the harness's skill (`skills_dir=""`); unconfigured → print `<dir> is not configured for Agent Box` to stdout, exit 1. Creates nothing.
`update`: home = `realpath(ns.home)` else `config.default_home`; print `Agent Box: updating the toolchain in <root>` to stderr; macOS check; install plan; `ensure_agent_box`, `home.prepare()`, `sandbox.prepare`, `update_all` with every discovered harness's packages. Reads no project config.
`build`: `resolve_sandbox(ns.sandbox, …).rebuild()`.
Anything after `--` for a non-harness command → `parser.error("arguments after -- are only for a harness")` (exit 2).
`create`/`add` dispatch to a stub that exits 1 `not implemented` until Task 6.

- [ ] **Step 1: Write the failing tests.**
  - `test/test_cli.py`: `test_commands_and_harnesses_do_not_collide` (`set(COMMANDS).isdisjoint(discover_harnesses())`); `test_harness_subparser_flags` (`["claude", "-s", "bwrap", "-p", "/x"]` → `command == "claude"`, `project == "/x"`); `test_old_top_level_flags_are_gone` (`["-a", "/x", "claude"]`, `["claude", "-w", "/x"]`, `["claude", "-u"]` each exit 2); `test_each_subcommand_has_its_own_help` (`["show", "-h"]` exits 0); keep `CtrlC` and `SkeletonChmod` (the latter writes a project config with `home` first and calls `["bash", "-p", app]`).
  - `test/test_configure.py`: `test_check_config_refuses_symlinked_src` (message contains `"is a symlink (in src of"` and `"agtbox.py add"`); `test_check_config_refuses_symlinked_home`; `test_check_config_refuses_dst_over_system_mount` (`dst` of `/usr`, `/` and `HOME` each refused); `test_dst_inside_system_mount_allowed` (`~/data`); `test_blocks_apply_to_dst` (host config block `/secret`, `dst="/secret"`).
  - `test/test_install.py`: update the `agt_env`/`ensure_tools` tests to the new signatures; `test_update_all_installs_core_and_every_package`.
  - `test/test_agtbox.py`: add `LauncherTest.configure(rw=(), ro=(), hide=(), home=None, project=None)` that writes the project config JSON for `self.app` directly (`home` defaults to `realpath(self.base)`; entries `{"dst": p, "src": p}`) and run launches with `cwd=self.app` or `-p`. Convert every launch using `-a/-w/-r/-x/-H` to `configure(...)`; `-u` → `update`; `-b` → `build`; `--print-mounts` → `show`. New: `test_launch_without_config_fails_and_creates_nothing` (rc 1, the verbatim error, no `~/.agent-box`); `test_launch_from_subdir_of_configured_project_is_refused` (error names the resolved subdir); `test_symlinked_src_refused_at_launch`; `test_symlinked_home_refused_at_launch`; `test_symlink_planted_in_home_mountpoint_refused` (`root/data -> /` with a `~/data` mapped mount); `test_show_unconfigured_exits_1`; `test_show_prints_layers_and_overrides`; `test_update_needs_no_project_config`. Drop tests of launch-time flags that have no new equivalent (`test_flag_order_does_not_matter`, `test_clustered_flags`, `test_same_path_v_and_r_is_an_error` moves to a `configure()` duplicate-dst case).
- [ ] **Step 2:** Run the suite → the new tests FAIL.
- [ ] **Step 3:** Implement `configure.py` pieces, the parser, `_launch`, `show`, `update`, `build`, the install changes; delete `USER`, the launch-time skeleton writes and `-H`/`-a` resolution.
- [ ] **Step 4:** Full suite → PASS. Also `./bin/agtbox.py -h`, `./bin/agtbox.py claude -h`, `./bin/agtbox.py show` (in an unconfigured dir → the message, exit 1).
- [ ] **Step 5:** Commit `feat(cli): subcommands; launches check configured paths instead of resolving them`.

---

### Task 6: `create` and `add`

**Files:**
- Modify: `agtbox/configure.py`, `agtbox/cli.py`
- Test: `test/test_configure.py`, `test/test_agtbox.py`

**Interfaces:**
- Consumes: `config.write_new`, `config.to_text`, `config.default_home`, `core.replace_file` (`mode=0o600`), `configure.check_config`/`layer_entries`/`system_dsts`/`print_show`, `mounts.plan`.
- Produces:
  - `configure.requested(ns) -> tuple[list[dict], list[dict], list[str], Optional[str]]` — `rw`, `ro` entries as `{"dst": tilde(abspath(p)), "src": realpath(p)}`, hides as `realpath(p)`, home as `realpath(ns.home)` or `None`. `tilde(path)` writes `~/…` (or `~`) when under `core.HOME`.
  - `configure.run_create_add(ns, sandboxes) -> None` — `sandboxes` is the discovered classes, used only for `system_dsts`. `create`/`add` start no sandbox and don't create or prepare the home; launches and `update` do that.

Flow (`ns.command` is `create` or `add`):
1. `project_dir = realpath(ns.project or os.getcwd())`; `create` with an existing project file → `Error: <dir> is already configured (<file>). Use agtbox.py add, or edit the file.`; `add` without one → the unconfigured error.
2. Build the new project data: `create` starts from `SKELETON` with `home = requested home or config.default_home(...)` (as a plain absolute path); `add` starts from the raw JSON of the existing file (other keys kept as they are) and sets `home` only when `-H` is given.
3. Validate, collecting every error before exiting 1: each `src` exists (`os.path.exists`); under `add`, each new `dst` not already in the project's `rw`/`ro`; then parse the new data with `config.parse(..., kind="project")` and run `check_config` (with `system_dsts` over every discovered sandbox class) and `mounts.plan` over built-in + host + project dir + the new project, with **no sandbox layer and no skill**: the sandbox is chosen at launch (`-s`), so sandbox-specific mountpoint errors are reported there. A home that doesn't exist yet is fine: its mountpoints just land in `Plan.create`.
4. Preview to stdout: `Project: <dir>`, `Config: <file>`, then each added `rw|ro  <dst> → <src>` with `  (through a symlink)` when `expanduser(dst) != src`, `hide <path>` (+ `  (does not exist yet; nothing is hidden until it does)`), `home: <old> → <new>` when it changes, `will create the host config <path>` when missing, every `plan.overrides` entry whose winner is a new entry (`<dst> overrides <layer> <kind>`), every `plan.warnings` line.
5. `-y` → print the verbatim warning to stderr. Else if `not sys.stdin.isatty()` → `Error: no terminal to confirm on; rerun with -y to apply without confirmation.`, exit 1. Else `input("Apply these changes? [y/N] ")`; only `y`/`yes` (case-insensitive) applies; `EOFError` → treated as no; anything else → `Nothing changed.`, exit 1.
6. Write: `core.ensure_agent_box()`; `home.ensure_private_tree(core.AGENT_BOX, ["config"])`; host skeleton via `write_new` (ignore `FileExistsError`); `create` → `write_new(project_file, data)` (`FileExistsError` → the already-configured error); `add` → `core.replace_file(dirname, basename, to_text(data), 0o600)`.
7. Print the `show` output for the project.

- [ ] **Step 1: Write the failing tests.**
  - `test/test_configure.py`: `test_requested_resolves_and_tildes` (a symlinked dir under a fake `core.HOME` → `dst` is `~/link`, `src` the real path); `test_preview_marks_mapped_entries` (`"(through a symlink)"` present only for the mapped one); `test_nonexistent_hide_warned_in_preview`.
  - `test/test_agtbox.py` (subprocess, stdin `DEVNULL` unless noted): `test_create_with_y_writes_0600_and_prints_warning` (stderr has the verbatim `-y` line, file mode `0o600`, its `home` absolute, `show` output on stdout); `test_create_without_tty_or_y_writes_nothing` (rc 1, neither host nor project config exists); `test_create_prompt_no_and_eof_write_nothing` (in-process `cli.main`, `sys.stdin.isatty` patched to `True`, `input` patched to return `"n"`, then to raise `EOFError`); `test_create_twice_refused`; `test_add_without_config_refused`; `test_add_duplicate_dst_refused`; `test_add_keeps_unrelated_keys` (hand-added `env` survives); `test_create_then_launch_succeeds` (create `-w` a symlinked dir, launch: the bind is `realpath` → `abspath` dst); `test_create_refuses_missing_src`; `test_create_refuses_blocked_dst`; `test_ctrl_c_at_prompt_exits_130_writes_nothing` (in-process, `input` patched to raise `KeyboardInterrupt`).
- [ ] **Step 2:** Run → FAIL.
- [ ] **Step 3:** Implement; replace the Task 5 stub.
- [ ] **Step 4:** Full suite → PASS. Manual: in a scratch dir, `./bin/agtbox.py create -w <symlinked dir>` (answer `n`, then rerun and answer `y`), `./bin/agtbox.py show`, `./bin/agtbox.py bash -- -c 'pwd; ls <dst>'` under bwrap.
- [ ] **Step 5:** Commit `feat(configure): create and add with a confirmed preview`.

---

### Task 7: README and bundled skill

**Files:**
- Modify: `README.md`, `skills/agent-box/SKILL.md`

- [ ] **Step 1:** README: replace the flag table and examples with the six command forms from the spec; a "Configuring a project" section (`create`/`add`, `-y`, the `{"dst","src"}` shape, symlinks resolved once and refused at launch, how to fix a refusal, `show` and its override marks); update the layers list (no command-line layer), hides (host paths), the block section (`dst` checked too), the opencode `-a` mention → `-p`, and the file map (`configure.py`, `paths.py`). State that old configs must be recreated.
- [ ] **Step 2:** SKILL.md: mounts are configured outside the sandbox with `agtbox.py create/add`, an agent can't add one; `show` lists them; remove any `-a/-w/-r/-x/-u` mentions.
- [ ] **Step 3:** `git grep -n -e '--print-mounts' -e ' -a ' -e '-u/--update' README.md skills/` → only intentional hits. Commit `docs: mapped mounts and subcommands`.

---

### Task 8: CLAUDE.md (last)

**Files:**
- Modify: `CLAUDE.md`

- [ ] **Step 1:** Revise: the command synopsis and flag notes; the `cli.main()` orchestration paragraph (subcommands, launch steps from Task 5); the config-layers/planner paragraph (entry shape, layers without `USER`, hides by host path, writable-tree mountpoint walk, overrides, `check_config`, no `realpath` at launch except built-in hides); delete the `agtbox/resolve.py`/trusted-symlink text if present; the rationale moved out of source comments; the accepted residuals from the spec; `-a` → `-p`, `app_dir` → `project_dir`.
- [ ] **Step 2:** Full suite → PASS. Commit `docs(claude): mapped mounts`.
- [ ] **Step 3:** Push `mapped-mounts` and open the PR against `main` (one PR for the whole change), noting that `symlink-mounts` can be deleted once it merges.
