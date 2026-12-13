# Mount ordering + a "hide" mount — design

Branch: `mount-ordering-hide`. TODO.md item 1. Settled with Chris 2026-12-12.

## Why

Two things users want from `-w`/`-r`, neither of which works reliably today:

1. **A nested mount overrides its parent, whatever order the flags are typed.**
   `-w ~/proj -r ~` works; `-r ~ -w ~/proj` does not. bwrap applies mounts in
   argv order and `Sandbox.bind_args` emits harness binds, then all `-w`, then
   all `-r`, all *after* bwrap's built-in mounts. So a late `-r ~` covers not
   only `~/proj` but the toolchain (`~/.local/share/agent-box/<arch>`), the
   project dir and every harness config bind under `~`, making them read-only.
   (Mounting `~` itself is now banned — rule 0 — but the same covering happens
   with any `-r ~/src -w ~/src/proj`-style pair today.)
2. **Mount a big tree and carve out exceptions** — e.g. `-r ~/src` but hide
   `~/src/client-x`, or `-w ~/work` but hide `~/work/.secrets`. There is no way
   to hide a path today.

Items 2 (host config) and 3 (per-project config) of TODO.md build on this: they
add more sources of mounts, so the ordering and conflict rules have to live in
one place first.

## Goals / non-goals / anti-goals

- Goal: mounts are applied **in path-hierarchy order** (a parent before its
  children), independent of flag order or which part of the code added them.
- Goal: a new mount kind, **hide**, that makes a path's contents invisible.
- Goal: **one** place decides the final mount list (ordering, conflicts,
  hide validation); the sandbox classes only translate a finished list into
  their own argv. They do not sort, dedupe or validate.
- Goal: `--print-mounts` shows that final list as a tree and exits.
- Non-goal: the host config file and project config (items 2, 3) — but the
  design must leave a slot for their layers.
- Non-goal: moving machine-specific system mounts (`/cpe`, `/uenv`, `/opt`,
  `/udsl`) out of bwrap — that's item 2. They just become entries in the list.
- Non-goal: mounting `/` — never a real use case (and banned below anyway).
- Anti-goal: mounting `~`. Banned (rule 0): every built-in and harness mount
  lives under `~`, so mounting it means mounting over the user's real home.
- Anti-goal: a launch that creates files or dirs on the real system as a side
  effect of mounting (rule 5).
- Anti-goal: hide state that accumulates on disk (e.g. per-hide placeholder
  dirs). Considered and rejected, see "Mounts inside a hide".
- Anti-goal: a hide that silently doesn't hide, or a mount the user asked for
  that silently disappears.

## Constraints

- Python 3.9 floor, stdlib only.
- bwrap applies mounts in argv order; it cannot create a mountpoint inside a
  read-only mount ("Can't create file …: Read-only file system").
- podman sorts mounts parent-before-child itself (verified, 5.4.2) and rejects
  two mounts at the same destination ("duplicate mount destination"). Handing
  it a pre-sorted, deduplicated list is consistent with that.
- podman `--tmpfs` does **not** cover a directory inside a bound directory (the
  real contents stay visible) — so a dir hide can't be a tmpfs on podman.

## Approaches (Chris picked A)

- **A. One mount list, planned in one place.** Every mount is an entry tagged
  with the layer it came from; one pure function sorts, resolves conflicts and
  validates hides; each sandbox renders entries to argv. Only option that fixes
  `-r ~` covering the toolchain, keeps the rules in one tested place, and gives
  items 2/3 a list to add layers to. **Chosen.**
- B. Sort only harness binds + user flags; leave built-ins where they are.
  Smaller, but `-r ~` still covers toolchain and project. Rejected.
- C. Each sandbox orders its own mounts (podman already does). The conflict
  and hide rules would exist twice and drift. Rejected — Chris: "the sandbox
  classes aren't responsible for organizing the mounts".

## The design

### Layers and precedence

Each mount entry belongs to a layer. Lowest to highest:

1. **built-in** — what a sandbox always mounts: for bwrap the system dirs
   (`/usr`, `/etc`, the resolv.conf and CA-store fixes, `/bin` … `/uenv`,
   passwd/group over `/etc`), `/dev`, `/proc`, tmpfs `/tmp`, the tmpfs `$HOME`,
   the toolchain and cache; for podman the toolchain and cache. Plus the
   project dir (`-a`, default cwd) on both.
2. **harness** — `core.SHARED_BINDS` + `harness.binds` (incl. `skill_bind`,
   `claude_binds`). `seed` entries are not mounts and stay out of the list.
3. **user** — `-w`, `-r`, `-x` on the command line.

Chris's order is *global config < harness config < what the user specifies*.
Item 2's host config is "global", so it will sit with or just above built-in,
below harness; item 3's project config is the user's, between harness and CLI
flags. Exact placement is item 2/3's decision. The planner takes layers as an
ordered list, so adding them later is a data change, not a logic change.

