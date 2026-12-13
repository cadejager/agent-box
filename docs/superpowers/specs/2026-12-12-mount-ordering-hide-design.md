# Mount ordering + a "hide" mount — design

Branch: `mount-ordering-hide`. TODO.md item 2. Discussed with Chris 2026-12-12.

> **Status: paused.** Chris decided (2026-12-12) to do the Agent Box home dir
> (TODO.md item 1) *first*, as its own PR: it replaces most harness config
> binds with one mounted home and moves Agent Box's host-only files. The
> planner, layers, ordering, hide, ban and symlink rules below are decided.
> What depends on the home-dir layout is listed under **Revisit after the home
> dir** and will be re-derived with Chris once that PR lands; then this doc
> gets its plan.

## Why

Two things users want from `-w`/`-r`, neither of which works reliably today:

1. **A nested mount overrides its parent, whatever order the flags are typed.**
   `-w ~/src/proj -r ~/src` works; `-r ~/src -w ~/src/proj` does not. bwrap
   applies mounts in argv order and `Sandbox.bind_args` emits harness binds,
   then all `-w`, then all `-r`, all *after* bwrap's built-in mounts. So a
   late `-r` covers any earlier mount below it — another `-w`, the project, the
   toolchain, harness config — making it read-only.
2. **Mount a big tree and carve out exceptions** — e.g. `-r ~/src` but hide
   `~/src/client-x`. There is no way to hide a path today.

Items 3 (host config) and 4 (per-project config) build on this: they add more
sources of mounts, so ordering and conflict rules have to live in one place.

## Goals / non-goals / anti-goals

- Goal: mounts are applied **in path-hierarchy order** (parent before child),
  independent of flag order or which part of the code added them.
- Goal: a new mount kind, **hide** (`-x PATH`), that makes a path's contents
  invisible.
- Goal: **one** place decides the final mount list (layers, conflicts, bans,
  hide validation, ordering). The sandbox classes only turn a finished list
  into their own argv — they never sort, dedupe or validate.
- Goal: a short **ban list** of paths that may never be mounted.
- Goal: `--print-mounts` shows the final list as a tree and exits.
- Non-goal: host config / project config files (items 3, 4) — but leave room
  for their layers.
- Non-goal: moving machine-specific bwrap mounts (`/cpe`, `/uenv`, `/opt`,
  `/udsl`) out of the code — item 3. Here they just become entries.
- Anti-goal: a launch that creates files or dirs on the real system as a side
  effect of mounting.
- Anti-goal: hide state that accumulates on disk (per-hide placeholder dirs —
  considered and rejected, see "Mounts inside a hide").
- Anti-goal: a hide that silently doesn't hide, or a requested mount that
  silently disappears.
- Anti-goal: a long list of warnings. The only planned warning is a skipped
  hide of a missing path.

## Constraints

- Python 3.9 floor, stdlib only.
- bwrap applies mounts in argv order; it cannot create a mountpoint inside a
  read-only mount ("Can't create file …: Read-only file system").
- podman sorts mounts parent-before-child itself (verified, 5.4.2) and rejects
  two mounts at one destination ("duplicate mount destination"). A
  pre-sorted, deduplicated list is consistent with that.
- podman `--tmpfs` does **not** cover a directory inside a bound directory (the
  real contents stay visible), so a dir hide can't be a tmpfs on podman.
- podman can't mount at `/` (container fails to start) — moot, `/` is banned.

## Approaches (Chris picked A)

- **A. One mount list, planned in one place.** Every mount is an entry tagged
  with its layer; one pure function applies the rules; each sandbox renders
  entries to argv. Fixes the covering bug for every mount, keeps the rules in
  one tested place, gives items 3/4 a list to add layers to. **Chosen.**
- B. Sort only harness binds + user flags; leave built-ins in place. Smaller,
  but a `-r` still covers toolchain and project. Rejected.
- C. Each sandbox orders its own mounts (podman already does). The rules would
  exist twice and drift. Rejected — Chris: the sandbox classes aren't
  responsible for organizing the mounts.

## The design

### Layers (Chris, 2026-12-12)

