# One Home per CPU Arch Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Replace the `<path>_<arch>` sibling mounts with one complete Agent Box home per CPU arch at `<configured home>/<arch>`.

**Architecture:** `config.resolve_home` keeps returning the realpath'd configured **base**. `Home` takes that base plus the arch and exposes `root = <base>/<arch>`, the only dir mounted at `$HOME`. Every per-arch path table, the arch binds and the host-path translation go away; `Home.prepare` checks both base and `<arch>` as private dirs.

**Tech Stack:** Python 3 stdlib, `unittest` (`python3 -m unittest discover -s test`).

**Spec:** `docs/superpowers/specs/2026-12-13-per-arch-home-design.md`

## Global Constraints

- Built-in `config.json` keeps `"home": "~/.agent-box/home"`; the real default home is `~/.agent-box/home/<arch>`.
- The arch is appended as a subdirectory to every home source alike: built-in, host/project config `home`, `-H`. Always appended, no "already ends in arch" special case.
- Arch = `core.ARCH` (host `uname -m`, `arm64` → `aarch64`).
- No migration code and no notice.
- Base and `<arch>` are each: created 0700, a real dir (not a symlink), owned by us, not group/world-writable — otherwise `SystemExit`.
- Block checks and the macOS "home under `$HOME`" check keep using the base (`home_root` in `cli.main`).
- `Home.id` = `core.path_id(self.base, "_")` (`home_<12 hex>` for the default): the `/tmp` dir and OpenCode master credentials are keyed on the base, shared by every arch of that base. The install stamp follows `root`.
- OpenCode network-filesystem per-project DB/locking is unchanged.
- Commits authored as `caidejager`; end messages with `Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>`.

## Review Focus

1. **Old-layout default home** — an existing `~/.agent-box/home` full of old files (`.local/bin_aarch64`, `.claude/`, …): launch must succeed, creating a fresh `aarch64/` beside them and ignoring the rest.
2. **`<arch>` is a symlink or a file** inside the base — refuse with the symlink / not-a-directory error; never mount through it.
3. **Base group/world-writable or foreign-owned** (e.g. `-H /shared/dir`) — refuse, even when `<arch>` itself is private.
4. **Two arches on one base** — distinct `root`, same `id`/`tmp_dir`; neither mounts the other's home.
5. **`--print-mounts`** shows `<base>/<arch>` as the `$HOME` source and no `_<arch>` entries.

Each has a test in Task 1.

---

### Task 1: Per-arch home subdirectory, per-arch binds removed

**Files:**
- Modify: `agtbox/home.py` (`Home`)
- Modify: `agtbox/core.py` (drop `PER_ARCH_PATHS` and its comment)
- Modify: `agtbox/harnesses/base.py`, `agtbox/harnesses/claude.py`, `agtbox/harnesses/pi.py` (drop `per_arch_paths`)
- Modify: `agtbox/cli.py` (`layer_entries`, `main`)
- Modify: `agtbox/install.py` (`ensure_tools`)
- Modify: `test/manual/podman_capture_timeout.py` (`Home(...)`, `prepare()` call)
- Test: `test/test_home.py`, `test/test_agtbox.py`, `test/test_sandboxes.py`, `test/test_harnesses.py`, `test/test_opencode.py`, `test/test_cli.py`

**Interfaces:**
- Produces:
  - `Home(base: str, arch: str = core.ARCH, sandbox_home: str = core.HOME)` — dataclass field `root` renamed to `base`.
  - `Home.root -> str` property: `f"{self.base}/{self.arch}"`.
  - `Home.id -> str`: `core.path_id(self.base, "_")` (was the root).
  - `Home.mount_entries() -> list[Mount]`: exactly `[Mount("/tmp", "rw", self.tmp_dir, BUILTIN, "built-in"), Mount(self.sandbox_home, "rw", self.root, BUILTIN, "built-in")]`.
  - `Home.host_path(sandbox_path: str) -> str`: `<sandbox_home>/<rel>` → `f"{self.root}/{rel}"`; anything outside `sandbox_home` returned unchanged.
  - `Home.prepare(skills_dir: str = "") -> None`.
  - `cli.layer_entries(files, home, sandbox, harness, app_dir, ns)` — `paths` parameter removed.
- Removed: `core.PER_ARCH_PATHS`, `Harness.per_arch_paths`, every `paths` argument.

- [ ] **Step 1: Rewrite `test/test_home.py` for the new layout**

Drop `P` and the per-arch tests (`test_host_path_maps_per_arch_and_plain`, `test_stamp_differs_by_arch`). `HomeCase.setUp`: `self.base = str(self.tmp / "home")`, `self.h = Home(base=self.base, arch="aarch64", sandbox_home="/home/u")`, `self.root = f"{self.base}/aarch64"`. Tests:

