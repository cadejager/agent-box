# One Agent Box home dir — design

Branch: `agent-box-home` (cut from `mount-ordering-hide`, so it carries the
renumbered TODO.md). TODO.md item 1. Discussed with Chris 2026-12-12.

## Why

Each harness today gets its own set of config binds from
`~/.config/agent-box/<harness>` (plus `~/.local/state/agent-box`,
`~/.local/share/agent-box/<arch>`, `~/.cache/agent-box`) onto the paths it
expects, over an empty tmpfs `$HOME`. That shape dates from the first
iteration, which hoped to reuse the host's real `~/.claude` and
`~/.config/opencode`. That idea is gone — every harness has its own Agent Box
config — so the per-harness split is now arbitrary. It costs a dozen-plus
mounts, file binds that break on temp+rename saves (`~/.claude.json`, git's
config needing a dir-bind workaround), and a `bash` shell that sees none of the
harnesses' config.

Instead: **one persistent home directory, mounted as the sandbox's `$HOME`**,
shared by every harness. Separation, when wanted, comes from choosing a
different home (`--home`), not from walling harnesses off from each other.
This lands before mount ordering (TODO item 2), which sorts and validates the
mount table this shrinks.

## Goals / non-goals / anti-goals

- Goal: one home dir per launch, default `~/.agent-box/home/`, any other via
  `-H`/`--home PATH`.
- Goal: a home is **self-contained** — config, logins, harness data, toolchain
  and caches all live inside it, so copying or deleting a home is complete,
  and a project can get complete separation with its own home.
- Goal: tools live at their **native default paths** (`~/.local/bin`,
  `~/.local/share/uv`, `~/.cache`, …), so the sandbox env shrinks to almost
  nothing and tools that ignore routing env vars still find things.
- Goal: one home works on hosts of different CPU architectures sharing a
  filesystem (HPC: x86_64 and aarch64 nodes mounting one `$HOME`).
- Goal: fewer mounts; no file binds.
- Goal: the harness plugin architecture holds — the core code never names a
  specific harness; a harness declares what it needs (`per_arch_paths`,
  `skills_dir`).
- Non-goal: migration code. Chris migrates his own data by hand (no other
  users); the doc gives the path mapping.
- Non-goal: protecting harnesses' config from each other. All harnesses can
  read and change each other's config and logins — accepted and wanted
  (debug one harness with another; one `bash` shell sees everything).
- Non-goal: the mount planner, bans and hides — item 2. This PR keeps today's
  argv-order mounting, arranged so it works (see Mount order for now).
- Anti-goal: Agent Box's host-only files (OpenCode master credentials, bwrap
  identity files, later the host config and approved project-config hashes)
  becoming visible or writable inside a sandbox.

## Constraints

- Python 3.9 floor, stdlib only. Linux bwrap and podman (Linux + macOS VM).
- The sandbox's `$HOME` path stays the host user's `$HOME` path (same as
  today); only what's mounted there changes.
