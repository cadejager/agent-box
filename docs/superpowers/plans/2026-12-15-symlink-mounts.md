# Symlink-aware mount requests Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Resolve `-r`/`-w`/config mount requests through symlinks by owner trust (root-owned links followed, others placed as links), protect hides/blocks through symlinks, and never write on the host outside Agent Box's own storage.

**Architecture:** A new resolver (`agtbox/resolve.py`) turns each request into a bind or a link `Mount` before planning. The planner (`agtbox/mounts.py`) plans binds and links together, maps hides through binds, checks links, and lists the mountpoints/links to create inside owned storage. Host-side creation (`agtbox/symlinks.py`) is fd-based and no-follow; bwrap adds `--perms 0500 --dir` for throwaway parents; podman places links with the in-container bootstrap.

**Tech Stack:** Python 3.9+ stdlib, `unittest`, ruff (CI), bubblewrap, rootless podman.

**Spec:** `docs/superpowers/specs/2026-12-15-symlink-mounts-design.md`

## Global Constraints

- Branch `symlink-mounts` (PR #63, base `main`); **new commits only, no force-push**. Commit identity `caidejager <chris.ai.dejager@gmail.com>`; messages end with `Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>` (heredoc, no backticks in `-m`).
- Stdlib only; Python 3.9 compatible (no `match`, no `X | Y` types at runtime).
- `agtbox/symlinks.py` also runs inside the podman container via `python3 -I -c`: it stays stdlib-only and imports nothing from `agtbox`.
- The core never names a harness. Source comments say what, not why; rationale goes in CLAUDE.md (revised last).
- Host writes only in owned storage: `Home.root`, `home.tmp_dir`, `core.AGENT_BOX`, repo `container/certs/`.
- Trusted link = link `st_uid == 0` **and** its directory `st_uid == 0` and `mode & 0o022 == 0`.
- Link loop limit: 40 links per request.
- Created folders on the way to a mount: `0o500`; created file mountpoint: `0o400`; existing modes untouched.
- New built-in blocks (plain, not `/*`): `~/.local`, `~/.config`, `~/.cache`.
- Error messages for links name the request (flag or config file), the link, its owner, and what to do (e.g. "mount `<target>` directly").
- Tests: links the tests create are owned by the test user, so they are untrusted; trusted links come from a `trusted=` stub. Tests that rely on real ownership are `skipIf(os.geteuid() == 0)`. Temp trees that may hold 0500 dirs are cleaned with a helper that `chmod -R u+w`s before `rmtree`.
- Every task ends green: `python3 -m unittest discover -s test` and `ruff check .` (ruff pinned in `.github/workflows/lint.yml`; install that version with `uv tool install ruff==<ver>` if missing).

## Review Focus

1. Request paths with `.`/`..`/trailing `/`/relative form (`-r ../x/`) → normalized lexically against cwd before the walk; same result as the absolute form. (Task 1)
2. A root link whose target is missing (`/pe` re-pointed to an arch that isn't there) → a bind with a missing source: `ro` warning, `rw` error — never a crash. (Task 1)
3. Link target text with spaces/newlines/leading `-` → passed only as argv elements and shown with `repr` in `--print-mounts`. (Tasks 3b, 6)
4. Two launches on one home placing the same link/mountpoint concurrently → the second sees an identical link or existing dir and proceeds. (Task 5)
5. Two requests through the same untrusted link (`-r ~/dots/a -r ~/dots/b`) → one link entry, not a "given twice" error. (Task 2)

---

### Task 1: The resolver

**Files:**
- Create: `agtbox/resolve.py`
- Modify: `agtbox/mounts.py` (`Mount` gains fields only; `requested_mount` stays until Task 2)
- Test: `test/test_resolve.py` (new)

**Interfaces:**
- Produces:
  - `Mount` gains `want: Optional[str] = None` (a link's requested `rw`/`ro`) and `host: Optional[str] = None` (a link's own host path). For `kind="symlink"`, `src` is the link text.
  - `resolve.is_trusted(path: str, lstat=os.lstat) -> bool`
  - `resolve.resolve_request(path: str, kind: str, layer: int, origin: str, trusted=None) -> Mount` — `trusted=None` means `is_trusted`, looked up at call time. Returns a bind `Mount(dst, kind, src=host_path, layer, origin)` or a link `Mount(dst, "symlink", src=text, layer, origin, want=kind, host=link_host_path)`. Raises `SystemExit("Error: ...")` naming `origin` on a loop (>40 links) or an untrusted link inside a trusted link's target.

- [ ] **Step 1: Write the failing tests** in `test/test_resolve.py`. Fixture: `T = realpath(mkdtemp())`; real dirs/links; `r(p) = resolve_request(p, "ro", USER, "-r", trusted=lambda x: x in TRUSTED)`.

```python
def test_plain_path_is_a_bind_at_the_same_path(self):
    self.assertEqual(r(f"{T}/a/b"), Mount(f"{T}/a/b", "ro", f"{T}/a/b", USER, "-r"))

def test_trusted_link_last_binds_its_target_at_the_link_path(self):
    # T/pe -> T/mnt/pe/arch (trusted)
    self.assertEqual(r(f"{T}/pe"), Mount(f"{T}/pe", "ro", f"{T}/mnt/pe/arch", USER, "-r"))

def test_trusted_link_mid_path_keeps_the_typed_path(self):
    self.assertEqual(r(f"{T}/pe/proj6"), Mount(f"{T}/pe/proj6", "ro", f"{T}/mnt/pe/arch/proj6", USER, "-r"))

def test_untrusted_link_is_placed_with_its_text(self):
    # T/mnt/pe/arch/proj5 -> /elsewhere (untrusted), reached through trusted T/pe
    self.assertEqual(r(f"{T}/pe/proj5/src"),
                     Mount(f"{T}/pe/proj5", "symlink", "/elsewhere", USER, "-r",
                           want="ro", host=f"{T}/mnt/pe/arch/proj5"))

def test_relative_text_is_made_absolute_when_a_trusted_link_was_crossed(self):
    # T/mnt/pe/arch/rel -> ../shared ; r(f"{T}/pe/rel").src == f"{T}/mnt/pe/shared"
def test_relative_text_is_kept_when_no_link_was_crossed(self):
    # T/d/rel -> ../x ; r(f"{T}/d/rel").src == "../x"
def test_untrusted_link_inside_a_trusted_target_is_refused(self):
    # trusted T/t -> T/u/x where T/u is an untrusted link → SystemExit, message contains "-r" and f"{T}/u"
def test_link_loop_is_refused(self):
    # trusted T/l1 -> T/l2 and T/l2 -> T/l1 → SystemExit
def test_dotdot_inside_a_trusted_target_is_physical(self):
    # trusted T/k -> T/a/../b where T/a is a trusted link -> T/deep/x ; physical ".." gives T/deep/b
    # (lexical would give T/b) → r(f"{T}/k").src == f"{T}/deep/b"
def test_request_path_is_normalized_lexically(self):          # Review Focus 1
    # chdir(T); r("a/./b/../b/") == r(f"{T}/a/b")
def test_missing_target_of_a_trusted_link_gives_a_missing_bind(self):   # Review Focus 2
    # trusted T/gone -> T/nope → Mount(f"{T}/gone", "ro", f"{T}/nope", USER, "-r")
def test_file_mid_path_gives_a_missing_bind(self):
    # r(f"{T}/file/x") == Mount(f"{T}/file/x", "ro", f"{T}/file/x", USER, "-r")

# is_trusted with a fake lstat (SimpleNamespace(st_uid=..., st_mode=...)):
def test_trusted_needs_root_link_and_root_unwritable_dir(self):
    # (link uid 0, dir uid 0 mode S_IFDIR|0o755) → True
    # link uid 1000 → False; dir uid 1000 → False; dir 0o775 → False; dir 0o1777 → False
@skipIf(os.geteuid() == 0, "needs a non-root test user")
def test_own_links_are_not_trusted(self):
    # a real link made by the test → False
```

- [ ] **Step 2: Run** `python3 -m unittest test.test_resolve -v` → FAIL (`ModuleNotFoundError: agtbox.resolve`).

- [ ] **Step 3: Implement `agtbox/resolve.py`.** `is_trusted`: lstat the link and `os.path.dirname(path)`; the rule from Global Constraints. `resolve_request` walk:

```
trusted = trusted or is_trusted
path = os.path.abspath(path)                    # lexical, against cwd
dst, host, links = "/", "/", 0
for part in components(path):
    dst = join(dst, part); cand = join(host, part)
    if not islink(cand): host = cand; continue
    if not trusted(cand):
        text = os.readlink(cand)
        if not isabs(text) and dirname(cand) != dirname(dst):
            text = normpath(join(dirname(cand), text))
        return Mount(dst, "symlink", text, layer, origin, want=kind, host=cand)
    host, links = _follow(cand, trusted, links, origin)   # physical walk of the target
return Mount(dst, kind, host, layer, origin)
```

`_follow(link, trusted, links, origin) -> (host, links)`: count +1 (>40 → SystemExit); walk the target text's components from `/` (absolute) or `dirname(link)` (relative); `.` skip, `..` → `dirname(host)`; a link component must be trusted (else SystemExit naming the origin, the link and its owner) and recurses. Missing/non-dir components are just appended.

- [ ] **Step 4: Run** `python3 -m unittest test.test_resolve -v` → PASS; full suite → PASS (nothing uses the resolver yet).

- [ ] **Step 5: Commit** `feat(mounts): resolve requests through symlinks by owner trust`.

---

### Task 2: Wire the resolver in; blocks; toolchain blocks

**Files:**
- Modify: `agtbox/cli.py` (`layer_entries`, the `requests` list), `agtbox/mounts.py` (delete `requested_mount`; dedupe identical links in `_same_layer_dupes`), `config.json`
- Test: `test/test_mounts.py`, `test/test_agtbox.py`

**Interfaces:**
- Consumes: `resolve.resolve_request` (Task 1).
- Produces: `layer_entries` emits resolver output for host/project/user `rw`/`ro`; `check_blocks(requests, blocks, *, links=())` keeps its signature — `requests` holds `(e.dst, origin)` **and** `(e.src, origin)` for each resolved bind; `links` the resolved link entries. `_same_layer_dupes` merges identical link entries (same layer, `dst`, `src`) into one, with `want="rw"` if either asked for rw.

- [ ] **Step 1: Failing tests / test updates.**
  - Rewrite the three PR #63 tests in `test_mounts.py` that call `requested_mount` (`test_link_copy_checks_its_name_and_leaves_its_target_to_bind_checks`, `test_mount_through_symlink_plans_only_the_first_link`, `test_link_already_visible_through_a_parent_bind`) to build entries with `resolve_request(..., trusted=...)`; their planner expectations are settled in Task 3b, so here assert only the resolver output and the block check.

```python
# test_mounts.Blocks
def test_block_on_a_symlinked_path_protects_its_real_path_and_above(self):
    # T/blk -> T/real ; Block(f"{T}/blk") refuses (f"{T}/real", "-r") and (str(T), "-r"); allows f"{T}/real/x"
def test_request_through_a_trusted_link_to_a_blocked_path_is_refused(self):
    # trusted T/al -> T/blocked ; m = resolve_request(f"{T}/al", ...) ;
    # check_blocks([(m.dst, "-r"), (m.src, "-r")], [Block(f"{T}/blocked", False, "c")]) → SystemExit
def test_identical_links_in_one_layer_are_merged(self):        # Review Focus 5
    # two link entries USER dst T/dots src "x" want ro / want rw → one entry, want "rw", no SystemExit

# test_agtbox
def test_toolchain_dirs_are_blocked(self):
    # -r ~/.config → rc != 0, "blocked" in err ; -r ~/.config/x (exists) → rc == 0
@skipUnless(os.path.islink("/bin") and os.lstat("/bin").st_uid == 0, "needs a root-owned /bin link")
def test_real_root_owned_link_is_followed_end_to_end(self):
    # -r /bin/sh --print-mounts bash → a line binding /usr/bin/sh at /bin/sh (or `-r /bin` → /usr/bin at /bin)
```

- [ ] **Step 2: Run** `python3 -m unittest test.test_mounts test.test_agtbox -v` → new tests FAIL.
- [ ] **Step 3: Implement.** `layer_entries`: `mounts.requested_mount(...)` → `resolve.resolve_request(...)`; delete `requested_mount`. `_main`: `requests += [(e.dst, e.origin), (e.src, e.origin)]` for resolved binds; `links` = resolved links. Add the three blocks to `config.json` after `"~"`.
- [ ] **Step 4: Run** full suite → PASS.
- [ ] **Step 5: Commit** `feat(cli): resolve mount requests; block the home's toolchain dirs`.

---

### Task 3a: `Plan` fields, skill skip, tree output

**Files:**
- Modify: `agtbox/mounts.py` (`Plan`, `_missing_mountpoints`, `plan`, `print_tree`), `agtbox/cli.py`
- Test: `test/test_mounts.py`, `test/test_agtbox.py`

**Interfaces:**
- Produces:
  - `Plan(mounts: list, warnings: list, links: tuple = (), mountpoints: tuple = ())` — `create` and `home_links` are removed. `links`: `(link, parent)` pairs to place host-side inside owned storage; `mountpoints`: `(entry, parent)` pairs whose mountpoint lies inside owned storage (not `BUILTIN`/`SKILL` entries).
  - `plan(entries, own_roots, hidden_dir, hidden_file, *, link_roots=())` — `link_roots` = owned storage mounted in the sandbox (`[home.root, home.tmp_dir]`).
  - `_shows(e, sandbox_path, host_path) -> bool`: `e` is a non-hidden `rw`/`ro` bind at/above `sandbox_path` and `realpath(join(e.src, relpath(sandbox_path, e.dst))) == realpath(host_path)`; `_shows_host(e, p)` becomes `_shows(e, p, p)`.

- [ ] **Step 1: Failing tests / test updates.**
  - `test_mounts.Tree` (constructs `Plan(create=...)`), and the asserts at `test_mounts.py:262` and `:282` on `p.create` → use the new fields.
  - `test_mounts.py:268` (skill under a host bind → `p.create`) becomes `test_skill_under_a_host_bind_is_skipped_with_a_warning` (no skill entry in `p.mounts`, a warning naming the missing dir).
  - `test_symlink_in_private_storage_is_planned_without_a_bind` → assert `p.links` instead of `p.home_links`, and mount the link target (`M(f"{T}/cfg", "ro", layer=HOST)`) so Task 3b's checks pass later.

```python
def test_mountpoint_in_owned_storage_is_listed(self):
    # parent BUILTIN rw T/h <- OWN ; USER ro T/h/x <- T/cfg → p.mountpoints == ((entry, parent),)
def test_missing_mountpoint_in_host_bind_is_an_error_nothing_created(self): ...
# test_agtbox:
def test_print_mounts_shows_created_dirs(self):
    # -r ~/rofile (host file) → a "create: ~/rofile (0400)" line ; missing folders on the way each get "(0500)"
```

- [ ] **Step 2: Run** → FAIL.
- [ ] **Step 3: Implement.** `_missing_mountpoints`: mountpoint inside `link_roots` and not `BUILTIN`/`SKILL` → `mountpoints`; missing inside a host bind → a `SKILL` entry is dropped with warning `"the bundled skill isn't mounted: {mp} doesn't exist inside {parent.dst}"`, anything else is an error. Keep the PR's "would mount through a symlink" error for now (removed in Task 5). `print_tree`: `create: <path> (0500|0400)` for each missing folder on the way and the mountpoint itself (lstat on the host path at print time). `cli._main`: drop `for d in plan.create`; pass `link_roots=[home.root, home.tmp_dir]`; still place `plan.links` with the existing `symlinks.place` call.
- [ ] **Step 4: Run** full suite → PASS.
- [ ] **Step 5: Commit** `refactor(mounts): plan lists owned-storage mountpoints; skip the skill under a host bind`.

---

### Task 3b: Plan links with binds; link checks

**Files:**
- Modify: `agtbox/mounts.py` (`plan`, `_plan_links`, new `_check_link`)
- Test: `test/test_mounts.py`, `test/test_agtbox.py`

**Interfaces:**
- Consumes: link `Mount`s with `want`/`host` (Task 1), `_shows` (Task 3a).
- Produces: `_check_link(link, binds, warnings, errors) -> None`. Sandbox target = text if absolute else `normpath(join(dirname(link.dst), text))`; host target = `realpath(join(dirname(link.host), text))`; covering bind = nearest planned bind at/above the sandbox target. Not `_shows(cover, sandbox_target, host_target)` → error "target not visible"; `want == "rw"` and cover `ro` → error naming the target to mount rw; `want == "ro"` and cover `rw` → warning.

- [ ] **Step 1: Failing tests** (fixtures always mount the link target unless the test is about it not being visible):

```python
def test_bind_wins_over_a_link_at_the_same_path(self): ...
def test_link_shown_by_a_bind_is_dropped(self):
    # bind T/pe <- T/mnt/pe/arch ; target bind T/elsewhere ro ; link T/pe/proj5 host T/mnt/pe/arch/proj5
    # text T/elsewhere → p.mounts has no symlink entry
def test_same_plan_whatever_the_request_order(self): ...
def test_link_target_not_visible_is_an_error(self):            # "not visible", names the link and its owner
def test_dropped_link_still_checked(self):
    # project bind T/src/proj rw ; link T/src/proj/.git -> T/cfg (host same) ; T/cfg not mounted → SystemExit "not visible"
def test_rw_link_into_read_only_target_is_an_error(self): ...
def test_ro_link_into_rw_target_warns(self): ...
def test_link_with_mounts_beneath_it_is_an_error(self): ...     # PR's existing check, kept
def test_link_at_or_above_a_builtin_home_mountpoint_is_refused(self):
    # link at T/h/.claude while a SKILL entry is at T/h/.claude/skills/agent-box → SystemExit
def test_print_mounts_link_text_is_repr(self): ...               # Review Focus 3
```

- Update `test_mount_through_symlink_plans_only_the_first_link` (dangling target → now "not visible") and `test_agtbox.test_configured_symlink_is_copied_into_the_private_home` (add `-r <self.ro>` so the target is visible).
- `test_agtbox`: `test_planted_link_to_hidden_path_is_never_bound` — the `.git -> ~/.ssh` regression: `app/.git -> <home>/.ssh` (mkdir it), `-a app -r app/.git --print-mounts bash` → rc != 0, `"not visible"` in stderr, no `ro` line for `<home>/.ssh`. `skipIf(os.geteuid() == 0)`.

- [ ] **Step 2: Run** → FAIL.
- [ ] **Step 3: Implement** in `plan`, in order: `_same_layer_dupes` → storage-mount protection (existing) → drop links whose `dst` equals a bind's `dst` → `_resolve_hides` → `_highest_per_path` → `_nothing_inside_hides` → `_missing_sources` → `_plan_links` (keeps "mounts beneath it"; refuses a link at/above a `BUILTIN`/`SKILL` entry's `dst` inside a link root; "shown by a bind" uses `_shows(parent, link.dst, link.host)`; runs `_check_link` for every link, placed or dropped) → `_missing_mountpoints`.
- [ ] **Step 4: Run** full suite → PASS.
- [ ] **Step 5: Commit** `feat(mounts): plan links with binds and check where they point`.

---

### Task 4: Hides through symlinks and binds; `-a` vs hides

**Files:**
- Modify: `agtbox/mounts.py` (`_resolve_hides`, new `_check_hidden`, `plan`)
- Test: `test/test_mounts.py`, `test/test_agtbox.py`

**Interfaces:**
- Consumes: `_shows` (Task 3a).
- Produces:
  - `_resolve_hides`: for each hide whose host object exists, `obj = realpath(h)`; a placeholder goes at every sandbox position where a visible bind `e` shows `obj` (`obj` at/below `realpath(e.src)` → position `normpath(join(e.dst, relpath(obj, realpath(e.src))))`, kept only if `_shows(_nearest(visible, pos), pos, obj)`). Placeholder type (dir/file) from `obj`. Never placed at a symlink form. `-x` through a symlink no longer errors.
  - `_check_hidden(entries, hides) -> None`, called right after `_highest_per_path`, with `hides` = the **raw** hide entries (no visibility condition). Forms of a hide = `{normpath(h), realpath(h)}` (existing paths only). For each non-hidden entry `e` (binds and links): refused if `e.dst` or (for binds) `realpath(e.src)` is at/below a form — **unless** `e.dst` is a form, `e.layer > hide.layer` and `e.layer != PROJECT_DIR`.

- [ ] **Step 1: Failing tests.**

```python
def test_hide_is_mapped_through_a_bind_with_a_different_source(self):
    # bind T/users/chris <- T/nfs/chris ; hide T/nfs/chris/.ssh → placeholder at T/users/chris/.ssh
def test_hide_on_a_symlink_hides_the_real_object_only(self):
    # hide T/lnk (-> T/cfg dir), bind T visible → placeholder (dir) at T/cfg ; none at T/lnk ;
    # a bind with src T/cfg/gh → SystemExit
def test_request_reaching_a_hide_through_a_root_link_is_refused(self):
    # USER bind dst T/alias src T/cfg/gh ; HOST hide T/cfg/gh → SystemExit
def test_link_entry_at_or_below_a_hide_is_refused(self): ...
def test_exact_path_in_a_higher_layer_overrides_the_hide(self):   # existing behaviour kept
def test_project_dir_never_overrides_a_hide(self):
    # PROJECT_DIR bind at the hide path → SystemExit (even though it wins the same-path contest)
def test_project_dir_above_a_hide_applies_the_hide(self): ...
def test_cli_hide_through_a_symlink_hides_the_real_path(self):    # replaces "-x through a symlink errors"
```

`test_agtbox` (`skipIf(os.geteuid() == 0)` where links are involved):
- `test_project_dir_on_a_hidden_path_is_refused` (`-a ~/.aws` after creating it → rc != 0);
- `test_project_dir_through_a_link_to_a_hidden_path_is_refused` (`app/sub -> ~/.ssh`, `-a app/sub` → rc != 0);
- `test_project_dir_inside_a_block_is_allowed` and `test_project_dir_through_own_link_opens_at_real_path` (`lnk -> app`, `-a lnk` → `--chdir <app>`).

- [ ] **Step 2: Run** → FAIL.
- [ ] **Step 3: Implement** as in Interfaces.
- [ ] **Step 4: Run** full suite → PASS.
- [ ] **Step 5: Commit** `feat(mounts): hides protect the real object behind symlinks and binds`.

---

### Task 5: Host-side creation in owned storage

**Files:**
- Modify: `agtbox/symlinks.py`, `agtbox/cli.py`, `agtbox/mounts.py` (remove the "would mount through a symlink" error now that creation deletes such links)
- Test: `test/test_symlinks.py` (new; the PR's `place` tests move here)

**Interfaces:**
- Consumes: `Plan.links`, `Plan.mountpoints` (Task 3a).
- Produces:
  - `symlinks.place(root: str, rel: str, target: str, *, rootfs_only: bool = False) -> bool` — `False` = skipped (rootfs mode only); host mode raises `OSError` on a non-link in the way.
  - `symlinks.ensure_mountpoint(root: str, rel: str, is_dir: bool) -> None`
  - Shared walk: missing parent → `mkdir(0o500)`; a parent that is a symlink → host mode: `unlink` then `mkdir(0o500)`; rootfs mode: skip with warning. Creating inside a parent without `u+w`: `fchmod` it `| 0o200`, create, restore its mode.
  - Final name, host mode: identical link → keep; other symlink → unlink then create; mountpoint present with the right type → keep; wrong type, or a non-link in the way of a link → `OSError`. Rootfs mode: any existing entry other than an identical link (real entry or a different image symlink) → skip with warning.

- [ ] **Step 1: Failing tests** (`test/test_symlinks.py`, real files under a temp root):

```python
def test_created_parents_are_0500_and_file_mountpoint_0400(self): ...
def test_existing_dir_mode_is_untouched(self): ...
def test_symlink_in_the_way_of_a_mountpoint_is_deleted(self): ...
def test_symlinked_parent_is_deleted_not_followed(self):
    # root/a -> outside ; ensure_mountpoint(root, "a/b", True) → outside/b not created; root/a is a 0500 dir
    # (replaces the PR's test_private_symlink_destination_does_not_follow_an_existing_parent_link)
def test_stale_link_is_replaced(self): ...
def test_identical_link_is_kept(self): ...                        # Review Focus 4
def test_real_file_in_the_way_of_a_link_is_an_error(self): ...
def test_creating_under_a_0500_parent_restores_its_mode(self): ...
def test_rootfs_mode_skips_a_real_entry_or_other_link(self): ...
```

- Replace `test_mounts.test_cannot_bind_through_a_previously_copied_private_symlink` with a launcher test: a symlink planted at a home mountpoint is gone after launch and nothing was created at its old target.

- [ ] **Step 2: Run** `python3 -m unittest test.test_symlinks -v` → FAIL.
- [ ] **Step 3: Implement**; in `cli._main` after `home.prepare(...)`: each `(e, parent)` in `plan.mountpoints` → `ensure_mountpoint(parent.src, relpath(e.dst, parent.dst), os.path.isdir(e.src))`; each `(link, parent)` in `plan.links` → `place(parent.src, relpath(link.dst, parent.dst), link.src)`; `OSError` → `sys.exit(f"Error: cannot create {e.dst} ({e.origin}): {err}")`. Remove the planner's "would mount through a symlink" error.
- [ ] **Step 4: Run** full suite → PASS.
- [ ] **Step 5: Commit** `feat(home): create mountpoints and links in owned storage without following links`.

---

### Task 6: Sandbox rendering

**Files:**
- Modify: `agtbox/sandboxes/bwrap.py`, `agtbox/symlinks.py` (`__main__`), `agtbox/sandboxes/podman.py` (only if the bootstrap call changes)
- Test: `test/test_sandboxes.py`

**Interfaces:**
- Consumes: planned `symlink` entries; `place(..., rootfs_only=True)` (Task 5).
- Produces: `bwrap.parent_dirs(mounts: list) -> list[str]` — every ancestor (excluding `/`) of every entry's `dst` that is neither an entry `dst` nor at/below a `rw`/`ro`/`dev`/`proc` entry, deduplicated, parent first. `Bwrap.base_args` emits `["--perms", "0500", "--dir", d]` for each before `mount_args`. `symlinks.bootstrap(pairs, root="/") -> None` (places each with `rootfs_only=True`, prints `Agent Box: warning: …` on a skip); `__main__` calls it then `execvp`.

- [ ] **Step 1: Failing tests.**

```python
def test_bwrap_parent_dirs_only_uncovered_parents_first(self):
    # entries /usr ro, /mnt/a/proj rw, /h rw, /h/x ro, link /pe/proj5 → ["/mnt", "/mnt/a", "/pe"]
def test_bwrap_perms_dirs_precede_mounts(self):
    # argv has "--perms","0500","--dir","/mnt" before "--bind","/mnt/a/proj","/mnt/a/proj"
def test_bwrap_link_text_is_one_argv_element(self):             # Review Focus 3
    # Mount("/alias","symlink","-x y\nz") → ["--symlink", "-x y\nz", "/alias"]
def test_bootstrap_warns_and_skips_a_real_entry(self):
    # bootstrap([("/var", "x")], root=<temp with a real var/ dir>) → stderr has "warning"; no exception
```

- [ ] **Step 2: Run** → FAIL.
- [ ] **Step 3: Implement** as in Interfaces.
- [ ] **Step 4: Run** full suite → PASS. Real bwrap smoke tests (bwrap is installed here):
  - `./bin/agtbox.py -s bwrap -r /var/log bash -- -c 'stat -c "%a %n" /var; touch /var/x'` → `500 /var`; `touch` fails "Permission denied".
  - A link under an uncovered parent needs a user-owned link outside `$HOME` and `/tmp`, which can't be made here without root; that case is covered by `test_bwrap_parent_dirs_only_uncovered_parents_first` and `test_bwrap_link_text_is_one_argv_element`.
  Record the output in the commit body.
- [ ] **Step 5: Commit** `feat(sandboxes): read-only throwaway parents in bwrap; podman skips links over image entries`.

---

### Task 7: Docs and final verification

**Files:**
- Modify: `README.md` (mount rules: trusted/untrusted links with the `/pe` example; hides/blocks opposite sides; `-a` refusal; toolchain blocks; deleting a home needs `chmod -R u+w` first because of 0500 folders; replace the `-r ~/.config` example), `skills/agent-box/SKILL.md` (one line: folders created to reach a mount are read-only), `CLAUDE.md` (architecture: resolver, trust rule, owned-storage writes, 0500/`--perms`, hide mapping, `Plan` fields; revised last), `TODO.md` (podman placeholder mountpoints for system dirs; `Home.prepare`'s `makedirs` of the `-H` parent writes outside owned storage — pre-existing).

- [ ] **Step 1:** Update the docs.
- [ ] **Step 2: Run** `python3 -m unittest discover -s test` and `ruff check .` → all pass.
- [ ] **Step 3: Commit** `docs: symlink-aware mounts`.
- [ ] **Step 4:** Push `symlink-mounts` (no force) and update PR #63's title/description; one fresh whole-branch reviewer (security focus) before reporting.