```python
def test_root_is_arch_subdir(self):
    self.assertEqual(self.h.root, f"{self.base}/aarch64")

def test_mount_entries(self):
    b = self.h.mount_entries()
    self.assertEqual([(x.src, x.dst, x.kind) for x in b], [
        (self.h.tmp_dir, "/tmp", "rw"), (self.root, "/home/u", "rw")])
    self.assertEqual({x.layer for x in b}, {BUILTIN})

def test_host_path(self):
    self.assertEqual(self.h.host_path("/home/u/.local/bin/claude"), f"{self.root}/.local/bin/claude")
    self.assertEqual(self.h.host_path("/usr/bin/bash"), "/usr/bin/bash")

def test_two_arches_one_base(self):                       # Review Focus 4
    x = Home(self.base, "x86_64", "/home/u")
    self.assertNotEqual(self.h.root, x.root)
    self.assertEqual(self.h.id, x.id)                     # /tmp + OpenCode keyed on the base
    self.assertEqual(self.h.tmp_dir, x.tmp_dir)
    self.assertNotIn(x.root, [m.src for m in self.h.mount_entries()])

def test_id(self):
    self.assertEqual(self.h.id, core.path_id(self.base, "_"))
    self.assertRegex(self.h.id, r"^home_[0-9a-f]{12}$")
```

`test_prepare_creates_layout`: after `self.h.prepare(".claude/skills")`, base and root are both mode 0700, `root/.ssh` is 0700, `root/.claude/skills/agent-box` is a dir, no `*_aarch64` entry exists anywhere under base; second `prepare()` is idempotent.

New prepare tests (tmp_dir patched as in the existing test):
- `test_prepare_old_layout_base` (Review Focus 1): pre-create base 0700 containing `.local/bin_aarch64/claude` and `.claude/settings.json`; `prepare()` succeeds, `root` exists, the old files are untouched.
- `test_prepare_refuses_arch_symlink` (Review Focus 2): base 0700, `os.symlink(other_dir, root)`; `prepare()` raises `SystemExit` whose message contains `"symlink"`.
- `test_prepare_refuses_arch_file` (Review Focus 2): `root` is a regular file → `SystemExit` containing `"not a directory"`.
- `test_prepare_refuses_writable_base` (Review Focus 3): base mode 0o777 with a 0700 `root` inside → `SystemExit` containing `"group- or world-writable"`.

Update the remaining `self.h.prepare(P, ...)` calls in the file to `prepare(...)` without `P`, and any `Home(root=...)` to `Home(base=...)` with paths adjusted to `self.root` for in-home assertions.

- [ ] **Step 2: Run them to verify they fail**

Run: `python3 -m unittest test.test_home -v`
Expected: FAIL / ERROR (`unexpected keyword argument 'base'`).

- [ ] **Step 3: Implement the new `Home` in `agtbox/home.py`**

Field `base`, `root` property, `id` from the base, `mount_entries()`, `host_path(sandbox_path)` per Interfaces. `prepare(skills_dir="")`: create `base` as today's root logic does (`makedirs` 0700, chmod if new), `check_private_dir(self.base, os.lstat(self.base))`, then `ensure_private_tree(self.base, [self.arch])` (creates `<arch>` 0700 and applies the same checks to it), then the existing `.ssh` / skill-dir / tmp-tree steps against `self.root`. Update docstrings (`mount_entries` no longer mentions per-arch siblings).

- [ ] **Step 4: Run `test_home` to verify it passes**

Run: `python3 -m unittest test.test_home -v`
Expected: all PASS.

- [ ] **Step 5: Remove the per-arch tables and thread the new signatures**

- `core.py`: delete `PER_ARCH_PATHS` and its comment.
- `harnesses/base.py`: delete `per_arch_paths` and its comment; `claude.py` and `pi.py`: delete their `per_arch_paths` and comments.
- `cli.py`: delete the `paths = …` line; `layer_entries(files, home, sandbox, harness, app_dir, ns)` calls `home.mount_entries()`; `home.prepare(harness.skills_dir)`. `Home(home_root)` stays (positional = base); `home_root` stays the base for blocks, the macOS check and the `own` list.
- `install.py` `ensure_tools`: drop `paths`; `home.host_path(core.STAMP)` / `home.host_path(harness.bin)`; reword the docstring (no "per-arch siblings").
- `test/manual/podman_capture_timeout.py`: `home.prepare()`.

- [ ] **Step 6: Update the other tests**

