# OpenCode database layout: explicit config, no credential sync — Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Replace OpenCode's filesystem-detected per-project databases and credential sync with an explicit `opencode_db` config setting, a Linux NFS refusal when it is unset, and a commented starter `opencode.json`.

**Architecture:** A new config key flows from the config layers through `RunContext` into `Opencode.run`, which either execs (shared) or takes a per-project lock and waits (per-project). All credential copying (`opencode_store.py`, seed/push-back, `SignalGuard`, `capture` timeouts and podman cleanup) is deleted; `Sandbox.wait` and `Sandbox.capture` shrink to their remaining callers' needs.

**Tech Stack:** Python 3.9+ stdlib only, `unittest` (`python3 -m unittest discover -s test`).

**Spec:** `docs/superpowers/specs/2026-12-13-opencode-db-simple-design.md`

## Global Constraints

- Stdlib only; no new dependencies.
- Branch `opencode-db-simple`, stacked on `per-arch-home` (PR #56); commits as `caidejager`, ending with `Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>`.
- `opencode_db` values: `""` (unset), `"shared"`, `"per-project"`; anything else → `SystemExit` starting `Error: <file>:`.
- Network fstypes (Linux `stat -f -c %T`): `nfs`, `nfs4`, `lustre`, `gpfs`, `cifs`, `smb2`, `smb3`, `ceph`.
- No macOS detection; no `AGTBOX_OPENCODE_NETFS`; no Slurm/signal queueing.
- Host-side writes into the home never follow a symlink (`ensure_home_dir` for dirs, `O_NOFOLLOW`/`O_EXCL` for files).
- Full suite green after every task.

## Review Focus

- `opencode_db` set only in the project layer, or in both host and project → the highest layer (project) wins. Test in Task 1.
- Unset, and `stat` is missing or prints garbage, or the host is macOS → launches shared, prints nothing. Test in Task 2.
- A user-edited `opencode.json`, or a symlink planted at `opencode.json` or `.config/opencode` → never overwritten or followed. Tests in Task 4.
- Per-project mode where the harness exits non-zero or the setup command fails → exit status preserved, lock released, database untouched by the launcher. Test in Task 2.
- A lock left by a killed launcher → the existing duplicate-launch message with the `rm --` line (existing `LaunchLock` tests stay). Covered in Task 2.

---

### Task 1: `opencode_db` config key reaches the harness

**Files:**
- Modify: `agtbox/config.py`, `agtbox/context.py`, `agtbox/cli.py`
- Test: `test/test_config.py`

**Interfaces:**
- Produces: `config.OPENCODE_DB_VALUES = ("", "shared", "per-project")`; `ConfigFile.opencode_db: Optional[str]` (`None` when the file leaves it `""`/absent); `config.resolve_opencode_db(files) -> str` (highest layer's non-`None` value, else `""`); `RunContext.opencode_db: str = ""`, set by `cli.main` from `resolve_opencode_db(files)`.

- [ ] **Step 1: Write the failing tests** in `test/test_config.py`:

```python
def test_skeleton_shape(self):  # replace the existing one
    self.assertEqual(SKELETON, {"home": "", "opencode_db": "", "block": [],
                                "mounts": {"rw": [], "ro": [], "hide": []}})

def test_opencode_db_values(self):
    for value, want in (("", None), ("shared", "shared"), ("per-project", "per-project")):
        with self.subTest(value=value):
            self.assertEqual(parse(json.dumps({"opencode_db": value}), "f", "/h").opencode_db, want)

def test_opencode_db_bad_values_name_the_file(self):
    for text in ['{"opencode_db":"perproject"}', '{"opencode_db":1}', '{"opencode_db":null}']:
        with self.subTest(text=text), self.assertRaises(SystemExit) as cm:
            parse(text, "f.json", "/h")
        self.assertTrue(str(cm.exception.code).startswith("Error: f.json: opencode_db"))

def test_resolve_opencode_db_highest_layer_wins(self):
    f = lambda v: parse(json.dumps({"opencode_db": v}), "f", "/h")
    self.assertEqual(resolve_opencode_db([f(""), f(""), f("")]), "")
    self.assertEqual(resolve_opencode_db([f(""), f("shared"), f("")]), "shared")
    self.assertEqual(resolve_opencode_db([f(""), f("shared"), f("per-project")]), "per-project")
```

Also extend `test_skeleton_round_trips_to_empty` to assert `c.opencode_db is None`.

- [ ] **Step 2: Run, expect FAIL**

Run: `python3 -m unittest test.test_config -v`
Expected: FAIL (`opencode_db` unknown key / `resolve_opencode_db` missing).

- [ ] **Step 3: Implement.** In `config.py`: add `"opencode_db"` to `SKELETON` (after `home`) and `TOP_KEYS`; the field on `ConfigFile`; validation in `parse` with message `opencode_db: expected "", "shared" or "per-project", got <json>`; `resolve_opencode_db(files)`. In `context.py` add `opencode_db: str = ""`. In `cli.main`, pass `opencode_db=config.resolve_opencode_db(files)` when building `RunContext` (`files` is the `load_layers(create=False)` result already used by `resolve_home`).

- [ ] **Step 4: Run the full suite, expect PASS**

Run: `python3 -m unittest discover -s test`
Expected: OK (the `test_agtbox` skeleton test compares against `SKELETON`, so it follows).

- [ ] **Step 5: Commit**

```bash
git add agtbox/config.py agtbox/context.py agtbox/cli.py test/test_config.py
git commit -m "feat(config): opencode_db layout setting"
```

---

### Task 2: OpenCode harness uses the setting; credential sync removed

**Files:**
- Modify: `agtbox/harnesses/opencode.py` (rewrite `run`), `agtbox/locking.py` (Linux-only `filesystem_type`), `config.json` (drop the `~/.agent-box/opencode/*` block)
- Delete: `agtbox/opencode_store.py`, `test/test_opencode_store.py`
- Test: `test/test_opencode.py`, `test/test_agtbox.py` (`Tools` OpenCode tests)

**Interfaces:**
- Consumes: `RunContext.opencode_db` (Task 1); existing `launch_lock`, `LockHeld`, `lock_held_exit`, `replace_file`, `ensure_home_dir`, `Sandbox.run_setup`, `Sandbox.wait(ctx)` (call it with no `guard`).
- Produces: `opencode.project_id(app_dir) -> str` (moved, still `core.path_id(app_dir, "-")`); `opencode.NETWORK_FSTYPES` (constraint list); `opencode.check_not_network(data: Path) -> None` (raises `SystemExit` with the spec's message when `filesystem_type(data)` is in `NETWORK_FSTYPES`; `None` → returns); `locking.filesystem_type(path) -> Optional[str]` (Linux `stat` only; any other platform → `None`).

- [ ] **Step 1: Rewrite the tests.**
  - `test/test_opencode.py`: drop the macOS `FilesystemType` test and add `test_non_linux_is_unknown` (patch `sys.platform` to `"darwin"` → `None`, no subprocess run). Move the `ProjectId` tests from `test_opencode_store.py` here, importing `project_id` from `agtbox.harnesses.opencode`. In `SharedStorage`, drop every master/seed/export/merge/guard/override test and the `capture` stub; `launch()` takes `mode` (sets `ctx.opencode_db`) and `fstype`. Keep or adapt: data dir in the home, fresh data dir created before detection, symlinked data/projects dir refused, planted `.path` symlink replaced, host `OPENCODE_DB` not forwarded, different projects concurrent, same project blocked with owner message, symlinked project shares DB and lock. New:

```python
def test_unset_local_or_unknown_execs_shared(self):
    for fstype in ("ext2/ext3", "xfs", "tmpfs", None):
        # sandbox.method_calls == [run_setup(ctx), run(ctx)]; no OPENCODE_DB; no projects/; empty stderr

def test_unset_on_network_refuses_before_any_sandbox_command(self):
    for fstype in sorted(NETWORK_FSTYPES):
        # SystemExit; message contains str(self.data), fstype, '"opencode_db": "per-project"',
        # '"opencode_db": "shared"' and "~/.agent-box/config.json"; sandbox.method_calls == []

def test_shared_skips_detection(self):
    # mode "shared", filesystem_type patched -> assert_not_called(); run_setup then run

def test_per_project_skips_detection_and_uses_lock(self):
    # mode "per-project", filesystem_type not called; while sandbox.wait runs the lock exists;
    # exit code 7 propagated; OPENCODE_DB == f"projects/{pid}.db"; .path written; lock gone;
    # sandbox.run not called; sandbox.capture not called; lock path in stderr

def test_per_project_failure_releases_lock_and_leaves_database_alone(self):
    # run_setup raising OSError, and wait returning 1: lock released, <id>.db not created or removed by the launcher
```

  Delete the `NetworkLaunch` class (credential save on SIGTERM). Keep `LaunchLock` and its subprocess signal tests as they are.
  - `test/test_agtbox.py`: `test_opencode_storage_in_both_sandboxes` writes `{"opencode_db": "per-project"}` (or `"shared"`) into the host config at `<fake HOME>/.agent-box/config.json` instead of varying the `stat` stub, and asserts the same per-project or shared argv/env/`.path`/lock facts. Add a subtest: unset with the `stat` stub printing `nfs` → rc 1, message contains `opencode_db`, and the harness binary is not in argv. `test_opencode_nfs_lock_blocks_the_same_project_before_setup` sets `"per-project"` in the host config; import `project_id` from `agtbox.harnesses.opencode`.

- [ ] **Step 2: Run, expect FAIL**

Run: `python3 -m unittest test.test_opencode test.test_agtbox -v`
Expected: FAIL (`check_not_network` missing, `opencode_db` ignored).

- [ ] **Step 3: Implement.** `Opencode.run`:

```
data = ensure_home_dir(ctx.home.root, DATA_DIR)
if ctx.opencode_db == "": check_not_network(data)
if ctx.opencode_db != "per-project": return super().run(sandbox, ctx)
projects = ensure_home_dir(..., f"{DATA_DIR}/projects"); pid = project_id(ctx.app_dir)
try:
    with launch_lock(projects / f"{pid}.lock", ctx.app_dir):
        replace_file(<id>.path); append OPENCODE_DB; print DB and lock paths
        sandbox.run_setup(ctx); code = sandbox.wait(ctx)
except LockHeld as err: raise lock_held_exit(err) from None
raise SystemExit(code)
```

Refusal message (exact copy from the spec):

```
Agent Box: the OpenCode data directory {data} is on a network filesystem ({fstype}).
A shared OpenCode database there can be corrupted by launches on other nodes.
Set one of these in ~/.agent-box/config.json:
  "opencode_db": "per-project"   (one database per project; recommended)
  "opencode_db": "shared"        (one database; only if you never run two nodes at once)
```

Remove `NETFS_OVERRIDE`, `uses_network_path`, `CREDENTIAL_TIMEOUT`, `_seed`, `_push_back`, `_locked_run`, `warn` if unused, and the `opencode_store`/`SignalGuard`/`json`/`secrets` imports that become unused. In `locking.py` delete the macOS branch and the `re` import. Delete `opencode_store.py` and `test_opencode_store.py`. Remove `"~/.agent-box/opencode/*"` from `config.json`'s `block`.

- [ ] **Step 4: Run the full suite, expect PASS**

Run: `python3 -m unittest discover -s test && grep -rn "opencode_store\|NETFS\|credentials.json" agtbox test config.json`
Expected: OK; the grep prints nothing.

- [ ] **Step 5: Commit**

```bash
git add -A agtbox test config.json
git commit -m "feat(opencode): explicit database layout, NFS refusal; drop credential sync"
```

---

### Task 3: Shrink `Sandbox.wait` and `Sandbox.capture`

**Files:**
- Modify: `agtbox/sandboxes/base.py`, `agtbox/sandboxes/podman.py`
- Delete: `test/manual/podman_capture_timeout.py`
- Test: `test/test_sandboxes.py`

**Interfaces:**
- Consumes: nothing new. The remaining callers are `Opencode.run` → `wait(ctx)` and `cli.main` → `capture(ctx, SKEL_CMD)`.
- Produces: `Sandbox.wait(ctx) -> int` (same behaviour as today without a guard: SIGTERM/SIGHUP forwarded to the child, SIGINT given a Python no-op, handlers restored, 0.5 s poll, negative status → `128 + signum`); `Sandbox.capture(ctx, cmd) -> (int, str)` (no TTY via `build_run_argv(ctx, cmd, tty=False)`, stdin `/dev/null`, stdout captured with `encoding="utf-8", errors="replace"`, stderr passed through).

- [ ] **Step 1: Update the tests.** Delete the `Guard` class, the capture stdin/timeout/session/cleanup/`capture_argv` tests, and the podman `test_capture_containers_get_a_unique_name`, `test_harness_runs_are_not_named` and both `test_timeout_cleanup_*` tests. Rewrite `test_polls_so_a_signal_during_the_wait_is_forwarded_promptly` to fire the handler installed through a patched `signal.signal` (as `test_forwards_signals_…` does) instead of `guard._forward`. Keep:

```python
def test_capture_returns_status_and_stdout_without_tty(self): ...   # tty=False passed to build_run_argv
def test_capture_reads_devnull(self): ...
def test_capture_reports_nonzero_exit(self): ...
def test_capture_tolerates_invalid_utf8(self): ...
```

- [ ] **Step 2: Run, expect FAIL**

Run: `python3 -m unittest test.test_sandboxes -v`
Expected: the rewritten poll test fails (it no longer gets a `guard` argument). The other kept tests may already pass.

- [ ] **Step 3: Implement.** In `base.py`: delete `SignalGuard`, `CAPTURE_TIMEOUT_CODE`, `capture_argv`, `cleanup_after_timeout`, and the `nullcontext` import. `wait(ctx)` installs its three handlers itself (forward to the `Popen` child, restore in `finally`, also on spawn failure). `capture(ctx, cmd)` uses `subprocess.run`. In `podman.py`, delete `capture_argv`, `cleanup_after_timeout` and the `uuid` import if unused. Delete `test/manual/podman_capture_timeout.py`.

- [ ] **Step 4: Run the full suite, expect PASS**

Run: `python3 -m unittest discover -s test && grep -rn "SignalGuard\|cleanup_after_timeout\|capture_argv\|CAPTURE_TIMEOUT" agtbox test`
Expected: OK; the grep prints nothing.

- [ ] **Step 5: Commit**

```bash
git add -A agtbox test
git commit -m "refactor(sandboxes): drop SignalGuard and capture timeouts"
```

---

### Task 4: Starter `opencode.json`

**Files:**
- Modify: `agtbox/harnesses/opencode.py`
- Test: `test/test_opencode.py`

**Interfaces:**
- Consumes: `ensure_home_dir`.
- Produces: `opencode.STARTER_CONFIG: str` (exact text below); `opencode.write_starter_config(home_root: str) -> None`, called first in `Opencode.run` (both layouts, before detection).

- [ ] **Step 1: Write the failing tests** (class `StarterConfig`, using a temp home root):

```python
def test_written_once_0600_and_valid_after_stripping_comments(self):
    # missing -> written, mode 0o600; json.loads of the lines not starting with "//" (after lstrip),
    # with trailing commas absent, == {"$schema": "https://opencode.ai/config.json", "provider": {}}
def test_existing_file_is_never_touched(self):
    # pre-existing content "x" stays "x"
def test_planted_symlink_file_is_not_followed(self):
    # opencode.json -> outside target: target unchanged, no exception escapes
def test_symlinked_config_dir_is_refused(self):
    # .config/opencode -> outside dir: SystemExit (ensure_home_dir), nothing written outside
def test_run_writes_starter_in_every_layout(self):
    # for mode in ("", "shared", "per-project"): file exists after run (sandbox stub)
```

- [ ] **Step 2: Run, expect FAIL**

Run: `python3 -m unittest test.test_opencode -v`
Expected: FAIL (`write_starter_config` missing).

- [ ] **Step 3: Implement.** `write_starter_config`: `d = ensure_home_dir(home_root, ".config/opencode")`, then `os.open(d/"opencode.json", O_WRONLY|O_CREAT|O_EXCL|O_NOFOLLOW, 0o600)`; `FileExistsError` (which covers a planted symlink) → return. `STARTER_CONFIG` (exact):

```jsonc
{
  "$schema": "https://opencode.ai/config.json",
  // Written once by Agent Box; edit freely, it is never overwritten.
  // To add an OpenAI-compatible server (e.g. LiteLLM), uncomment the example and
  // fill it in. Keep each key in a 0600 file and point to it with {file:...}.
  "provider": {
    // "litellm": {
    //   "npm": "@ai-sdk/openai-compatible",
    //   "name": "LiteLLM",
    //   "options": {
    //     "baseURL": "https://litellm.example.com/v1",
    //     "apiKey": "{file:~/.config/opencode/litellm.key}"
    //   },
    //   "models": {
    //     "model-name": { "name": "Model name" }
    //   }
    // }
  }
}
```

- [ ] **Step 4: Run the full suite, expect PASS**

Run: `python3 -m unittest discover -s test`
Expected: OK.

- [ ] **Step 5: Manual check (needs network; skip if offline and say so).** With `@opencode/cli` installed in a scratch dir and `HOME` pointing at a scratch home holding `STARTER_CONFIG`: `opencode models --standalone` exits 0 and lists no `litellm/` model.

- [ ] **Step 6: Commit**

```bash
git add agtbox/harnesses/opencode.py test/test_opencode.py
git commit -m "feat(opencode): write a commented starter opencode.json"
```

---

### Task 5: Docs

**Files:**
- Modify: `README.md`, `CLAUDE.md`, `skills/agent-box/SKILL.md` (only if it mentions OpenCode credentials or locks)

- [ ] **Step 1: README.**
  - Replace the OpenCode storage section (around lines 74–115) with: the `opencode_db` setting (three values, a JSON example for `~/.agent-box/config.json`), the NFS refusal and what to set, per-project files (`.db`/`.path`/`.lock`) and lock recovery, and that browser logins are per project in per-project mode.
  - Add an `opencode.json` example with two LiteLLM providers (one literal `apiKey`, one `{file:…}` with `chmod 600`), the note that it is read on every launch, and one copy per arch home.
  - Remove the master-credentials text: lines ~110, 136 (the launcher bullet; only per-project OpenCode stays alive to release its lock), 137, 151, 171 (`/tmp` only), 187, 197, and the `~/.agent-box/opencode/*` row in the blocks table (~285).
- [ ] **Step 2: CLAUDE.md.**
  - Rewrite "OpenCode storage and network-filesystem locking" to the new behaviour.
  - Update the `cli.main()` orchestration sentence (default run vs per-project wait), the host-only `~/.agent-box/` bullet (no `opencode/<home-id>/`), the `Home.id` mention of OpenCode master credentials, and the `config.py` paragraph (`opencode_db` key, shape).
  - Delete the `SignalGuard`/`capture` timeout/podman cleanup paragraphs.
- [ ] **Step 3: Check for stale references**

Run: `grep -rn "master credential\|credentials.json\|SignalGuard\|NETFS\|auth export\|auth import\|cleanup_after_timeout" README.md CLAUDE.md skills docs/superpowers/specs/2026-12-13-*`
Expected: no hits outside the "Approaches"/"Removed" parts of the new spec.

- [ ] **Step 4: Commit**

```bash
git add README.md CLAUDE.md skills
git commit -m "docs: OpenCode database layout setting and starter config"
```

Then push the branch and open a PR with base `per-arch-home`.
