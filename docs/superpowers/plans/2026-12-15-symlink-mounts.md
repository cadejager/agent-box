# Symlink-aware mount requests Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Resolve `-r`/`-w`/config mount requests through symlinks by owner trust (root-owned links followed, others placed as links), protect hides/blocks through symlinks, and never write on the host outside Agent Box's own storage.

**Architecture:** A new resolver (`agtbox/resolve.py`) turns each request into a bind or a link `Mount` before planning. The planner (`agtbox/mounts.py`) plans binds and links together, maps hides through binds, checks links, and lists the mountpoints/links to create inside owned storage. Host-side creation (`agtbox/symlinks.py`) is fd-based and no-follow; bwrap adds `--perms 0500 --dir` for throwaway parents; podman places links with the in-container bootstrap.

**Tech Stack:** Python 3.9+ stdlib, `unittest`, ruff (CI), bubblewrap, rootless podman.

**Spec:** `docs/superpowers/specs/2026-12-15-symlink-mounts-design.md`

## Global Constraints

- Branch `symlink-mounts` (PR #63, base `main`); **new commits only, no force-push**. Commit identity `caidejager <chris.ai.dejager@gmail.com>`; messages end with `Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>` (heredoc, no backticks in `-m`).
- Stdlib only; Python 3.9 compatible (no `match`, no `X | Y` types at runtime).
- The core never names a harness. Source comments say what, not why; rationale goes in CLAUDE.md (revised last).
- Host writes only in owned storage: `Home.root`, `home.tmp_dir`, `core.AGENT_BOX`, repo `container/certs/`.
- Trusted link = link `st_uid == 0` **and** its directory `st_uid == 0` and `mode & 0o022 == 0`.
- Link loop limit: 40 links per request.
- Created folders on the way to a mount: `0o500`; created file mountpoint: `0o400`; existing modes untouched.
- New built-in blocks (plain, not `/*`): `~/.local`, `~/.config`, `~/.cache`.
- Every task ends green: `python3 -m unittest discover -s test` and `ruff check .` (ruff pinned in `.github/workflows/lint.yml`; install that version with `uv tool install ruff==<ver>` if missing).

## Review Focus

1. Request paths with `.`/`..`/trailing `/`/relative form (`-r ../x/`) → normalized lexically against cwd before the walk; same result as the absolute form. (Task 1)
2. A root link whose target is missing (`/pe` re-pointed to an arch that isn't there) → a bind with a missing source: `ro` warning, `rw` error — never a crash. (Task 1)
3. Link target text with spaces/newlines/leading `-` → passed only as argv elements and shown with `repr` in `--print-mounts`. (Tasks 5, 6)
4. Two launches on one home placing the same link/mountpoint concurrently → the second sees an identical link or existing dir and proceeds. (Task 5)
5. A component that is a regular file mid-path (`-r /etc/hostname/x`) → treated as a missing source, not an exception. (Task 1)

---

### Task 1: The resolver

**Files:**
- Create: `agtbox/resolve.py`
- Modify: `agtbox/mounts.py` (`Mount` gains fields; delete `requested_mount`)
- Test: `test/test_resolve.py` (new); delete the `requested_mount` uses in `test/test_mounts.py` (rewrite those three tests against `resolve_request` with a `trusted=` stub)

**Interfaces:**
- Produces:
  - `Mount` gains `want: Optional[str] = None` (a link's requested `rw`/`ro`) and `host: Optional[str] = None` (a link's own host path). For `kind="symlink"`, `src` is the link text.
  - `resolve.is_trusted(path: str, lstat=os.lstat) -> bool`
  - `resolve.resolve_request(path: str, kind: str, layer: int, origin: str, trusted=is_trusted) -> Mount` — a bind `Mount(dst, kind, src=host_path, layer, origin)` or a link `Mount(dst, "symlink", src=text, layer, origin, want=kind, host=link_host_path)`. Raises `SystemExit("Error: ...")` naming `origin` on a loop (>40 links) or an untrusted link inside a trusted link's target.

- [ ] **Step 1: Write the failing tests** in `test/test_resolve.py`. Fixture: `T = realpath(mkdtemp())`; build trees with real dirs/links; pass `trusted=lambda p: p in TRUSTED` where `TRUSTED` is a set of link paths.

```python
def test_plain_path_is_a_bind_at_the_same_path(self):
    self.assertEqual(resolve_request(f"{T}/a/b", "ro", USER, "-r", trusted=none),
                     Mount(f"{T}/a/b", "ro", f"{T}/a/b", USER, "-r"))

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
    # T/mnt/pe/arch/rel -> ../shared  ;  via T/pe/rel  → src f"{T}/mnt/pe/shared"
def test_relative_text_is_kept_when_no_link_was_crossed(self):
    # T/d/rel -> ../x  ;  r(f"{T}/d/rel").src == "../x"
def test_untrusted_link_inside_a_trusted_target_is_refused(self):
    # trusted T/t -> T/u/x where T/u is an untrusted link → SystemExit naming "-r"
def test_link_loop_is_refused(self):
    # trusted T/l1 -> T/l2, T/l2 -> T/l1 → SystemExit
def test_dotdot_inside_a_trusted_target_is_physical(self):
    # trusted T/k -> T/deep/a/../b  where T/deep/a is a real dir → src f"{T}/deep/b"
def test_request_path_is_normalized_lexically(self):          # Review Focus 1
    # chdir(T); r("a/./b/../b/") == r(f"{T}/a/b")
def test_missing_target_of_a_trusted_link_gives_a_missing_bind(self):   # Review Focus 2
    # trusted T/gone -> T/nope → Mount(f"{T}/gone", "ro", f"{T}/nope", ...)
def test_file_mid_path_gives_a_missing_bind(self):            # Review Focus 5
    # r(f"{T}/file/x") == Mount(f"{T}/file/x", "ro", f"{T}/file/x", ...)

# is_trusted with a fake lstat returning os.stat_result-like objects:
def test_trusted_needs_root_link_and_root_unwritable_dir(self):
    # (uid 0 link, dir uid 0 mode 0o755) → True
    # link uid 1000 → False; dir uid 1000 → False; dir 0o775 → False; dir 0o1777 → False
def test_own_links_are_not_trusted(self):
    # a real link made by the test (not running as root) → False
```

- [ ] **Step 2: Run** `python3 -m unittest test.test_resolve -v` → FAIL (`ModuleNotFoundError: agtbox.resolve`).

- [ ] **Step 3: Implement `agtbox/resolve.py`.** `is_trusted`: lstat the link and `os.path.dirname(path)`; the rule from Global Constraints. `resolve_request` walk:

```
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

`_follow(link, trusted, links, origin) -> (host, links)`: count +1 (>40 → SystemExit); walk the target text's components from `/` (absolute) or `dirname(link)` (relative); `.` skip, `..` → `dirname(host)`; a link component must be trusted (else SystemExit "… goes through untrusted symlink …") and recurses. Missing/non-dir components are just appended.

- [ ] **Step 4: Run** `python3 -m unittest test.test_resolve -v` → PASS.

- [ ] **Step 5: Commit** `feat(mounts): resolve requests through symlinks by owner trust`.

---

### Task 2: Wire the resolver in; blocks; built-in toolchain blocks

**Files:**
- Modify: `agtbox/cli.py` (`layer_entries`, the `requests` list), `config.json`
- Test: `test/test_mounts.py`, `test/test_agtbox.py`

**Interfaces:**
- Consumes: `resolve.resolve_request` (Task 1).
- Produces: `layer_entries` emits resolver output for host/project/user `rw`/`ro`; `check_blocks(requests, blocks, *, links=())` unchanged in signature — `requests` now holds `(e.dst, origin)` **and** `(e.src, origin)` for every resolved bind, `links` the resolved link entries.

- [ ] **Step 1: Failing tests.**

```python
# test_mounts.Blocks
def test_block_on_a_symlinked_path_protects_its_real_path_and_above(self):
    # T/blk -> T/real ; Block(f"{T}/blk") refuses (f"{T}/real", "-r") and (T, "-r"); allows f"{T}/real/x"

# test_agtbox
def test_toolchain_dirs_are_blocked(self):
    # -r ~/.config → rc != 0, "blocked" in err ; -r ~/.config/x (exists) → rc == 0
```

- [ ] **Step 2: Run** `python3 -m unittest test.test_mounts test.test_agtbox -v` → the new tests FAIL.

- [ ] **Step 3: Implement.** In `layer_entries` replace `mounts.requested_mount(...)` with `resolve.resolve_request(...)` (same arguments). In `_main`: `requests += [(e.dst, e.origin), (e.src, e.origin)]` for resolved binds; `links` = resolved `symlink` entries. Add the three blocks to `config.json` after `"~"`.

- [ ] **Step 4: Run** the full suite → PASS (fix any existing test that mounted `~/.config`/`~/.cache` itself by mounting a narrower path; `test_mounts.py:186` uses `-r ~/.cache` inside the planner only, not `check_blocks`, so it stays).

- [ ] **Step 5: Commit** `feat(cli): resolve mount requests; block the home's toolchain dirs`.

---

### Task 3: Plan links with binds; link checks; owned-storage mountpoints; skill skip

**Files:**
- Modify: `agtbox/mounts.py` (`Plan`, `_plan_links`, `_missing_mountpoints`, `plan`, `print_tree`)
- Modify: `agtbox/cli.py` (use the new `Plan` fields; drop `plan.create`)
- Test: `test/test_mounts.py`, `test/test_agtbox.py`

**Interfaces:**
- Consumes: link `Mount`s with `want`/`host` (Task 1).
- Produces:
  - `Plan(mounts: list, warnings: list, links: tuple = (), mountpoints: tuple = ())` — `create` is removed. `links`: `(link, parent)` pairs to place host-side inside owned storage; `mountpoints`: `(entry, parent)` pairs whose mountpoint is inside owned storage and must be created host-side (not `BUILTIN`/`SKILL` entries).
  - `plan(entries, own_roots, hidden_dir, hidden_file, *, link_roots=())` — `link_roots` = owned storage mounted in the sandbox (`[home.root, home.tmp_dir]`).
  - `_shows(e, sandbox_path, host_path) -> bool`: `e` is a non-hidden `rw`/`ro` bind at/above `sandbox_path` and `realpath(join(e.src, relpath(sandbox_path, e.dst))) == realpath(host_path)`. `_shows_host(e, p)` becomes `_shows(e, p, p)`.

- [ ] **Step 1: Failing tests** (`test_mounts.Planner`; links built directly as `Mount(..., "symlink", text, USER, "-r", want=..., host=...)`):

```python
def test_bind_wins_over_a_link_at_the_same_path(self): ...
def test_link_shown_by_a_bind_is_dropped(self):
    # bind T/pe <- T/mnt/pe/arch ; link T/pe/proj5 host T/mnt/pe/arch/proj5 → p.mounts == [bind]
def test_link_target_not_visible_is_an_error(self):            # "not visible"
def test_dropped_link_still_checked(self):
    # project bind T/src/proj rw ; link T/src/proj/.git -> T/cfg (host same) ; T/cfg not mounted → SystemExit "not visible"
def test_rw_link_into_read_only_target_is_an_error(self):     # message names the target to mount rw
def test_ro_link_into_rw_target_warns(self):                   # p.warnings mentions the link
def test_link_in_owned_storage_is_listed_not_rendered(self):  # p.links == ((link, parent),)
def test_mountpoint_in_owned_storage_is_listed(self):
    # parent BUILTIN rw T/h <- OWN ; USER ro T/h/x <- T/cfg → p.mountpoints == ((entry, parent),)
def test_missing_mountpoint_in_host_bind_is_an_error_nothing_created(self): ...
def test_skill_under_a_host_bind_is_skipped_with_a_warning(self):
    # replaces the old p.create == [.../skills/agent-box] test (test_mounts.py:268)
```

```python
def test_same_plan_whatever_the_request_order(self):
    # bind T/pe <- T/mnt/pe/arch + link T/pe/proj5 in both orders → equal p.mounts
```

Plus, in `test_agtbox` (links made by the test are owned by the test user, so untrusted):
`test_planted_link_to_hidden_path_is_never_bound` — the `.git -> ~/.ssh` regression: `app/.git -> <home>/.ssh` (mkdir it), `-a app -r app/.git --print-mounts bash` → rc != 0, `"not visible"` in stderr, no `ro` line for `<home>/.ssh`; and `test_print_mounts_shows_links_and_created_dirs` (link row `symlink  '<text>'`; a `create: ~/x (0500)` line).

- [ ] **Step 2: Run** `python3 -m unittest test.test_mounts test.test_agtbox -v` → new tests FAIL.

- [ ] **Step 3: Implement** in `mounts.plan`, in this order: `_same_layer_dupes` → storage-mount protection (existing) → drop links whose `dst` equals a bind's `dst` → `_resolve_hides` (Task 4 extends) → `_highest_per_path` → `_nothing_inside_hides` → `_missing_sources` → `_plan_links` (now also runs `_check_link(link, binds, warnings, errors)` for every link, placed or dropped, with sandbox target = text if absolute else `normpath(join(dirname(link.dst), text))` and host target = `realpath(join(dirname(link.host), text))`; "shown by a bind" uses `_shows(parent, link.dst, link.host)`) → `_missing_mountpoints` (inside `link_roots` and not `BUILTIN`/`SKILL` → `mountpoints`; missing inside a host bind → `SKILL` entry dropped with warning `"the bundled skill isn't mounted: {mp} doesn't exist inside {parent.dst}"`, else error). Remove the PR's realpath-through-symlink error in `_missing_mountpoints` (Task 5 deletes such links instead). `print_tree`: links from `p.links` merged in; `create: <path> (0500|0400)` for each mountpoint.
  In `cli._main`: drop `for d in plan.create`; pass `link_roots=[home.root, home.tmp_dir]`; the install plan call stays (it never has links).

- [ ] **Step 4: Run** full suite → PASS.

- [ ] **Step 5: Commit** `feat(mounts): plan links with binds and check where they point`.

---

### Task 4: Hides through symlinks and binds; `-a` vs hides

**Files:**
- Modify: `agtbox/mounts.py` (`_resolve_hides`, new `_check_hidden`)
- Test: `test/test_mounts.py`, `test/test_agtbox.py`

**Interfaces:**
- Consumes: `_shows` (Task 3).
- Produces: `_resolve_hides` places a placeholder at every sandbox position where a visible bind shows a hide form (`{normpath(h), realpath(h)}`, existing forms only); `_check_hidden(entries, hides)` refuses a non-hidden bind whose `src` is at/below a hide form, except when `e.dst` is a hide form, `e.layer > hide.layer` and `e.layer != PROJECT_DIR`.

- [ ] **Step 1: Failing tests.**

```python
def test_hide_is_mapped_through_a_bind_with_a_different_source(self):
    # bind T/users/chris <- T/nfs/chris (dst != src) ; hide T/nfs/chris/.ssh → placeholder at T/users/chris/.ssh
def test_hide_on_a_symlink_protects_both_forms(self):
    # hide T/lnk (-> T/cfg), bind T visible → placeholder at T/cfg ; a bind with src T/cfg/gh → SystemExit
def test_request_reaching_a_hide_through_a_root_link_is_refused(self):
    # bind dst T/alias src T/cfg/gh, hide T/cfg/gh (HOST) , bind layer USER → SystemExit ("through a symlink")
def test_exact_path_in_a_higher_layer_overrides_the_hide(self):  # existing behaviour kept
def test_project_dir_never_overrides_a_hide(self):
    # PROJECT_DIR bind at the hide path → SystemExit ; PROJECT_DIR bind above it → placeholder applied
def test_cli_hide_through_a_symlink_hides_the_real_path(self):
    # replaces the old "-x through a symlink errors" test
```

`test_agtbox`: `test_project_dir_on_a_hidden_path_is_refused` (`-a` = a dir the test hides with `-x`... use built-in hide: `-a ~/.aws` after creating it → rc != 0).

- [ ] **Step 2: Run** → FAIL.
- [ ] **Step 3: Implement** as in Interfaces; call `_check_hidden` right after `_highest_per_path` (it needs the applied hides, so `_resolve_hides` returns them as well, or `plan` filters `hidden=True` entries and keeps the hide's forms on them — builder's choice; keep it readable).
- [ ] **Step 4: Run** full suite → PASS.
- [ ] **Step 5: Commit** `feat(mounts): hides protect the real object behind symlinks and binds`.

---

### Task 5: Host-side creation in owned storage

**Files:**
- Modify: `agtbox/symlinks.py`, `agtbox/cli.py`
- Test: `test/test_mounts.py` (the existing `place` tests move to a new `test/test_symlinks.py`)

**Interfaces:**
- Consumes: `Plan.links`, `Plan.mountpoints` (Task 3).
- Produces:
  - `symlinks.place(root: str, rel: str, target: str, *, rootfs_only: bool = False) -> bool` — returns `False` (skipped) only in `rootfs_only` mode; host mode raises `OSError` on a non-link in the way.
  - `symlinks.ensure_mountpoint(root: str, rel: str, is_dir: bool) -> None`
  - Shared walk: missing parent → `mkdir(0o500)`; parent is a symlink → host mode: `unlink` it then `mkdir(0o500)`; rootfs mode: skip with warning. Creating inside a parent without `u+w`: `fchmod` it `| 0o200`, create, restore its original mode.
  - Final name, host mode: identical link → keep; other symlink → unlink then create; dir/file mountpoint present with the right type → keep; wrong type or non-link in the way of a link → `OSError`.

- [ ] **Step 1: Failing tests** (`test/test_symlinks.py`, real files under a temp root):

```python
def test_created_parents_are_0500_and_file_mountpoint_0400(self): ...
def test_existing_dir_mode_is_untouched(self): ...
def test_symlink_in_the_way_of_a_mountpoint_is_deleted(self):     # final component
def test_symlinked_parent_is_deleted_not_followed(self):
    # root/a -> outside ; ensure_mountpoint(root, "a/b", True) → outside/b not created; root/a is a 0500 dir
def test_stale_link_is_replaced(self): ...
def test_identical_link_is_kept(self): ...                        # Review Focus 4
def test_real_file_in_the_way_of_a_link_is_an_error(self): ...
def test_creating_under_a_0500_parent_restores_its_mode(self): ...
def test_rootfs_mode_skips_a_real_entry_and_returns_false(self): ...
```

- [ ] **Step 2: Run** `python3 -m unittest test.test_symlinks -v` → FAIL.
- [ ] **Step 3: Implement**; in `cli._main` after `home.prepare(...)`: for each `(e, parent)` in `plan.mountpoints` → `ensure_mountpoint(parent.src, relpath(e.dst, parent.dst), os.path.isdir(e.src))`; for each `(link, parent)` in `plan.links` → `place(parent.src, relpath(link.dst, parent.dst), link.src)`; `OSError` → `sys.exit("Error: cannot create {e.dst} ({e.origin}): {err}")`.
- [ ] **Step 4: Run** full suite → PASS.
- [ ] **Step 5: Commit** `feat(home): create mountpoints and links in owned storage without following links`.

---

### Task 6: Sandbox rendering

**Files:**
- Modify: `agtbox/sandboxes/bwrap.py`, `agtbox/symlinks.py` (`__main__`), `agtbox/sandboxes/podman.py` (only if the bootstrap call changes)
- Test: `test/test_sandboxes.py`

**Interfaces:**
- Consumes: planned `symlink` entries; `place(..., rootfs_only=True)` (Task 5).
- Produces: `bwrap.parent_dirs(mounts: list) -> list[str]` — every ancestor (excluding `/`) of every entry's `dst` that is neither an entry `dst` nor at/below a `rw`/`ro`/`dev`/`proc` entry, deduplicated, parent first. `Bwrap.base_args` emits `["--perms", "0500", "--dir", d]` for each, before `mount_args`.

- [ ] **Step 1: Failing tests.**

```python
def test_bwrap_parent_dirs_only_uncovered_parents_first(self):
    # entries /usr ro, /mnt/a/proj rw, /h rw, /h/x ro, link /pe/proj5 → ["/mnt", "/mnt/a", "/pe"]
def test_bwrap_perms_dirs_precede_mounts(self):
    # argv contains "--perms","0500","--dir","/mnt" before "--bind", "/mnt/a/proj"
def test_bwrap_link_text_is_one_argv_element(self):             # Review Focus 3
    # Mount("/alias","symlink","-x y\nz") → ["--symlink", "-x y\nz", "/alias"]
def test_podman_bootstrap_warns_and_skips_a_real_entry(self):
    # run symlinks.py's __main__ in-process against a temp root with rootfs_only patched to a temp dir
    # (or unit-test the loop extracted as `bootstrap(pairs, root="/")`): stderr has "warning", command still exec'd
```

- [ ] **Step 2: Run** → FAIL.
- [ ] **Step 3: Implement.** Extract the `__main__` loop into `bootstrap(pairs, root="/") -> None` (place each with `rootfs_only=True`, print `Agent Box: warning: …` to stderr on a skip); `__main__` calls it then `execvp`.
- [ ] **Step 4: Run** full suite → PASS. Then a real bwrap smoke test: `./bin/agtbox.py -r /var/log -s bwrap bash -- -c 'stat -c "%a %n" /var; touch /var/x'` → `500 /var` and `touch` fails with "Permission denied". Record the output in the commit body.
- [ ] **Step 5: Commit** `feat(sandboxes): read-only throwaway parents in bwrap; podman skips links over image entries`.

---

### Task 7: Docs and final verification

**Files:**
- Modify: `README.md` (mount rules: trusted/untrusted links with the `/pe` example; hides/blocks opposite sides; `-a` refusal; toolchain blocks and the fresh-home note; replace the `-r ~/.config` example), `skills/agent-box/SKILL.md` (one line: folders created to reach a mount are read-only), `CLAUDE.md` (architecture: resolver, trust rule, owned-storage writes, 0500/`--perms`, hide mapping, `Plan` fields; revised last), TODO.md if a deferred item (podman placeholder mountpoints) isn't there yet.

- [ ] **Step 1:** Update the docs.
- [ ] **Step 2: Run** `python3 -m unittest discover -s test` and `ruff check .` → all pass.
- [ ] **Step 3: Commit** `docs: symlink-aware mounts`.
- [ ] **Step 4:** Push `symlink-mounts` (no force) and update PR #63's title/description to the new behavior; one fresh whole-branch reviewer (security focus) before reporting.