Lowest to highest precedence:

1. **built-in** — what Agent Box mounts regardless of sandbox: the toolchain
   and cache, the home dir (after item 1), and `/tmp` (see below). The
   harness's remaining binds after item 1 (per-arch dirs over the home, the
   bundled skill) also go here — *my call*: they are Agent Box plumbing like
   the toolchain, and the project and user layers may replace them.
2. **sandbox** — mounts a sandbox plugin owns: for bwrap the system dirs
   (`/usr`, `/etc`, resolv.conf and CA-store fixes, `/bin` … `/uenv`,
   passwd/group over `/etc`), `/dev`, `/proc`. podman has none today (its
   rootfs is the image). Each sandbox plugin supplies this layer's entries.
3. **project** — the project dir (`-a`, default cwd), rw.
4. **user** — `-w`, `-r`, `-x` on the command line. So `-r .` makes the
   project read-only (user beats project), with no error.

Items 3/4 add host-config and project-config layers; where they slot in is
their decision. The planner takes layers as an ordered list, so that's a data
change.

### `/tmp` (decided here, built in item 1)

The sandbox's `/tmp` is a host directory, `/tmp/<UID>/agent-box/<HOME_NAME>`,
so it persists across launches and the host's own `/tmp` clean-up policy
applies. Built in item 1 because it needs the home name. Notes for that PR:

- `/tmp` is world-writable, so another user could pre-create `/tmp/<UID>`.
  Create each level with mode 0700 and refuse to launch unless every level is
  a real dir (not a symlink) owned by the invoking user and not group/world
  writable.
- macOS podman: the podman VM shares `$HOME` (and `/var/folders`, where
  `$TMPDIR` lives) but not `/private/tmp`, so host `/tmp` isn't reachable
  there — needs a different base on macOS (e.g. under `$TMPDIR`). Verify.

### Rules the planner applies

Paths: `-a`, `-w`, `-r` are `realpath`'d before planning, as today. `-x` is
not resolved — see rule 3. Built-in and sandbox destinations are sandbox paths
and are never resolved against the host. "Inside" means strictly below,
compared by path components (`/a/bc` is not inside `/a/b`).

0. **Bans → error** (see Ban list). Applies to project and user mounts.
1. **Same path twice in one layer → error**, whatever the kinds (`-w X -w X`,
   `-w X -r X`, `-x X -r X`). The user fixes their flags. Replaces today's
   silent dedupe of repeated `-w`/`-r` and the "rw wins" warning in
   `core.normalize_paths`. In the built-in/sandbox layers it's a code bug,
   caught by tests.
2. **Same path in different layers → the higher layer wins**, silently. This
   includes the project or a user mount replacing a built-in harness bind
   (e.g. `-r ~/.claude` to test a real, unsandboxed config inside the sandbox)
   and a hide replacing a mount at the same path.
3. **`-x` checks** (against the list as it is *before* rule 2 drops anything,
   so a hide that replaces a mount sees that mount):
   - *Symlink → error.* If the path, or any component of it, is a symlink in
     what the sandbox would show there, refuse — the user may think they're
     protecting something they aren't (if it resolves inside the sandbox) or
     protecting nothing (if it doesn't). The message names the resolved path.
     *My call:* "any component", not just the last one, for the same reason.
   - *Missing → skip with a warning*, so the sandbox never creates an empty
     mountpoint on the host.
   - "What the sandbox would show": find the entry at that exact path, else
     the nearest ancestor entry; if it's a bind, look at `src` + the remaining
     relative path on the host; if it's a tmpfs/dev/proc or there is no
     ancestor (bwrap's in-memory root, podman's image), there's nothing to hide
     → skip with a warning. The same lookup decides file vs dir. **Pending
     Chris's OK** (asked 2026-12-12).
4. **Any entry strictly inside a hide → error**, naming both paths and layers,
   in either direction (a hide over a lower layer's mount, a user mount under
   a user hide, a hide inside a hide). Checked after rules 1–3.
5. **No new files on the real system → error.** For each surviving entry, take
   the nearest ancestor entry. If it's a host bind (rw or ro — podman creates
   mountpoints on the host even under ro; bwrap fails under ro, creates under
   rw) and `ancestor.src` + the relative path doesn't exist (`lexists`),
   mounting would create it on the host → error listing every such path and
   the mount that needs it ("create it or mount something narrower").
   tmpfs/dev/proc ancestors and no ancestor are fine. Rule 4 is the hide case
   of this with its own clearer message. **Exception:** paths inside Agent
   Box's own dirs are created by `core.ensure_sources` before launch (as the
   sandboxes do implicitly today, e.g. `skill_bind`'s mountpoint, pi's
   `~/.pi/agent/*`) — the exact set is re-derived after item 1.
