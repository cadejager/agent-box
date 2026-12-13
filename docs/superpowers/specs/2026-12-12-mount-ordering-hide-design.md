# Mount ordering, hide, block, and JSON config layers — design

Branch: `mount-ordering-hide`, stacked on `agent-box-home` (PR #54).
TODO.md items 1, 2 and 3, folded into one PR (Chris, 2026-12-12). First
discussed 2026-12-12 and paused for the home dir; re-derived against the
landed home layout the same day.

## Why

1. **A nested mount must override its parent, whatever order the flags are
   typed in.** bwrap applies mounts in argv order, and `Sandbox.bind_args`
   emits the skill, then every `-w`, then every `-r`, so `-r ~/src -w
   ~/src/proj` makes the project read-only. Today's built-in mounts (home,
   per-arch siblings, skill) work only because the code happens to emit them
   in the right order.
2. **Mount a big tree and carve out exceptions** (`-r ~/src`, hide
   `~/src/client-x`). There is no hide today.
3. **Some paths must never be mounted.** The home-dir PR shipped with no mount
   checks, so a launch from `~` (default `-a` = cwd) mounts the real home over
   the Agent Box home and exposes `~/.ssh`, `~/.agent-box` and everything else.
4. **Machine-specific mounts and per-project settings belong in config, not
   code** (old items 2 and 3). `Bwrap.base_args` hard-codes `/udsl`, `/cpe`,
   `/uenv` and `/opt`, and there is no way to give one project its own mounts
   or home.

Chris wants the rules for all of this written down the same way at every
layer, built-in defaults included, so they're easy to read: one JSON file
per layer instead of tables in Python.

## Goals / non-goals / anti-goals

- Goal: mounts are applied **parent before child**, independent of flag order
  or which layer added them.
- Goal: **hide** (`-x PATH`): a path's contents become invisible.
- Goal: **block**: paths that may never be mounted.
- Goal: **one config format** (JSON) for the built-in, host and project
  layers; CLI flags sit on top.
- Goal: **one** place decides the final mount list (`agtbox/mounts.py`). The
  sandbox classes only render a finished list to argv; they never sort,
  dedupe or validate.
- Goal: `--print-mounts` shows the final list as a tree and exits.
- Non-goal: network rules (TODO item 4). The config format leaves room for
  them.
- Non-goal: letting the agent read its own config (old item 3 allowed it).
  The config lives in host-only `~/.agent-box/` and stays invisible for now.
- Anti-goal: a config that the sandbox can write. That would let the agent
  widen its own sandbox on the next launch.
- Anti-goal: a config that arrives with a cloned repo and decides mounts.
  Project config is host-only, which is why no trust/approve step is needed.
- Anti-goal: a hide that silently doesn't hide, or a mount the user typed
  that silently disappears.
- Anti-goal: warnings on every launch from the defaults alone.

## Constraints

- Python 3.9, stdlib only. There's no YAML reader in the stdlib, and
  `tomllib` is 3.11+, so the format is **JSON** (Chris). JSON has no comments,
  so the README explains each built-in entry.
- bwrap applies mounts in argv order and can't create a mountpoint inside a
  read-only mount ("Read-only file system").
- podman sorts mounts parent-before-child itself (verified, 5.4.2), rejects
  two mounts at one destination, and creates missing mountpoints on the host
  even under a `:ro` bind.
- podman `--tmpfs` doesn't cover a directory inside a bound directory, so a
  dir hide can't be a tmpfs.
- Rootless podman's container root bypasses file permissions on our own files
  (CAP_DAC_OVERRIDE in the user namespace); bwrap's user has no capabilities.
  Tested — see "How a hide is mounted".
- HPC hosts share `$HOME` across nodes of different kinds, so
  `~/.agent-box/config.json` is in practice shared by every node.

## Approaches (Chris picked A)

- **A. One mount list, planned in one place.** Every mount is an entry tagged
  with its layer; one pure function applies the rules; each sandbox renders
  entries to argv. It fixes the covering bug for every mount, keeps the rules
  in one tested place, and new layers are just more entries. **Chosen.**
