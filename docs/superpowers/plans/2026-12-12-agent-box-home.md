# One Agent Box Home Dir Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Replace the per-harness config binds, the tmpfs `$HOME` and the separate toolchain/cache dirs with one persistent, self-contained home dir mounted as the sandbox's `$HOME`, with tools at native paths and per-arch sibling remounts.

**Architecture:** A new `agtbox/home.py` models a home (host root, arch, id, `/tmp` dir, per-arch binds, host-path mapping, first-time setup). `cli.main` picks the home (`-H/--home`), runs path checks, prepares the home, and carries it on `RunContext`; the sandboxes mount the home at `$HOME` and its `/tmp` dir at `/tmp`, then the per-arch binds, the project, the launched harness's skill, `-w`, `-r`. Harnesses declare `skills_dir` and `per_arch_paths` instead of `binds`. The install script targets `~/.local` inside the sandbox.

**Tech Stack:** Python 3.9+ stdlib, `unittest`, bwrap, podman, bash install script.

**Spec:** `docs/superpowers/specs/2026-12-12-agent-box-home-design.md`

## Global Constraints

- Python 3.9 floor, stdlib only. Tests: `python3 -m unittest discover -s test`.
- The sandbox's `$HOME` path is the host user's `$HOME` path (`core.HOME`); only what's mounted there changes.
- Default home: `~/.agent-box/home/`. Flag: `-H PATH` / `--home PATH`, a full path, `realpath`'d.
- Host-only dir `~/.agent-box/` is never mounted into a sandbox. It holds `opencode/<home-id>/` (master credentials), `passwd`, `group`.
- `<home-id>` = sanitized basename of the home's realpath + `_` + first 12 hex of SHA-256 of the realpath.
- Global per-arch paths (home-relative): `.local/bin`, `.local/lib`, `.local/include`, `.local/share/uv`, `.cache`. Stored as `<path>_<arch>`, mounted rw over `<path>`.
- `<arch>` = host `os.uname().machine` normalized: `arm64` → `aarch64`; anything else unchanged.
- Pi's `per_arch_paths` = `(".pi/agent/npm", ".pi/agent/git", ".pi/agent/bin", ".pi/agent/tmp")`.
- `skills_dir`: claude `.claude/skills`; codex, opencode, pi `.agents/skills`; bash `""`. Skill mounted ro at `<sandbox home>/<skills_dir>/agent-box` for the launched harness only.
- Sandbox env base (`AGENT_ENV`): `HOME=<core.HOME>`, `PATH=<core.HOME>/.local/bin:/usr/bin:/bin`, `PIP_BREAK_SYSTEM_PACKAGES=1`. Nothing else from today's routing list.
- Sandbox `/tmp` = host `/tmp/<USERNAME>/agent-box/<home-id>` (Linux), `$TMPDIR/agent-box/<home-id>` (macOS, `sys.platform == "darwin"`). Every level below the base: created 0700; must be a real dir (not a symlink), owned by the invoking uid, mode `& 0o022 == 0`, else exit with an error naming the path.
- Home root and `<home>/.ssh` created mode 0700.
- Refused paths (exit 1 with a clear message): project/`-w`/`-r` equal to or an ancestor of `core.HOME` or `realpath(core.HOME)`, or equal to or an ancestor of any of `~/.agent-box/opencode`, `~/.agent-box/passwd`, `~/.agent-box/group`. `--home`: the same checks; on macOS with podman also any path not inside `core.HOME`.
- Skeleton: only when the home dir was just created, run inside the sandbox: `/bin/sh -c 'if [ -d /etc/skel ]; then cp -a /etc/skel/. "$HOME"/; fi'`; a non-zero exit warns and the launch continues.
- `omos` harness removed.
- No migration code.

## Review Focus