6. **Sort** by path components (stable; a parent always precedes its
   descendants).

### Ban list (Chris, 2026-12-12)

Applied to project and user mounts (`-a`, `-w`, `-r`; not `-x`, which only
takes away). A request is refused if it **equals** a banned path or is an
**ancestor** of one — mounting a parent would expose the banned path, and a
hide can't then put back what's under it. Entries marked *subtree* also refuse
anything **inside** them. Matching compares the `realpath`'d request with each
entry in raw and resolved form (`/var/run` → `/run`; macOS `/tmp`, `/var`,
`/etc` → `/private/…`).

- `$HOME` — exact only (so `$HOME`, `/home`, `/` are refused;
  `$HOME/<any dir or file>` is allowed unless another entry bans it).
  Compared against both `core.HOME` and its `realpath`.
- *subtree*: `/run`, `/var/run` (container-runtime and D-Bus sockets, systemd,
  munge, `/run/user/<uid>` session bus / ssh-agent / gpg-agent).
- *subtree*: `/proc`.
- *subtree*: `~/.ssh`, `~/.gnupg`.
- *subtree*: rootless container state — `~/.local/share/containers`,
  `~/.config/containers`; Docker Desktop / Colima / Lima: `~/.docker/run`,
  `~/.colima`, `~/.lima`.
- *subtree*: OS-bundled credential stores — `~/.local/share/keyrings` (GNOME),
  `~/.local/share/kwalletd` (KDE), `~/Library/Keychains` (macOS).
- *subtree*: Firefox, Chrome, Chromium profiles, plus Safari as macOS's bundled
  browser — `~/.mozilla`, `~/.config/google-chrome`, `~/.config/chromium`,
  `~/snap/firefox`, `~/snap/chromium`, `~/Library/Application
  Support/{Firefox,Google/Chrome,Chromium}`, `~/Library/Safari`,
  `~/Library/Cookies`. (Not every browser/password manager — impossible to
  keep complete.)
- *subtree*: macOS system roots — `/System`, `/Library`, `/Applications`,
  `/Volumes`.

Considered and left out by Chris: banning the Agent Box checkout; `/tmp`
sockets, `/dev`, a generic socket/device check, a read-write-only ban list,
a warning tier for cloud credentials. (Agent Box's own host-only files are
re-checked after item 1, when they have their own dir.)

Shape in code: one table of `(path, subtree)` entries, `~` expanded at
runtime, checked by the planner.

### Interaction of same-path mounts with config mounts (decided)

Project and user mounts put a host path at the *same* path; config binds put
an Agent Box dir at a *different* path. Chris's decisions:

- A project/user mount at or inside a config bind's destination is allowed
  (rule 2): `-r ~/.claude`, `-r ~/.claude/projects`, running from inside
  `~/.claude` (the harness copes or doesn't).
- The same files visible at two paths (e.g. `-r ~/.config/agent-box/claude`
  plus the sandbox's `~/.claude`) is fine — the agent sees them where Chris
  does. Consequence for the docs: a `-x` on one path doesn't hide the other.
- Symlinks inside a mounted tree resolve inside the sandbox's namespace, so
  they can't reach an unmounted host path. Hardlinks can (documented limit).

### How a hide is mounted

- **file:** read-only bind of `/dev/null` (reads empty; shows as a char
  device). Same on both sandboxes.
- **dir:** read-only bind of one shared, always-empty host dir in Agent Box's
  host-only area (location set in item 1). Same on both sandboxes (bwrap's
  `--tmpfs` would work but podman's doesn't). Stays empty because rule 4
  forbids mountpoints inside a hide and the bind is read-only.

### Mounts inside a hide (why rule 4 is an error)

Tested, `-x ~/.ssh -r ~/.ssh/known_hosts` with the shared empty dir: bwrap
fails at launch (can't create the mountpoint in a read-only dir); podman
starts but writes an empty `known_hosts` into the shared empty dir on the
host. A per-hide dir with pre-created placeholders works on both but leaves
accumulating dirs; Chris chose the error, to revisit only if needed.

### Documented limits of hide

Only contents are hidden — the name stays visible. A hardlink, or another
mount reaching the same file by a different path, bypasses it. The covered
path can't be renamed/removed inside the sandbox (`EBUSY`); siblings can be
created normally.

### Mount entry and rendering

An entry carries destination, source (bind kinds), kind, layer, and an
optional flag (bwrap's `--ro-bind-try`). Kinds: `rw`, `ro`, `hide` (resolved
by the planner to a `ro` bind of `/dev/null` or the empty dir — renderers
never see `hide`), and bwrap-only `tmpfs`, `dev`, `proc`. Each sandbox plugin
supplies its **sandbox-layer entries** and a **renderer** from one entry to
argv (`--bind`/`--ro-bind`/`--ro-bind-try`/`--tmpfs`/`--dev`/`--proc`;
`-v src:dst[:ro]`). Non-mount argv (bwrap `--clearenv`, `--unshare-*`,
`--die-with-parent`, `--chdir`, env; podman `-w`, `-e`, `--security-opt`)
stays where it is.

The plan is computed once in `cli.main` and carried on `RunContext`;
`build_run_argv` renders it in order. `Sandbox.install` uses the built-in
toolchain/cache entries plus the sandbox layer — no project or user layer —
rendered the same way, so run and install can't drift. Module: a new
`agtbox/mounts.py` (entry type, ban table, planner, tree printer).

### `--print-mounts`

A flag before the harness name. Discovery, parsing, sandbox resolution,
planning, print the tree, exit 0 — **no side effects** (no `ensure_sources`,
image build, install or launch). Planning warnings to stderr; planning errors
exit non-zero. Each line is one entry indented under its nearest ancestor
entry, with path, kind and source when it differs from the path. Budget ~20
lines + one test; if it grows well past that, check with Chris.

### Docs to update

`README.md` (`-x`, `--print-mounts`, ordering/layers, bans, hide limits),
`CLAUDE.md` (architecture: planner, layers, bans, hide mechanics; the flags
line), TODO.md (remove item 2 in the PR that lands it; update item 4's
"Exclusion when mounting `~`" paragraph).

## Decided with Chris

- Path-hierarchy order (approach A); sandbox classes only render.
- Layers: built-in < sandbox < project < user.
- Same path twice in one layer → error, even with the same permission;
  across layers the higher wins, silently.
- `-x PATH`, repeatable; missing → skip with a warning; symlink → error.
- Any mount strictly inside a hide → error; no per-hide placeholder dirs.
- No new files on the real system → error.
- Ban list as above, incl. ancestors; applies to the project too.
- Sandbox `/tmp` = host `/tmp/<UID>/agent-box/<HOME_NAME>` (built in item 1).
- `--print-mounts` as a tree, ~20 lines.
- The Agent Box home dir (item 1) lands first.

## My calls (flag in review)

- The harness's remaining binds sit in the built-in layer.
- The symlink check covers every component of a `-x` path, not just the last.
- `/tmp/<UID>` ownership/permission checks; macOS needs another base.
- Module `agtbox/mounts.py`.

## Pending

- Rule 3's "what the sandbox would show" lookup — asked Chris 2026-12-12.

## Revisit after the home dir (with Chris)

- Rule 5's "Agent Box's own dirs" exception and which mountpoints
  `ensure_sources` creates.
- Whether Agent Box's host-only files need a ban entry.
- The empty dir's location for dir hides.
- `--print-mounts` example and the hide examples against the new layout.