- B. Sort only harness binds + user flags; leave built-ins in place. Smaller,
  but a `-r` still covers the toolchain and the project. Rejected.
- C. Each sandbox orders its own mounts. The rules would exist twice and
  drift. Rejected (Chris: the sandbox classes aren't responsible for
  organizing mounts).

Config format: YAML (Chris's first choice) needs a non-stdlib reader or one
of our own; Chris chose **JSON** over that.

## The design

### Config files (Chris)

| Layer | File | Who writes it |
|---|---|---|
| built-in | `config.json` at the repo root | the repo |
| host | `~/.agent-box/config.json` | the user, per machine (shared across HPC nodes) |
| project | `~/.agent-box/config/<dir>_<hash>.json` | the user, per project |

`<dir>_<hash>` = `core.path_id(realpath(app_dir), "_")` (sanitized basename +
`_` + 12 hex of SHA-256 of the full path), the same scheme as the home id.
A missing host or project file is created as a **skeleton** with every option
empty, so it's easy to fill in (Chris); `--print-mounts` doesn't create them
(no side effects). A file that isn't valid JSON → exit 1. A missing or
unreadable built-in file is a bug (exit 1). `~/.agent-box/` is never mounted, so neither the host nor
project files are visible to the sandbox — and `block` (below) refuses any
attempt to mount them.

Every file has the same shape, with mounts in their own section and `block`
beside them (Chris; a
`network` section joins it later, TODO item 4). All keys are optional. The
skeleton:

```json
{
  "home": "",
  "block": [],
  "mounts": {
    "rw": [],
    "ro": [],
    "hide": []
  }
}
```

Filled in, e.g. a host file:

```json
{
  "home": "",
  "block": ["~/work/payroll/*"],
  "mounts": {
    "rw": ["~/data/shared"],
    "ro": ["/uenv", "/cpe"],
    "hide": ["~/src/client-x"]
  }
}
```

- `home`: the Agent Box home; `""` = not set. Highest layer that sets it wins; `-H` beats all
  files. The built-in file sets the default `~/.agent-box/home`.
- `mounts.rw`, `mounts.ro`, `mounts.hide`: mounts, like `-w`, `-r`, `-x`. Lists add up across
  layers.
- `block` (top level — it isn't a mount, it prevents one; Chris): paths that
  may never be mounted. Lists add up; a layer can only
  add blocks, never remove one (Chris). Blocks are the one thing a higher
  layer can't override.
- Paths must be absolute, or start with `~/` (or be `~`), which expands to
  `core.HOME` (Chris). A relative path in any file → error. (A project file is
  keyed by the project's full path, so it has no use for `.`.)
- *My call:* an unknown key, a wrong type, or a file that isn't valid JSON →
  exit 1 naming the file and key, before anything is created or run. This
  catches typos (`"hdie"`) that would otherwise be silently ignored.

**Built-in `config.json` contents.** `home`, `block` and `hide` (see the next
two sections). Its `rw`/`ro` are empty.

**Moved out of code into host config** (old item 2): `/udsl`, `/cpe`,
`/uenv`, `/opt` leave `Bwrap.base_args`. A user who needs them adds them to
`~/.agent-box/config.json` `ro`. *My call:* the system mounts that every Linux
needs, and the ones whose paths are computed at launch, stay in code as the
sandbox layer: `/usr`, `/etc`, the resolv.conf realpath fix, the CA-store fix,
`/bin`, `/sbin`, `/lib`, `/lib64`, passwd/group over `/etc`, `/dev`, `/proc`.
The README gets a "moving from before" note: anyone who relied on `/opt` etc.
must add them to the host config.

### Layers

**Two passes** (Chris). The home decides several built-in mounts (the home
itself, the per-arch siblings, the per-home `/tmp` dir), and a host or project
file can change it. So pass 1 walks the layers for `home` only (built-in <
host < project < `-H`); pass 2 builds the mount list below with that final
home. Otherwise a home changed by the host layer would leave the per-arch
siblings pointing at the old one.

Lowest to highest precedence:

1. **built-in** — what Agent Box itself mounts: the per-home `/tmp` dir, the
   home at `$HOME`, the per-arch siblings over it, plus the built-in
   `config.json`'s hides.
2. **sandbox** — the sandbox plugin's system mounts (bwrap: the list above;
   podman: none, its rootfs is the image).
3. **host** — `~/.agent-box/config.json`.
4. **project dir** — the project (`-a`, default cwd), rw.
5. **project config** — `~/.agent-box/config/<dir>_<hash>.json`. *My call:*
   a layer above the project dir so a project file's `"ro"` naming the project's
   own full path overrides the rw project mount instead of being a same-layer
   conflict.
6. **user** — `-w`, `-r`, `-x` on the command line.
7. **skill** — the bundled skill, on top of everything (Chris), so it always
   makes it in, even under a user mount at or above its path.

### Block (Chris)

Blocking path `P` refuses a mount (any layer's `rw`/`ro`, the project dir, or
`-H`) whose path **equals `P` or is an ancestor of `P`** (mounting a parent
would expose `P`, and a hide can't put back what's under it). Paths **inside**
`P` stay allowed when named directly: blocking `~/.ssh` refuses `-r ~/.ssh`
but allows `-r ~/.ssh/known_hosts`. An entry ending in **`/*`** (Chris) also
refuses everything inside `P`: `~/.agent-box/config/*` refuses
`~/.agent-box/config`, its ancestors, and every file under it. `/*` at the
end is the only pattern; `*` anywhere else → error. Hides are never blocked (they only take away).
Matching compares the request in both its given and `realpath` form against
each entry in raw and resolved form (`/var/run` → `/run`; macOS `/tmp`,
`/var`, `/etc` → `/private/…`; a symlinked `$HOME`), by path components
(`~/homex` is not inside `~/home`). A refusal exits 1 (`Error: refusing to
mount <path>: it is or contains blocked <entry> (<file>)`) before anything is
created or any sandbox runs.

Built-in `block` list:

| Entry | Why |
|---|---|
| `~` | the real home over the Agent Box home exposes everything; also refuses `/home`, `/` |
| `~/.agent-box` | host-only Agent Box files; inside it (another home, `opencode/…`) is allowed when named |
| `~/.agent-box/config.json`, `~/.agent-box/config/*` | a writable config lets the agent widen its sandbox (Chris) |
| `~/.agent-box/hidden-dir`, `~/.agent-box/hidden-file` | the hide placeholders: a rw mount would let the agent chmod or fill them, breaking every hide |
| `/run/*`, `/var/run/*` | container-runtime and D-Bus sockets, systemd, munge, `/run/user/<uid>` agents |
| `/proc/*` | |
| `/System`, `/Library`, `/Applications`, `/Volumes` | macOS system roots |

Block is for structural paths only. Keys, logins, browser profiles and
sockets are default **hides** (Chris): a hide still lets their parent be
mounted, and rule 4 makes any mount inside one an error, so nothing in them
can ever be mounted.

`-H` gets the same check, plus (podman on macOS) a refusal of a home outside
`$HOME`, which the VM can't reach. The removed implementation is in the
home-dir PR's history (`core._check_one`, `check_mount_paths`,
`check_home_path`, commit 4cc8bb1).

Considered and left out by Chris: blocking the Agent Box checkout, `/tmp`
sockets, `/dev`, a generic socket/device check, a read-write-only block list,
a warning tier for cloud credentials.

### Hide

`-x PATH` (repeatable) and `hide` in any config file. A hide keeps **host**
content out of the sandbox — Agent Box's own files (e.g. the home's `.ssh` at
`~/.ssh`) need no hiding. So a hide is always about the host path `P`:

- **Not visible from the host → skip.** Find the entry at `P`, else its nearest
  ancestor entry, in the list as it is before rule 2 drops anything. Hide only
  if that entry shows the host's own `P` there — a bind whose `src` + the
  remaining relative path is `P` (the project, `rw`/`ro`, `-w`/`-r`, a
  same-path sandbox mount like bwrap's `/etc`). The home, the toolchain, a
  tmpfs, or nothing → the host's `P` isn't in the sandbox → skip.
- **Missing on the host → skip**, so the sandbox never creates an empty
  mountpoint on the host.
- **Symlink** in `P` or any of its components: a `-x` from the command line is
  an error that names the resolved path (the user may think they're protecting
  something they aren't).
- File vs dir comes from `lstat(P)`.
- *My call:* skips of **command-line** `-x` warn; skips of **config-file**
  hides are silent, and a config hide with a symlinked component is applied at
  its `realpath` instead of erroring. Otherwise the built-in defaults would
  warn or fail on every launch (most aren't mounted, and `~/.config` symlinked
  into a dotfiles repo is common).

Built-in `hide` list (Chris: every key and key dir; e.g. mounting
`~/.config` hides `google-chrome`, `chromium`, `containers` and Firefox):

- keys and logins: `~/.ssh`, `~/.gnupg`, `~/.aws`, `~/.azure`, `~/.kube`,
  `~/.netrc`, `~/.git-credentials`, `~/.docker/config.json`, `~/.config/gh`,
  `~/.config/glab-cli`, `~/.config/gcloud`
- OS credential stores: `~/.local/share/keyrings`, `~/.local/share/kwalletd`,
  `~/Library/Keychains`
- browser profiles: `~/.mozilla`, `~/.config/mozilla`, `~/snap/firefox`,
  `~/snap/chromium`, `~/.config/google-chrome`, `~/.config/chromium`,
  `~/Library/Application Support/Firefox`, `~/Library/Application
  Support/Google/Chrome`, `~/Library/Application Support/Chromium`,
  `~/Library/Safari`, `~/Library/Cookies`
- container state and sockets: `~/.local/share/containers`,
  `~/.config/containers`, `~/.docker/run`, `~/.colima`, `~/.lima`

Most do nothing on a given launch (rule 3: the host's path isn't in the
sandbox unless a parent is mounted), which is why config-file hides skip
silently.

### How a hide is mounted (Chris: deny, don't just empty)

- **dir:** read-only bind of `~/.agent-box/hidden-dir`, an empty dir with mode
  0000.
- **file:** read-only bind of `~/.agent-box/hidden-file`, an empty file with
  mode 0000 (instead of `/dev/null`).

Created by the launcher (like `ensure_agent_box`) with mode 0000, re-chmodded
0000 on every launch, and refused if not a real dir/file owned by us. Tested
(bwrap; rootless podman 5.4.2, Debian/aarch64): under **bwrap** listing,
reading and writing fail with "Permission denied" — a clearer signal than an
empty dir. Under **podman**, container root bypasses the mode, so the agent
sees an empty dir/file; writes still fail ("Read-only file system"). No
weaker than an empty dir, so the same mechanism is used for both. The dir
stays empty because the bind is read-only and rule 4 forbids mounts inside a
hide.

Documented limits: only contents are hidden, the name stays visible; a
hardlink, or another mount reaching the same file by another path, bypasses
it; the covered path can't be renamed/removed in the sandbox (`EBUSY`);
siblings can be created normally.

### Rules the planner applies

Paths from `-a`, `-w`, `-r` and config `rw`/`ro` are `realpath`'d before
planning, as today; hides are made absolute but not resolved (see Hide).
Built-in and sandbox destinations are sandbox paths and never resolved on the
host. "Inside" means strictly below, by path components.

0. **Block → error** (see Block).
1. **Same path twice in one layer → error**, whatever the kinds (`-w X -w X`,
   `-w X -r X`, `-x X -r X`; or the same within one config file). Replaces
   today's silent dedupe and "rw wins" warning in `core.normalize_paths`. In
   the built-in/sandbox layers it's a code bug, caught by tests.
2. **Same path in different layers → the higher layer wins**, silently
   (Chris: everything but a block can be overridden by a higher layer, so the
   hierarchy stays clear) — including a project/user mount replacing a
   built-in one (`-r ~/.claude` to test the host's real config), a hide
   replacing a mount, and a mount replacing a lower layer's hide (`-r
   ~/.config/gh` uncovers it).
3. **Hide checks** (see Hide).
4. **An entry strictly inside an applied hide → error** (Chris: e.g. a project
   file mounting something inside a built-in or host hide; the project file
   must override the hide itself instead, by mounting at its path), naming both paths and
   layers, in either direction. Checked after 1–3, so it only bites when the
   hide is actually applied (rule 3); to uncover part of a hidden tree, mount
   at the hide's own path instead (rule 2). An inside mount can't simply win
   here: its mountpoint would have to be created in the read-only 0000
   placeholder. (Tested: bwrap can't create the
   mountpoint, podman writes it into the shared placeholder on the host.)
5. **Missing paths.** A path is missing if it's a bind source that doesn't
   exist, or a mountpoint that doesn't exist where it would be created (under
   the nearest ancestor entry, when that is a host bind, at `ancestor.src` +
   the relative path, `lexists`).
   - **Agent Box's own** — anything under the home root, the per-home `/tmp`
     dir or `~/.agent-box`: already created by `Home.prepare` /
     `ensure_agent_box` (nothing new to create here — Chris asked, and that
     was confirmed). The planner only has to recognise these paths so it
     doesn't report them. A `-w ~/src/x` mountpoint therefore lands as an
     empty dir inside the home, as today.
   - **Built-in mounts always mount** (Chris, for the skill under `-r
     ~/.claude`). If a built-in entry's mountpoint is missing inside a host
     bind, the launcher creates that empty dir **on the host** before launch
     (bwrap can't create it under a read-only bind; podman would anyway).
     *My call:* the same for the per-arch siblings (e.g. under `-r ~/.local`),
     since they're plumbing like the skill. The skill and per-arch entries
     sort after their parents, so they are always mounted last within them.
   - **A missing `rw` source → error; a missing `ro` source → warning, and the
     mount is skipped** (Chris). *My call:* this applies on every layer, so a
     `-r` typo on the command line warns too (flagged — the old rule was an
     error for every user mount).
   - **A mountpoint that would be created inside a host path** (under the
     project, a sandbox system mount, or any `rw`/`ro`) for a non-built-in
     entry → error, listing each path and the mount that needs it ("create it
     or mount something narrower"). Rule 4 is the hide case of this.
   - Sandbox mounts marked optional (bwrap's `--ro-bind-try`: `/lib64`, the
     resolv.conf and CA-store fixes, …) are skipped silently when absent.
   - A tmpfs/dev/proc ancestor or none (bwrap's in-memory root, podman's
     image) creates nothing on the host: fine.
   `--print-mounts` reports what would be created, but creates nothing.
6. **Sort** by path components (stable; a parent always precedes its
   descendants).

### Mount entry and rendering

An entry carries destination, source (bind kinds), kind, layer, origin (file
or flag, for messages) and an optional flag (bwrap `--ro-bind-try`). Kinds:
`rw`, `ro`, `hide` (resolved by the planner to a `ro` bind of a placeholder —
renderers never see `hide`), and bwrap-only `tmpfs`, `dev`, `proc`. Each
sandbox plugin supplies its sandbox-layer entries and a renderer from one
entry to argv (`--bind`/`--ro-bind`/`--ro-bind-try`/`--dev`/`--proc`; `-v
src:dst[:ro]`). Non-mount argv (bwrap `--clearenv`, `--unshare-*`,
`--die-with-parent`, `--chdir`, env; podman `-w`, `-e`, `--security-opt`)
stays where it is.

The plan is computed once in `cli.main` after config loading and carried on
`RunContext` (replacing `arch_binds`, `skill`, `volumes`, `ro_volumes`);
`build_run_argv` renders it in order. `Sandbox.install` uses the built-in
entries (minus the skill) plus the sandbox layer — no host, project or user
layer — rendered the same way, so run and install can't drift. New modules:
`agtbox/config.py` (load, validate, merge the JSON layers) and
`agtbox/mounts.py` (entry type, planner, block check, tree printer).

### `--print-mounts`

A flag before the harness name. Discovery, parsing, config loading, sandbox
resolution, planning, print, exit 0 — **no side effects** (no `Home.prepare`,
placeholder creation, image build, install or launch). Warnings to stderr;
errors exit non-zero. One line per entry, indented under its nearest ancestor
entry: path, kind, source when it differs from the path, and the layer. Each
entry that would be created or that was skipped is marked. Budget ~20 lines +
one test.

Example (bwrap, launched from `~/src/proj` with `-r ~/src -x
~/src/client-x`; sandbox system mounts abbreviated):

```
/                     (bwrap root)
  /usr                ro                                   sandbox
  /etc                ro                                   sandbox
    /etc/passwd       ro  ~/.agent-box/passwd              sandbox
  /tmp                rw  /tmp/chris/agent-box/home_3f2a…  built-in
  /home/chris         rw  ~/.agent-box/home                built-in
    .cache            rw  ~/.agent-box/home/.cache_aarch64 built-in
    .claude/skills/agent-box  ro  <repo>/skills/agent-box  built-in
    .local/bin        rw  ~/.agent-box/home/.local/bin_aarch64  built-in
    src               ro                                   user
      src/client-x    hide (dir)                           user
      src/proj        rw                                   project dir
```

### Docs to update

`README.md`: `-x`, `--print-mounts`, ordering and layers, the three config
files and their keys with an example, each built-in block and hide entry and
why, hide limits, and the moved bwrap mounts. `CLAUDE.md`: the architecture
(config layers, planner, block, hide mechanics, the bwrap list shrinking),
the flags line. `TODO.md`: remove items 1–3, renumber the network item, and
drop its references to `<project>/.agentbox/`.

## Decided with Chris

- Path-hierarchy order (approach A); sandbox classes only render.
- One JSON config file per layer: built-in in the repo, host
  `~/.agent-box/config.json`, project `~/.agent-box/config/<dir>_<hash>.json`.
  Project config is rolled into this PR.
- The built-in file holds the default home and the blocks; the host file can
  change the home and add default mounts like `/uenv`.
- Built-in blocks include `~/.agent-box/config.json` and
  `~/.agent-box/config/*`.
- `block` is a top-level key, not under `mounts`. A trailing `/*` also blocks
  everything inside the path.
- bwrap's base mounts stay in code (a `bwrap.json` wouldn't shorten it).
- **Block** = the path and any ancestor can't be mounted; paths inside can when
  named directly; a trailing `/*` blocks inside too. Block is for structural paths
  (`~`, `~/.agent-box` and its config, `/run/*`, `/proc/*`, macOS roots).
- **Default hides** = every key and key dir (`~/.ssh`, `~/.gnupg`, browser
  profiles, keyrings, CLI logins, container sockets); nothing inside a hide
  can be mounted.
- **Hide** = `-x`, repeatable; any mount strictly inside a hide → error; no
  per-hide placeholder dirs.
- Hides use mode-0000 placeholders (dir and file), not an empty dir and
  `/dev/null`.
- Missing mount source: `rw` → error, `ro` → warning.
- The bundled skill always mounts (last within its parent), even if that
  leaves an empty dir on the host.
- Same path twice in one layer → error; across layers the higher wins —
  everything except blocks, which layers can only add to.
- Hides apply only when the host path would actually reach the sandbox.
- A mount inside an applied lower-layer hide → error; override the hide at
  its own path instead.
- Config paths are absolute or `~/…`; no relative paths.
- Agent Box's own missing dirs: nothing new — `Home.prepare` already creates
  them.
- `--print-mounts` as a tree.

## My calls (flag in review)

- The exact hide list (Chris set the rule: every key and key dir).
- Config-file hides skip silently and resolve symlinks; command-line `-x`
  warns on skip and errors on a symlink.
- The missing-`ro`-is-a-warning rule also covers `-r` on the command line.
- The per-arch built-in mounts get the skill's "always mount" treatment.
- Project dir and project config are separate layers (config above).
- Unknown keys / bad types / bad JSON → error.
- System mounts every Linux needs stay in code; only `/udsl`, `/cpe`, `/uenv`
  and `/opt` move to host config.
- Modules `agtbox/config.py` and `agtbox/mounts.py`.