1. **A launch from `~` (cwd = `$HOME`, no `-a`)** must exit 1 before any sandbox runs, not mount the real home over the Agent Box home — test in Task 2 and Task 4.
2. **`--home` pointing at a fresh, not-yet-existing path** must create it (0700), copy the skeleton once, and launch; the second launch must not copy again — test in Task 4.
3. **A pre-existing `/tmp/<USERNAME>` owned by someone else or a symlink** must abort with the path in the message — test in Task 1.
4. **A path inside a per-arch path** (e.g. `~/.local/bin/claude`, `~/.cache/x`) must map to the `_<arch>` sibling on the host, while `~/.local/share/opencode` (not per-arch) maps straight through — test in Task 1.
5. **Two arches sharing one home**: an `x86_64` launch must not see `aarch64`'s stamp as its own — test in Task 1 (`host_path` of the stamp differs by arch).

---

### Task 1: Home model (`agtbox/home.py`) and core helpers

**Files:**
- Create: `agtbox/home.py`
- Modify: `agtbox/core.py` (add helpers/constants only; removals come in Task 4)
- Modify: `agtbox/opencode_store.py` (`project_id` delegates to `core.path_id`)
- Test: `test/test_home.py` (new), `test/test_core.py`

**Interfaces:**
- Produces in `agtbox/core.py`:
  - `normalize_arch(machine: str) -> str`
  - `path_id(path: str, sep: str) -> str` — `<sanitized basename of realpath><sep><12 hex sha256(realpath)>`; sanitize as `project_id` does today (`[^A-Za-z0-9._-]` → `_`, empty → `root`).
  - `ARCH = normalize_arch(os.uname().machine)` (replaces today's raw value)
  - `AGENT_BOX = f"{HOME}/.agent-box"`, `DEFAULT_HOME = f"{AGENT_BOX}/home"`
  - `PER_ARCH_PATHS = (".local/bin", ".local/lib", ".local/include", ".local/share/uv", ".cache")`
  - `STAMP = f"{HOME}/.local/lib/agent-box.stamp"` (sandbox path; `.local/lib` is per-arch)
- Produces in `agtbox/home.py`:
  - `SKEL_CMD: list[str]` (the exact command in Global Constraints)
  - `@dataclass class Home: root: str; arch: str = core.ARCH; sandbox_home: str = core.HOME`
    - `id -> str` (property) = `core.path_id(root, "_")`
    - `tmp_dir -> str` (property) per Global Constraints
    - `arch_binds(paths: Iterable[str]) -> list[core.Bind]` — one rw `Bind(f"{root}/{p}_{arch}", f"{sandbox_home}/{p}")` per path, in the given order
    - `host_path(sandbox_path: str, paths: Iterable[str]) -> str` — paths outside `sandbox_home` returned unchanged; under it, the longest matching per-arch prefix is rewritten to `<p>_<arch>`, else `root` + relative path
    - `prepare(paths: Iterable[str], skills_dir: str = "") -> bool` — create root (0700, parents) and return True iff it did not exist before; create each `<p>_<arch>` and `<p>` (parents); `<root>/.ssh` (0700); if `skills_dir`, the mountpoint `<root>/<skills_dir>/agent-box`; the private `/tmp` tree via `ensure_private_tree`
  - `ensure_private_tree(base: str, levels: list[str]) -> str` — creates/validates each level under `base` (not `base` itself), returns the full path; `SystemExit` with the offending path on any failed check
  - `username() -> str` — `pwd.getpwuid(os.getuid()).pw_name`

- [ ] **Step 1: Write the failing tests** in `test/test_home.py` and `test/test_core.py`:

```python
# test_core.py
def test_normalize_arch(self):
    self.assertEqual(core.normalize_arch("arm64"), "aarch64")
    self.assertEqual(core.normalize_arch("aarch64"), "aarch64")
    self.assertEqual(core.normalize_arch("x86_64"), "x86_64")

def test_path_id_shape(self):  # tmp dir named "my proj"
    pid = core.path_id(str(d), "_")
    self.assertRegex(pid, r"^my_proj_[0-9a-f]{12}$")
    self.assertEqual(core.path_id(str(d), "-")[:-13], "my_proj")

# test_home.py  (Home(root=..., arch="aarch64", sandbox_home="/home/u"))
def test_arch_binds(self):
    b = h.arch_binds([".local/bin", ".pi/agent/npm"])
    self.assertEqual([(x.src, x.dst, x.ro) for x in b], [
        (f"{root}/.local/bin_aarch64", "/home/u/.local/bin", False),
        (f"{root}/.pi/agent/npm_aarch64", "/home/u/.pi/agent/npm", False)])

def test_host_path_maps_per_arch_and_plain(self):
    P = core.PER_ARCH_PATHS
    self.assertEqual(h.host_path("/home/u/.local/bin/claude", P), f"{root}/.local/bin_aarch64/claude")
    self.assertEqual(h.host_path("/home/u/.local/share/uv/python", P), f"{root}/.local/share/uv_aarch64/python")
    self.assertEqual(h.host_path("/home/u/.local/share/opencode/x.db", P), f"{root}/.local/share/opencode/x.db")
    self.assertEqual(h.host_path("/usr/bin/bash", P), "/usr/bin/bash")

def test_stamp_differs_by_arch(self):
    a = Home(root, "aarch64", "/home/u"); x = Home(root, "x86_64", "/home/u")
    self.assertNotEqual(a.host_path("/home/u/.local/lib/agent-box.stamp", P),
                        x.host_path("/home/u/.local/lib/agent-box.stamp", P))

def test_prepare_creates_layout_and_reports_new(self):  # tmp_dir patched into self.tmp
    self.assertTrue(h.prepare(core.PER_ARCH_PATHS + (".pi/agent/npm",), ".claude/skills"))
    self.assertEqual(stat.S_IMODE(os.stat(root).st_mode), 0o700)
    self.assertEqual(stat.S_IMODE(os.stat(f"{root}/.ssh").st_mode), 0o700)
    for p in (".local/bin_aarch64", ".local/bin", ".cache_aarch64", ".cache",
              ".pi/agent/npm_aarch64", ".claude/skills/agent-box"):
        self.assertTrue(os.path.isdir(f"{root}/{p}"), p)
    self.assertFalse(h.prepare(core.PER_ARCH_PATHS))   # second call: not new

def test_tmp_dir_linux_and_darwin(self):
    with mock.patch.object(sys, "platform", "linux"):
        self.assertEqual(h.tmp_dir, f"/tmp/{username()}/agent-box/{h.id}")
    with mock.patch.object(sys, "platform", "darwin"), mock.patch.dict(os.environ, {"TMPDIR": "/var/folders/x/T/"}):
        self.assertEqual(h.tmp_dir, f"/var/folders/x/T/agent-box/{h.id}")

def test_private_tree_creates_0700(self):
    p = ensure_private_tree(str(base), ["u", "agent-box", "id"])
    for sub in ("u", "u/agent-box", "u/agent-box/id"):
        self.assertEqual(stat.S_IMODE(os.stat(base / sub).st_mode), 0o700)

def test_private_tree_rejects_symlink_and_loose_mode(self):
    (base / "u").symlink_to(other)
    with self.assertRaises(SystemExit) as cm: ensure_private_tree(str(base), ["u"])
    self.assertIn(str(base / "u"), str(cm.exception))
    # and: an existing level with mode 0o777 -> SystemExit naming it
    # (owner check: mock os.lstat's st_uid != os.getuid() -> SystemExit)
```

- [ ] **Step 2: Run** `python3 -m unittest test.test_home test.test_core -v` — expect import errors / failures for the new names.
- [ ] **Step 3: Implement** the core helpers and `agtbox/home.py` per Interfaces. `opencode_store.project_id(app_dir)` becomes `core.path_id(app_dir, "-")` (same output as today; its existing tests must still pass).
- [ ] **Step 4: Run** `python3 -m unittest discover -s test` — new tests pass, nothing else regresses.
- [ ] **Step 5: Commit** `feat: Home model for a persistent Agent Box home dir`.

---

### Task 2: Path checks

**Files:**
- Modify: `agtbox/core.py`
- Test: `test/test_core.py`

**Interfaces:**
- Consumes: `core.AGENT_BOX`.
- Produces:
  - `HOST_ONLY = (f"{AGENT_BOX}/opencode", f"{AGENT_BOX}/passwd", f"{AGENT_BOX}/group")`
  - `check_mount_paths(paths: Iterable[str]) -> None` — `SystemExit` (exit code 1, message `Error: refusing to mount <path>: …`) when a path is equal to or an ancestor of `HOME`, `realpath(HOME)`, or any `HOST_ONLY` entry. "Ancestor" by path components.
  - `check_home_path(home: str, sandbox_name: str) -> None` — the same checks on `home`; plus, when `sys.platform == "darwin"` and `sandbox_name == "podman"`, `SystemExit` if `home` is not inside `HOME`.

- [ ] **Step 1: Write the failing tests** (HOME is a temp dir via `fresh_core`):

```python
def test_check_mount_paths_refuses_home_ancestors_and_host_only(self):
    for bad in (home, home.parent, "/", f"{home}/.agent-box", f"{home}/.agent-box/opencode"):
        with self.assertRaises(SystemExit): c.check_mount_paths([str(bad)])

def test_check_mount_paths_allows_inside_home_and_other_homes(self):
    c.check_mount_paths([f"{home}/src/proj", f"{home}/.agent-box/home", f"{home}/.config"])

def test_component_not_prefix(self):
    c.check_mount_paths([f"{home}x"])          # /tmp/.../homex is not an ancestor

def test_check_home_path_darwin_podman_outside_home(self):
    with mock.patch.object(sys, "platform", "darwin"):
        with self.assertRaises(SystemExit): c.check_home_path("/opt/h", "podman")
        c.check_home_path("/opt/h", "bwrap")   # only podman is restricted
```

- [ ] **Step 2: Run** `python3 -m unittest test.test_core -v` — fail.
- [ ] **Step 3: Implement** both functions in `core.py`.
- [ ] **Step 4: Run** the full suite — pass.
- [ ] **Step 5: Commit** `feat: refuse mounts that would expose the real home or host-only files`.

---

### Task 3: Install script targets `~/.local`

**Files:**
- Modify: `agtbox/releases.py`, `agtbox/install.py`
- Test: `test/test_releases.py`, `test/test_install.py`

**Interfaces:**
- Consumes: `core.HOME`, `core.STAMP`.
- Produces:
  - `Release` gains `keep: tuple = ()` and `clean: tuple = ()` (tree mode only). node: `dest="${AGT_PREFIX}"`, `keep=("bin", "include", "lib", "share")`, `clean=("lib/node_modules/npm", "include/node")`.
  - Tree mode: extract with `--strip-components=1` into `${WORK}/<name>`, `rm -rf` each `clean` path under `dest`, then `cp -a` each `keep` dir into `dest` (so the tarball's top-level README/LICENSE/CHANGELOG never land in `~/.local`). `render()` passes `keep` and `clean` as two space-separated string args after `dest`.
  - Bins mode installs into `${AGT_PREFIX}/bin`.
  - Script inputs: `AGT_PREFIX` (= `f"{core.HOME}/.local"`), `AGT_STAMP` (= `core.STAMP`), `AGT_NPM_PKGS`, `AGT_NPM_REMOVE`, `AGT_DO_CORE`. `AGT_TOOLS` is gone. npm runs as `"${AGT_PREFIX}/bin/npm" … -g --prefix "${AGT_PREFIX}"`; the stamp is `date > "${AGT_STAMP}"`.
  - `agt_env(harness, do_core) -> list[tuple[str, str]]` returns the five inputs above. `install_env` unchanged in shape.

- [ ] **Step 1: Update/write failing tests:**

```python
# test_releases.py
def test_node_tree_installs_into_prefix_with_keep_and_clean(self):
    node = next(t for t in releases.TOOLS if t.name == "node")
    self.assertEqual(node.dest, "${AGT_PREFIX}")
    self.assertEqual(node.keep, ("bin", "include", "lib", "share"))
    self.assertEqual(node.clean, ("lib/node_modules/npm", "include/node"))
    _, calls = releases.render("aarch64")
    self.assertIn('"${AGT_PREFIX}" "bin include lib share" "lib/node_modules/npm include/node"', calls)

# test_install.py
def test_script_uses_prefix_and_stamp_not_tools(self):
    s = install.install_script("aarch64")
    self.assertNotIn("AGT_TOOLS", s)
    self.assertIn('date > "${AGT_STAMP}"', s)
    self.assertIn('"${AGT_PREFIX}/bin/npm"', s)
def test_agt_env(self):
    self.assertEqual(dict(install.agt_env(Claude(), True))["AGT_PREFIX"], f"{core.HOME}/.local")
```
Plus extend the existing bash-execution tests in `test_install.py` (the fake `curl`/`tar` harness) so a node tree install with a stale `lib/node_modules/npm/old.js` in the prefix ends with `old.js` removed and no `README.md` in the prefix.

- [ ] **Step 2: Run** `python3 -m unittest test.test_releases test.test_install -v` — fail.
- [ ] **Step 3: Implement** in `releases.py` and the `_SCRIPT`/`install_tree`/`_try_tree`/`_try_bins` parts of `install.py`. Keep the existing best-effort/required semantics and warnings unchanged.
- [ ] **Step 4: Run** the full suite — pass (`ensure_tools` still compiles; it's rewired in Task 4).
- [ ] **Step 5: Commit** `feat: install the toolchain into ~/.local`.

---

### Task 4: Launch on the home (core, harnesses, CLI, sandboxes, OpenCode)

One task because the pieces can't pass the integration suite apart.

**Files:**
- Modify: `agtbox/core.py`, `agtbox/context.py`, `agtbox/cli.py`, `agtbox/install.py` (`ensure_tools`), `agtbox/harnesses/{base,claude,codex,opencode,pi}.py`, `agtbox/sandboxes/{base,bwrap,podman}.py`, `agtbox/opencode_store.py`
- Delete: `agtbox/harnesses/omos.py`
- Test: `test/test_agtbox.py`, `test/test_core.py`, `test/test_harnesses.py`, `test/test_discovery.py`, `test/test_sandboxes.py`, `test/test_opencode.py`, `test/test_opencode_store.py`, `test/test_cli.py`

**Interfaces:**
- Consumes: Task 1 (`Home`, `SKEL_CMD`, core constants), Task 2 (`check_mount_paths`, `check_home_path`), Task 3 (`agt_env`).
- Produces:
  - `core`: remove `AGENT_TOOLS`, `AGENT_CONFIG`, `AGENT_STATE`, `AGENT_CACHE`, `claude_binds`, `skill_bind`, `SHARED_BINDS`, `ensure_sources`; `AGENT_ENV` per Global Constraints; `Bind(src: str, dst: str, ro: bool = False)` (kinds gone); add `skill_mount(skills_dir: str) -> Bind` = ro `Bind(SKILL_SRC, f"{HOME}/{skills_dir}/{SKILL_NAME}", True)`. `normalize_paths` unchanged.
  - `Harness`: remove `binds`; add `skills_dir = ""`, `per_arch_paths = ()`; `bin` default `f"{core.HOME}/.local/bin/{self.name}"`. Values per Global Constraints.
  - `RunContext`: add `home: Home`, `arch_binds: list` (per-arch `Bind`s, global + harness), `skill: Optional[Bind]`; remove `binds`.
  - `Sandbox.bind_args(ctx)` renders, in order: `ctx.arch_binds`, `ctx.skill` (if any), `-w`, `-r`.
  - `Sandbox.install(self, ctx, script, pairs)` (new signature): mounts the home, its `/tmp` dir and `ctx.arch_binds` only — no project, skill or user mounts.
  - bwrap `base_args(env_pairs, home)`: `--bind home.root core.HOME` replaces `--tmpfs core.HOME`; `--bind home.tmp_dir /tmp` replaces `--tmpfs /tmp`; passwd/group from `core.AGENT_BOX`; toolchain/cache binds removed. `ensure_identity_files()` writes to `core.AGENT_BOX` (0700). Everything else (system dirs, resolv.conf/CA fixes, `--dev`, `--proc`, unshare, `--die-with-parent`) unchanged. `build_run_argv`: base → project `--bind`/`--chdir` → `bind_args`.
  - podman: `_home_mounts(home) -> list[str]` = `["-v", f"{home.root}:{core.HOME}", "-v", f"{home.tmp_dir}:/tmp"]` replaces `_toolchain_mounts`, used by run and install; install adds `ctx.arch_binds`.
  - `ensure_tools(ctx, sandbox, force)`: stamp/bin presence checked at `ctx.home.host_path(core.STAMP | ctx.harness.bin, ctx.home paths)`; calls `sandbox.install(ctx, script, pairs)`.
  - `opencode_store`: `master_dir(home_id)`, `master_path(home_id)`, `master_lock_path(home_id)`, `ensure_master_dir(home_id)`, `read_master(home_id)`, `write_master(home_id, credentials)`; `master_dir` = `Path(core.AGENT_BOX) / "opencode" / home_id`.
  - `Opencode.run`: data dir = `Path(ctx.home.root) / ".local/share/opencode"`; passes `ctx.home.id` to the store functions. `Opencode` keeps no `binds`.
  - `cli`: new `-H`, `--home` (`dest="home"`, default `core.DEFAULT_HOME`, `metavar="PATH"`). Order in `main`: discover → parse → resolve sandbox → harness → `normalize_paths` → `check_mount_paths([app_dir, *volumes, *ro_volumes])` → home path `realpath` → `check_home_path` → `Home(root)` → `paths = core.PER_ARCH_PATHS + harness.per_arch_paths` → `is_new = home.prepare(paths, harness.skills_dir)` → ctx (`arch_binds=home.arch_binds(paths)`, `skill=core.skill_mount(...) if skills_dir else None`) → `-b` rebuild → `sandbox.prepare(ctx)` → if `is_new`: `sandbox.capture(ctx, SKEL_CMD)` (non-zero → `Agent Box: warning: couldn't copy /etc/skel into the new home.`) → `ensure_tools` → `harness.run`.

- [ ] **Step 1: Rewrite the failing tests.** Update the integration base (`LauncherTest.setUp`) to seed the toolchain at the new host location: `home_root = self.home / ".agent-box/home"`, binaries in `home_root / f".local/bin_{core.ARCH}"`, stamp at `home_root / f".local/lib_{core.ARCH}/agent-box.stamp"`. The sandbox `/tmp` dir is the real `/tmp/<user>/agent-box/<home-id>` (no test hook); each test's home has a unique id, so `addCleanup` removes just that `<home-id>` dir. Tests that launch from `$HOME` pass `cwd=` to the subprocess (extend `_run`). Key assertions:

```python
# bwrap
self.assertArg(argv, str(home_root)); self.assertArg(argv, str(self.home))       # --bind root $HOME
self.assertNoArg(argv, "--tmpfs")                                                   # neither $HOME nor /tmp
i = argv.index(Home(str(home_root)).tmp_dir); self.assertEqual(argv[i+1], "/tmp")
for p in core.PER_ARCH_PATHS:
    self.assertArg(argv, f"{home_root}/{p}_{core.ARCH}"); self.assertArg(argv, f"{self.home}/{p}")
self.assertNoArg(argv, "npm_config_prefix"); self.assertNoArg(argv, "PYTHONUSERBASE")
self.assertArg(argv, f"{self.home}/.local/bin/claude")                              # harness bin
self.assertArg(argv, f"{self.home}/.claude/skills/agent-box")                       # skill, claude only
self.assertNoArg(argv, f"{self.home}/.agents/skills/agent-box")
for gone in (".config/agent-box", ".claude.json"): self.assertFalse(any(gone in a for a in argv))
self.assertArg(argv, f"{self.home}/.agent-box/passwd")
# order: home bind before per-arch binds before project
# podman
self.assertArg(argv, f"{home_root}:{self.home}"); self.assertArg(argv, f"{tmp}:/tmp")
# pi: its four per-arch binds present; claude: absent
# -H: a fresh path is created 0700, SKEL_CMD captured once (second launch: not)
# refusals: launch with -a $HOME, and with cwd=$HOME and no -a -> rc 1, no ARG: lines
# -H $HOME -> rc 1
# opencode NFS path: projects/ under home_root/.local/share/opencode; lock blocks as before
```
Unit tests: `test_harnesses.py` asserts `skills_dir`/`per_arch_paths`/`bin` per harness and that `Harness` has no `binds`; `test_discovery.py` expects `["bash", "claude", "codex", "opencode", "pi"]`; `test_opencode_store.py` asserts `master_dir("h_abc") == Path(core.AGENT_BOX)/"opencode"/"h_abc"` and two home ids don't share a master; `test_sandboxes.py` ordering tests rebased on home → arch binds → project → skill → `-w` → `-r`, and install argv has the home + arch binds but no project. Delete tests for removed things (file/seed binds, JSON seeding, `SHARED_BINDS`, omos, routing env vars).

- [ ] **Step 2: Run** `python3 -m unittest discover -s test` — expect many failures.
- [ ] **Step 3: Implement** per Interfaces, file by file: core → harnesses (delete `omos.py`) → context → sandboxes → install `ensure_tools` → opencode_store/opencode → cli.
- [ ] **Step 4: Run** the full suite — all pass.
- [ ] **Step 5: Commit** `feat: launch every harness on one persistent Agent Box home`.

---

### Task 5: Docs and the bundled skill

**Files:**
- Modify: `README.md`, `CLAUDE.md`, `agtbox/harnesses/README.md`, `skills/agent-box/SKILL.md`, `TODO.md`
- Test: `test/test_core.py` (existing skill frontmatter test must still pass)

- [ ] **Step 1: Update docs** to the spec's "Docs to update" list:
  - `README.md`: the home, `-H/--home`, the layout tree, per-arch paths, `/tmp`, the manual migration table (copy from the spec), omos removal, harnesses can read each other's config/logins.
  - `CLAUDE.md`: replace "Four writable persistent dirs", the env routing paragraph, the "avoid running opencode alongside claude"/file-bind warnings, the isolation model, "Adding a harness" (`skills_dir`, `per_arch_paths`, no `binds`), the flags line (`-H`).
  - `agtbox/harnesses/README.md`: fields table (`skills_dir`, `per_arch_paths`, `bin` default), remove the `binds` section.
  - `skills/agent-box/SKILL.md`: what persists (the whole home; per-arch toolchain at native paths), and: "An empty directory in your home may be a mountpoint for something not mounted this run, not deleted files — if you need its contents, ask the user to mount it with `-r`/`-w`."
  - `TODO.md`: remove item 1; renumber the remaining items and their cross-references; note in item 2's status that its design must be re-checked against this layout.
- [ ] **Step 2: Run** `python3 -m unittest discover -s test` — pass.
- [ ] **Step 3: Commit** `docs: the Agent Box home dir`.

---

### Task 6: End-to-end check on real sandboxes

No code unless a defect is found (fix it test-first in the owning task's files).

- [ ] **Step 1: bwrap, fresh home:** `./bin/agtbox.py -H /tmp/claude-e2e/h1 -s bwrap bash -- -c 'id; echo $HOME; ls -la ~; ls ~/.local; ls -ld /tmp; which node uv gh; node -v'` — expect the install to run once, the skeleton files in `~`, `~/.local/bin` populated, `/tmp` writable, `node -v` printing a version. Re-run: no install, no skeleton copy.
- [ ] **Step 2: podman, same home:** the same command with `-s podman` — expect the same results, files on the host owned by you.
- [ ] **Step 3: per-arch layout on the host:** `ls /tmp/claude-e2e/h1/.local` shows `bin_<arch>` etc. and empty `bin`.
- [ ] **Step 4: refusals:** `cd ~ && ./…/agtbox.py bash` and `-r ~/.agent-box` both exit 1 with the refusal message.
- [ ] **Step 5: opencode + claude skill:** `agtbox.py -H /tmp/claude-e2e/h1 opencode -- run "list your skills"` lists `agent-box` once. Ask Chris to confirm in a logged-in `claude` that an empty `~/.agents/skills/agent-box` folder causes no error (spec: Claude Code untested).
- [ ] **Step 6: Clean up** `/tmp/claude-e2e` and `/tmp/<user>/agent-box/h1_*`; report results in the PR description.