### Rules the planner applies

User paths (`-a`, `-w`, `-r`, `-x`) are `realpath`'d before planning, as `-w`/`-r`
are today, so a symlinked path is mounted — or hidden — at its resolved
location. Built-in and harness destinations are sandbox paths and are **not**
resolved against the host (they stay `core.HOME`-based). Consequence on a host
with a symlinked `$HOME` (common on HPC): `-r ~` mounts the resolved path, which
is a different directory in the sandbox from the tmpfs `$HOME`, so it neither
overrides nor contains the harness binds — the same as today. "Inside" means strictly below, compared by path components
(`/a/bc` is not inside `/a/b`).

0. **A user mount of `$HOME` or any ancestor of it → error** (`-w ~`, `-r ~`,
   `-r /home`, `-r /`; compared against both `core.HOME` and its `realpath`, so a
   symlinked home can't sneak through). The project dir gets the same check
   (`-a ~` is an error). `-x` is not a mount and is exempt.
1. **Same path twice in one layer → error**, whatever the kinds (`-w X -w X`,
   `-w X -r X`, `-x X -r X`). The message names the path and the layer; the
   user fixes their flags. This replaces today's silent dedupe of repeated
   `-w`/`-r` and the "both rw and ro, rw wins" warning in
   `core.normalize_paths`. In the built-in/harness layers it means a code bug
   and is caught by tests.
2. **Same path in different layers → the higher layer wins**; the lower entry
   is dropped. A warning is printed when the dropped entry is a *harness*
   bind (it may carry a login the harness needs); replacing a built-in (e.g.
   `-w ~` replacing the tmpfs `$HOME`, `-w <project>`) is silent. A hide at
   exactly a harness bind's path therefore replaces it (`-x ~/.ssh` → the
   agent gets no SSH keys), with that warning.
3. **Hide of a path with nothing there → skipped with a warning**, so the
   sandbox never creates an empty mountpoint on the host. "Nothing there" is
   judged against **what the sandbox would see at that path**, not the host
   path: find the entry at that exact path, else the nearest ancestor entry;
   if it is a bind, look at `src` + the remaining relative path on the host;
   if it is a tmpfs/dev/proc, or there is no ancestor entry (podman: image
   content the launcher can't see), there is nothing to hide → skip with a
   warning. (Example: under bwrap `~` is a tmpfs, so `-x ~/.ssh` means the
   `~/.ssh` *harness bind*, i.e. `~/.config/agent-box/ssh`, not the host's
   `~/.ssh`.) The same lookup decides file vs dir. **This check runs against
   the list as it is before rule 2 drops anything** — otherwise a hide that
   replaces a harness bind would see only the tmpfs `$HOME` and be skipped.
4. **Any entry strictly inside a hide → error**, naming both paths and their
   layers — whether the user's `-x` covers a harness bind (`-x ~/.claude`
   covers `skill_bind`'s `~/.claude/skills/agent-box`) or a user mount sits
   under a user hide (`-x ~/.ssh -r ~/.ssh/known_hosts`). Includes a hide
   inside a hide. Checked after rules 1–3 (a skipped hide covers nothing).
5. **No new files on the real system → error.** For every surviving entry,
   look at what is at its destination in the sandbox *before it is mounted*:
   the nearest ancestor entry. If that ancestor is a host bind (rw or ro —
   podman creates mountpoints on the host even under a read-only bind; bwrap
   fails under ro and creates under rw) and `ancestor.src` + the relative path
   does not exist on the host (`lexists`), mounting would create it there →
   error, listing every such path and the mount that needs it, and telling the
   user to create it or mount something narrower. An ancestor that is a
   tmpfs/dev/proc, or no ancestor at all (bwrap's in-memory root; podman's
   image rootfs), creates nothing on the host and is fine. Rule 4 is the
   special case of this for hides and keeps its own clearer message.
   **Exception — Agent Box's own dirs:** when the would-be host path is inside
   `AGENT_CONFIG`, `AGENT_STATE`, `AGENT_CACHE` or `AGENT_TOOLS`, it is not "the
   real system": `core.ensure_sources` creates the missing mountpoint (dir, or
   empty file for a file source) before launch, as the sandboxes do implicitly
   today. This is what keeps today's nested harness binds working on a fresh
   box — `skill_bind` at `~/.claude/skills/agent-box` (inside
   `~/.config/agent-box/claude`, whose `skills/` may not exist yet) and pi's
   `~/.pi/agent/{bin,npm,git,tmp}` inside `~/.config/agent-box/pi`. The planner
   reports these as to-be-created (no error); `--print-mounts` doesn't create
   them.
6. **Sort** the surviving entries by path components (a stable sort, so a
   parent always precedes its descendants; siblings in any consistent order).

### How a hide is mounted

- **file:** read-only bind of `/dev/null` over it (reads empty; shows as a char
  device). Works on both sandboxes.