- Per-arch native code: verified 2026-12-12 that each arch needs its own copy
  of `~/.local/bin` (node, uv, gh, glab are arch-specific executables), npm
  globals (npm installs only the current platform's optional native package —
  codex, Claude Code), pip `--user` (extension filenames carry the arch, but
  pip's install record doesn't, so a second arch sees "already installed"), uv
  tools (uv-managed Pythons are arch-namespaced; tools aren't), and node's
  headers (record the target arch).
- OpenCode v2 (verified with v2.5.1, `opencode debug paths`): native code — its
  downloaded `bin/` and plugin `npm/` installs with `.node` addons — lives in
  `~/.cache/opencode`. Its data dir (`~/.local/share/opencode`: `opencode.db`,
  `repos/`, `log/`) is arch-independent. `OPENCODE_DB` (already used for the
  per-project databases) picks the database.
- macOS podman: the VM shares only the user's `$HOME` (and `/var/folders`), so
  a home must live under `$HOME` there.

## Approaches

- **A. Native paths + per-arch sibling remounts (chosen, Chris's scheme).**
  Everything sits at its tool's default path inside the home. Each path that
  holds CPU-specific files is stored as a sibling `<path>_<arch>` and mounted
  over `<path>` at launch. The env shrinks to `HOME`, `PATH`,
  `PIP_BREAK_SYSTEM_PACKAGES`.
- B. Keep a toolchain dir (`agent-box/<arch>`) routed by env vars
  (`npm_config_prefix`, `PYTHONUSERBASE`, `UV_*`, …). Zero toolchain mounts,
  but nothing at native paths, so tools that ignore the vars miss it, and the
  env stays long. Rejected.
- Considered for omos (dropped with omos): its own folders in the home mounted
  over OpenCode's paths; its own default home; folding its plugin into the
  shared OpenCode config.

## The design

### Layout

```
~/.agent-box/                       host-only; never mounted into a sandbox
  home/                             the default home (mounted at $HOME)
  opencode/<home-id>/               OpenCode master credentials, per home
  passwd, group                     bwrap identity overlays
  (item 2: empty/ for hides; items 3/4: host config, approved hashes)

<home>/                             any home, default or --home; mode 0700
  .bashrc, .profile, …              from the skeleton, first creation only
  .claude/, .claude.json, .codex/,  harness config + logins, at native paths
  .pi/, .config/opencode/, …
  .config/git/ or .gitconfig,       git / gh / glab, natively
  .config/gh/, .config/glab-cli/
  .ssh/                             mode 0700; keys + known_hosts for push
  .local/share/opencode/            OpenCode DB(s), repos, logs; per-project
                                    DBs + locks under projects/ (unchanged)
  .local/state/…                    harness state (shared across arches)
  .local/bin_<arch>/   → .local/bin            per-arch, mounted over
  .local/lib_<arch>/   → .local/lib
  .local/include_<arch>/ → .local/include
  .local/share/uv_<arch>/ → .local/share/uv
  .cache_<arch>/       → .cache                all caches (npm/pip/uv,
                                               OpenCode's bin + plugins, …)
  .pi/agent/{npm,git,bin,tmp}_<arch>/ → .pi/agent/{npm,git,bin,tmp}  (pi's)

/tmp/<USERNAME>/agent-box/<home-id>/  → the sandbox's /tmp
```

`<home-id>` = `<home folder name>_<short hash of its realpath>` (reuse
`opencode_store.project_id`'s scheme: sanitized basename + 12 hex of SHA-256;
the separator is the builder's call). The default home's id is `home_<hash>`.

### Choosing a home

- `-H PATH` / `--home PATH`: a full path to a home dir, anywhere. Default
  `~/.agent-box/home/`. `realpath`'d like `-a`.
- Created (0700, with parents) if missing; a new home gets the skeleton.
- Refused: the user's real `$HOME` or an ancestor of it; any path on item 2's
  ban list once that lands (Chris: `--home` can't be on the ban list); on
  macOS podman, any path outside `$HOME` (unreachable from the VM — clear
  error instead of podman's).
- Several sandboxes may use one home at once (as today's shared config dirs
  are shared); concurrent writes are the harnesses' problem.

### Per-arch paths

One mechanism for every path that holds CPU-specific files:

- **Global list** (core): `.local/bin`, `.local/lib`, `.local/include`,
  `.local/share/uv`, `.cache`.
- **Per harness:** a new `Harness.per_arch_paths = ()` class attribute
  (a tuple, like `packages`), home-relative. Pi sets
  `(".pi/agent/npm", ".pi/agent/git", ".pi/agent/bin", ".pi/agent/tmp")`. The
  core never names a harness.
- At launch, for each path in global + the harness's list: create
  `<home>/<path>_<arch>` and the empty `<home>/<path>` mountpoint if missing,
  and mount the first over the second (rw). Both are then visible in the
  sandbox (fine). Other arches' siblings are visible but unused.
- `<arch>` is the **sandbox's** CPU name (`uname -m` inside the sandbox):
  normalize the host's `os.uname().machine` (`arm64` → `aarch64`) — *my call*,
  avoids a `podman run` per launch on macOS, where the podman VM matches the
  host CPU.
- The toolchain lives at native paths through this: node unpacked into
  `~/.local` (so npm's default global prefix is `~/.local`), `uv`/`uvx`/`gh`/
  `glab` into `~/.local/bin`, pip `--user` and uv defaults unchanged.

### Sandbox env

`AGENT_ENV` shrinks to `HOME`, `PATH=$HOME/.local/bin:/usr/bin:/bin`,
`PIP_BREAK_SYSTEM_PACKAGES=1`. Dropped: `npm_config_prefix`, `npm_config_cache`
(npm's default `~/.npm` is fine, or route it under `~/.cache` — builder's
call), `PYTHONUSERBASE`, `PIP_CACHE_DIR`, `UV_CACHE_DIR`, `UV_TOOL_DIR`,
`UV_TOOL_BIN_DIR`, `UV_PYTHON_INSTALL_DIR`, `UV_PYTHON_BIN_DIR` — the tools'
defaults now point at the right places. Forwarded/literal env (proxy, locale,
`ANTHROPIC_*`, …) unchanged.

### The sandbox's `/tmp`

Host `/tmp/<USERNAME>/agent-box/<home-id>/`, mounted rw at `/tmp` (replaces
bwrap's `--tmpfs /tmp`; new for podman). **On macOS** (Chris): use
`$TMPDIR/agent-box/<home-id>/` instead — `$TMPDIR` is macOS's per-user temp
dir under `/var/folders`, which the podman VM shares, and macOS clears it on
its own schedule. (Host `/tmp` isn't shared with the VM, and podman resolves
`-v` sources as Mac paths, so the Linux layout would fail there.) Needs a Mac
test. Persists across launches; the host's
`/tmp` policy clears it. Create each level 0700; refuse to launch unless each
level is a real directory (not a symlink) owned by the invoking user and not
group/world writable (another user could pre-create `/tmp/<USERNAME>`).
The same ownership/permission checks apply under `$TMPDIR` on macOS.

### Skeleton

When a home is created, copy `/etc/skel/.` into it **from inside the sandbox**
(one mechanism: bwrap sees the host's `/etc/skel` through its `/etc` bind;
podman sees the image's). Only on first creation; a missing or empty
`/etc/skel` copies nothing. Never overwrites.

### What happens to today's binds and dirs

| Today | Now |
|---|---|
| tmpfs `$HOME` | the home, bind rw at `$HOME` |
| `core.claude_binds()` (`~/.claude`, `~/.claude.json` file bind) | plain files in the home; removed |
| `SHARED_BINDS` (`~/.config/{git,gh,glab-cli}`, `~/.ssh`, git `config` seed) | plain dirs in the home; removed, with the `seed`/`file` Bind kinds and `ensure_sources`' JSON seeding |
| codex `~/.codex`, pi `~/.pi`, opencode config/state binds | plain dirs in the home; removed |
| opencode data bind (`${AGENT_TOOLS}/opencode`) | plain `~/.local/share/opencode` in the home |
| opencode/pi per-arch cache binds | covered by the global `.cache` per-arch path; pi's npm/git/bin/tmp via `per_arch_paths` |
| toolchain bind `~/.local/share/agent-box/<arch>` | native paths inside the home via per-arch paths |
| cache bind `~/.cache/agent-box` | `.cache_<arch>` inside the home |
| `core.skill_bind()` in each harness's `binds` | `Harness.skills_dir`; the launcher mounts the skill for the launched harness (see Bundled skill) |
| bwrap `--tmpfs /tmp` | the per-home `/tmp` dir |
| bwrap passwd/group in `~/.local/state/agent-box` | `~/.agent-box/passwd`, `group` |
| OpenCode master credentials `~/.local/share/agent-box/opencode/` | `~/.agent-box/opencode/<home-id>/` |
| `omos` harness | removed (deprecated; a separate `--home` serves that need) |

`core.AGENT_TOOLS`/`AGENT_CONFIG`/`AGENT_STATE`/`AGENT_CACHE` go away or are
redefined in terms of the home; the builder picks the names.

### OpenCode

- Data, including the per-project `projects/<id>.db` + `.lock` files on
  network filesystems, lives in `<home>/.local/share/opencode`;
  `uses_network_path` checks that host dir. Behaviour otherwise unchanged.
- Master credentials move to `~/.agent-box/opencode/<home-id>/` — **per home**
  (*my call*: complete separation by home means a separate home doesn't
  inherit another's logins; host-only, outside every mount, same file
  handling as today).

### Install (`ensure_tools`)

The install runs inside the sandbox with the home and its per-arch mounts
(no project, no user mounts), so it writes to the same native paths a run
reads. Points for the builder:

- node: unpack into `~/.local` (`bin/`, `lib/`, `include/`, `share/`), not the
  tarball's top-level `README.md`/`LICENSE`/`CHANGELOG.md`. On upgrade, remove
  the previous node-owned files first (`lib/node_modules/npm`,
  `include/node`) so stale files don't survive.
- uv/uvx/gh/glab → `~/.local/bin`; harness npm packages → npm's default
  global prefix (`~/.local`); `Harness.bin` → `<home>/.local/bin/<name>`
  inside the sandbox.
- The `.stamp` marker moves into a per-arch dir so each arch installs once.
- The host-side checks (`.stamp`, harness bin present) look at the per-arch
  sibling on the host (`<home>/.local/bin_<arch>/…`).
- `install.install_env`/`agt_env` and the install script's `AGT_TOOLS` paths
  follow the new layout.

### Bundled skill

Mounted only for the launched harness (Chris). A new `Harness.skills_dir = ""`
class attribute (home-relative; claude `.claude/skills`, codex/opencode/pi
`.agents/skills`, bash none). If set, the launcher mounts the skill read-only
at `<home>/<skills_dir>/agent-box`; harness files no longer build the mount and
`core.skill_bind()` goes away. After this PR no harness needs `binds`, so the
`Harness.binds` property is **removed** (Chris), along with the `Bind` kinds
only it used. A harness declares its mount needs only through `skills_dir` and
`per_arch_paths`; a future plugin that needs something else adds an attribute
then.

In the shared home this leaves an empty `agent-box` folder in other harnesses'
skills dirs. Tested 2026-12-12 with OpenCode v2.5.1, which also reads
`~/.claude/skills`: it silently ignores an empty skill folder, and with
`SKILL.md` in both dirs it lists `agent-box` once. Claude Code not tested
(not installed here); a folder without `SKILL.md` isn't a skill, so it's
expected to be ignored — check during implementation.

### Empty mountpoint folders in the home (Chris, 2026-12-12)

A project, `-w`/`-r` path or bind under `$HOME` is mounted at that path inside
the home, so its mountpoint folders are created inside the home (Agent Box's
own dir) and left there. Accepted: they hold no files — only directory
structure (the paths themselves leak a little; minor, ignored). Agent Box
never deletes them. The bundled skill (`skills/agent-box/SKILL.md`) gets a
note: an empty directory in the home may just be a mountpoint for something
not mounted this run, not deleted files — if the agent needs its contents,
ask the user to mount it (`-r`/`-w`).

### Minimal path checks in this PR

**Superseded (Chris, 2026-12-12):** these checks were implemented, then moved
out of this PR into item 2's ban list (see the "Carried over from the home-dir
PR" note in `2026-12-12-mount-ordering-hide-design.md`), so all mount blocking
lands in one place. This PR enforces none of them; until item 2 lands, a launch
from `~` mounts the real home over the Agent Box home. The original text:

Item 2 brings the full ban list. One part can't wait, because the home makes
it reachable by default: launching from `~` (default cwd), `-a ~`, `-w ~` or
`-r ~` would mount the real home over the Agent Box home and expose
`~/.agent-box/` (master credentials, passwd/group). So this PR refuses project
and `-w`/`-r` paths equal to `$HOME` or an ancestor of it (compared against
`core.HOME` and its realpath), and equal to or an ancestor of Agent Box's
host-only items (`~/.agent-box/opencode`, `passwd`, `group` — so `-r
~/.agent-box` is refused, but `-r ~/.agent-box/home` or another home is
allowed). *My call;* item 2 folds these into its ban table.

Paths that cover the home's own contents (`-w ~/.config`, `-a ~/.ssh`, …) are
allowed: the user's mount replaces what's there, as decided for config mounts
in item 2's design.

### Mount order for now (until item 2)

Item 2 will sort mounts by path. Until then, argv order must put the home
first, then the per-arch mounts, then everything else (project, skill binds,
`-w`, `-r`).

### Docs to update

`README.md` (home, `-H`/`--home`, layout, per-arch paths, the manual
migration table below, omos removal), `CLAUDE.md` (the "Four writable
persistent dirs" and isolation sections, the harness-shares-Claude-login
warnings, "Adding a harness" (`skills_dir`, `per_arch_paths`; no `binds`) and `agtbox/harnesses/README.md`, env table),
`skills/agent-box/SKILL.md` (what persists, where), TODO.md (remove item 1;
item 2's design gets re-checked against this layout).

### Manual migration (for Chris; not code)

| Old | New (default home `~/.agent-box/home`) |
|---|---|
| `~/.config/agent-box/claude/` | `.claude/` |
| `~/.config/agent-box/claude.json` | `.claude.json` |
| `~/.config/agent-box/codex/` | `.codex/` |
| `~/.config/agent-box/pi/` | `.pi/` (minus `agent/{npm,git,bin,tmp}`) |
| `~/.config/agent-box/opencode/` | `.config/opencode/` |
| `~/.local/state/agent-box/opencode/` | `.local/state/opencode/` |
| `~/.local/share/agent-box/<arch>/opencode/` | `.local/share/opencode/` |
| `~/.local/share/agent-box/opencode/credentials.json` | `~/.agent-box/opencode/<home-id>/credentials.json` |
| `~/.config/agent-box/{git,gh,glab,ssh}/` | `.config/git/`, `.config/gh/`, `.config/glab-cli/`, `.ssh/` |
| toolchain, caches | not migrated — reinstalled on first run |

## Decided with Chris

- One shared home per launch; harnesses see each other's config (wanted).
- Default `~/.agent-box/home/`; `-H`/`--home PATH`, full path, anywhere
  (under `$HOME` on macOS podman); not `$HOME` or a banned path.
- Self-contained homes: toolchain and caches inside the home.
- Native tool paths + per-arch sibling remounts; global list in core,
  `per_arch_paths` on the harness for harness-specific ones (pi).
- OpenCode data and per-project DBs in the home; only the cache is per-arch.
- `/tmp` = `/tmp/<USERNAME>/agent-box/<folder>_<shorthash>`, default home too;
  `$TMPDIR/agent-box/<folder>_<shorthash>` on macOS.
- Empty mountpoint folders left in the home are accepted; the skill explains
  them.
- The bundled skill is mounted only for the launched harness, at its
  `skills_dir`; `Harness.binds` is removed.
- Skeleton from `/etc/skel` (host under bwrap, image under podman).
- omos deprecated and removed.
- No migration code.

## My calls (flag in review)

- `<arch>` = normalized host `uname -m` (`arm64` → `aarch64`), no podman call.
- OpenCode master credentials per home.
- Skeleton copied inside the sandbox, first creation only, never overwriting.
- Home and `.ssh` created 0700; `/tmp` path ownership/permission checks.
- `--home` outside `$HOME` refused on macOS podman.
- node installed into `~/.local` with stale-file cleanup on upgrade.
- Minimal `$HOME`/ancestor and `~/.agent-box` host-only checks in this PR.

## Open questions

None — the builder check's three questions are answered above (empty
mountpoint folders, macOS `/tmp`, the bundled skill).