- `test_harnesses.py`: replace `test_per_arch_paths` with one asserting no harness class has a `per_arch_paths` attribute.
- `test_agtbox.py` `LauncherTest.setUp`: `self.base = self.home / ".agent-box/home"`, `self.root = self.base / ARCH`; seed `self.bindir = self.root / ".local/bin"` and `self.stamp = self.root / ".local/lib/agent-box.stamp"`; chmod both base and root 0700; `self.tmpdir = self.home_tmp(self.base)` (`Home(str(base)).tmp_dir`, unchanged helper). Every `f"{self.root}/{p}_{ARCH}"` assertion loop (bwrap/podman argv, mount order, install isolation, lines ~185, 219, 288, 308, 414–425, 848–854) is replaced by an assertion that no argv word contains `f"_{ARCH}"`. Any test that passes `-H <dir>` or writes a config `home` expects the mount source `<dir>/<ARCH>`.
- Add to `test_agtbox.py` (Review Focus 5): `--print-mounts claude` output contains `f"{self.root}"` as the `$HOME` source and no `f"_{ARCH}"`.
- `test_sandboxes.py`: `unit_home()` → `Home(base="/box", arch="aarch64", sandbox_home="/h")` and expected sources become `/box/aarch64`; `unit_ctx` builds `home.mount_entries()` with no paths; the `PER_ARCH_PATHS` loops (~474, 499, 545, 561) go, replaced by "no `_aarch64` in argv".
- `test_opencode.py` (lines ~93, 217, 711): `Home(root=…)` → `Home(base=…)`; host paths that used `box.root` stay `box.root` (now `<base>/x86_64`).
- `test_cli.py` line ~46: `Home(str(box)).tmp_dir` still valid (base positional); adjust any expectation of the mount source to `<box>/<ARCH>`.

- [ ] **Step 7: Run the full suite**

Run: `python3 -m unittest discover -s test`
Expected: `OK`. Also `grep -rn "PER_ARCH_PATHS\|per_arch_paths\|_{ARCH}\|_aarch64\"" agtbox test` finds only the new "no `_<arch>`" assertions.

- [ ] **Step 8: Commit**

```bash
git add agtbox test
git commit -m "feat(home): one home per CPU arch at <home>/<arch>; drop per-arch binds"
```

---

### Task 2: Docs

**Files:**
- Modify: `README.md`, `CLAUDE.md`, `skills/agent-box/SKILL.md`

**Interfaces:**
- Consumes: the layout from Task 1.

- [ ] **Step 1: README**

Layout tree: `home/` → `home/<arch>/   the default home for this arch (mounted at $HOME)`; the `<home>/` block becomes `<home>/<arch>/`, drop all seven `_<arch> →` lines and "(shared across arches)". `<home-id>` note unchanged (`home_<hash>` of the configured home's real path), plus: `/tmp` and OpenCode's saved logins are keyed on the configured home, so they are shared by all its arches. Replace the **Per-arch paths** bullet with: the configured home (`-H`, config `home`, default `~/.agent-box/home`) is a base; each CPU arch (`x86_64`, `aarch64`; macOS `arm64` = `aarch64`) gets its own complete home in `<home>/<arch>`, so a filesystem shared by different-arch nodes keeps separate toolchains **and** separate logins/config/sessions — log in once per arch; base and arch dir must both be private. HPC bullet (~line 361): same point, log in once per arch. Migration section: add one line that an old-layout `~/.agent-box/home` is not migrated; its old files sit beside `<arch>/` and can be removed by hand. The `<home-id>` python one-liner is unchanged. Built-in layer line (~211): "its per-arch dirs" removed.

- [ ] **Step 2: CLAUDE.md**

`-H` description: the base; real home `<base>/<arch>`. Replace the **Per-arch paths** bullet with the subdir model (root = `<base>/<arch>`, only root mounted, both levels private-checked, `Home.root` property, stamp follows root, `id` (so `/tmp` and the OpenCode master) from the base, blocks + macOS check use the base). Drop `per_arch_paths` from **Adding a harness** and the `<path>_<arch>` wording in the `STAMP`, opencode-storage ("arch-independent … per arch via the global `.cache`") and install paragraphs. Update the layer list (`BUILTIN` = home + `/tmp`).

- [ ] **Step 3: Skill**

`skills/agent-box/SKILL.md` line ~36: the home is per CPU arch — a machine of another arch sharing this filesystem has its own separate home (toolchain, config and logins).

- [ ] **Step 4: Check for leftovers**

Run: `grep -rn "_<arch>\|per.arch\|per_arch" README.md CLAUDE.md skills`
Expected: only lines describing the new `<home>/<arch>` model.

- [ ] **Step 5: Commit**

```bash
git add README.md CLAUDE.md skills/agent-box/SKILL.md
git commit -m "docs: one Agent Box home per CPU arch"
```

---

### Task 3: End-to-end check and PR

- [ ] **Step 1: Real launch under bwrap**

Run: `./bin/agtbox.py --print-mounts bash` then `./bin/agtbox.py -H "$(mktemp -d)" bash -- -c 'echo $HOME; ls -a ~'`
Expected: `$HOME` source `~/.agent-box/home/aarch64`; a fresh toolchain install into `<tmp>/aarch64`; no `_aarch64` mounts.

- [ ] **Step 2: Full suite + ruff**

Run: `python3 -m unittest discover -s test && ruff check .`
Expected: `OK`, no ruff findings.

- [ ] **Step 3: Push and open the stacked PR**

```bash
git push -u origin per-arch-home
gh pr create --base mount-ordering-hide --title "One Agent Box home per CPU arch" --body "…"
```

Body: summary, the accepted tradeoff (re-login per arch), no migration, test results; ends with `🤖 Generated with [Claude Code](https://claude.com/claude-code)`.