- **dir:** read-only bind of one shared, always-empty host directory,
  `~/.local/state/agent-box/empty` (created by `ensure_sources`; top-level
  `AGENT_STATE` is host-only — only per-harness subdirs are mounted). Same
  mechanism on both sandboxes (bwrap's `--tmpfs` would work there but not on
  podman). It stays empty because rule 4 forbids mountpoints inside a hide and
  the bind is read-only.

### Mounts inside a hide (why rule 4 is an error)

Tested on this box, `-x ~/.ssh -r ~/.ssh/known_hosts` with the shared empty dir:
bwrap fails at launch (can't create the `known_hosts` mountpoint in a read-only
dir); podman starts but writes an empty `known_hosts` into the shared empty dir
on the host, so every later hide isn't empty. A per-hide host dir with
pre-created placeholders works on both, but leaves dirs that accumulate; Chris
chose to error instead and revisit only if it proves needed.

### Documented limits of hide

Only contents are hidden — the name stays visible. A hardlink elsewhere, or
another mount that reaches the same file by a different path, bypasses it. The
covered path can't be renamed/removed inside the sandbox (`EBUSY`); siblings
can be created normally.

### Mount entry and rendering

An entry carries: destination path, source (bind kinds), kind, layer, and an
optional flag (bwrap's `--ro-bind-try`: skip if the source is missing). Kinds:
`rw`, `ro`, `hide` (resolved by the planner to a `ro` bind of `/dev/null` or
the empty dir — the renderer never sees `hide`), and bwrap-only `tmpfs`,
`dev`, `proc`. Each sandbox exposes:

- its **built-in entries** (bwrap: everything in `base_args` that is a mount;
  podman: toolchain + cache), and
- a **renderer** from one entry to argv (`--bind`/`--ro-bind`/`--ro-bind-try`/
  `--tmpfs`/`--dev`/`--proc`; `-v src:dst[:ro]`). Non-mount argv (bwrap's
  `--clearenv`, `--unshare-*`, `--die-with-parent`, `--chdir`, env; podman's
  `-w`, `-e`, `--security-opt`, …) stays where it is.

The planned list is computed once in `cli.main` and carried on `RunContext`;
`build_run_argv` renders it in order. The install path (`Sandbox.install`) uses
the sandbox's built-in entries minus the project dir — no harness or user
layer — rendered the same way, so run and install can't drift.

### `--print-mounts`

A flag (before the harness name, like the others). Runs discovery, parsing,
sandbox resolution and planning, prints the planned list as a tree, exits 0 —
**no side effects**: no `ensure_sources`, no image build, no install, no
launch. Warnings from planning still go to stderr; planning errors exit
non-zero as usual. Each line is one entry indented under its nearest ancestor
entry, showing path, kind and source when it differs from the path, e.g.:

```
/usr                         ro
/etc                         ro
  /etc/passwd                ro  ← ~/.local/state/agent-box/passwd
/home/chris                  tmpfs
  /home/chris/.claude        rw  ← ~/.config/agent-box/claude
    …/skills/agent-box       ro  ← <repo>/skills/agent-box
  /home/chris/.ssh           hide (dir)
```

Budget: ~20 lines of code + one test. If it grows well past that, stop and
check with Chris.

### Docs to update

`README.md` (`-x`, `--print-mounts`, the ordering/precedence rules, hide
limits), `CLAUDE.md` (architecture: the mount planner, layers, hide mechanics;
the "Common commands" flags line), and TODO.md (remove item 1 in the PR that
lands it, and update item 3's "Exclusion when mounting `~`" paragraph: mounting
`~` is now banned).

## Decided with Chris

- Order = path hierarchy, independent of flag order (approach A).
- Precedence: built-in < harness < user; same path in one layer is an error.
- `-x PATH`, repeatable. Missing path → skip with a warning.
- Any mount strictly inside a hide → error, in either direction.
- Mounting `~` (user flags) is banned.
- A launch that would create a file or dir on the real system → error.
- No per-hide placeholder dirs (cruft).
- `--print-mounts` as a tree, only if ~20 lines.

## Left to the builder / my calls (flag in review)

- Warn on a dropped harness bind, silent when a built-in is replaced.
- Hide existence/type judged against the sandbox's view (rule 3), not the raw
  host path, and before rule 2's drop.
- `-x` is `realpath`'d like `-w`/`-r`; built-in/harness destinations are not.
- Rule 0 also bans ancestors of `$HOME` (`/home`, `/`) and applies to `-a`.
- Rule 5's exemption for Agent Box's own dirs, with `ensure_sources` creating
  those mountpoints.
- The project dir is a built-in-layer entry (so `-w`/`-r` of the project path
  just overrides it instead of erroring).
- Names and module placement of the entry type and planner (a new
  `agtbox/mounts.py` is the obvious home), the exact warning/error text, and
  the tree's formatting.
