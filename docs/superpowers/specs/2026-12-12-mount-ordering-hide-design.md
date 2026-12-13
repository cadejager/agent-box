# Mount ordering + a "hide" mount — design

Branch: `mount-ordering-hide`. TODO.md item 2. Discussed with Chris 2026-12-12.

> **Status: paused, not yet approved.** Chris decided (2026-12-12) to do the
> Agent Box home dir (TODO.md item 1) *first*, as its own PR: it replaces most
> harness config binds with one mounted home, which changes the harness layer,
> the Agent Box dirs this design protects, and rule 5's exception. Before
> planning this item, re-read it against the landed home-dir layout and settle
> the **Open questions** at the end. The planner/ordering/hide core below is
> layout-independent and is decided.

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

Items 3 (host config) and 4 (per-project config) of TODO.md build on this: they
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
- Non-goal: the host config file and project config (items 3, 4) — but the
  design must leave a slot for their layers.
- Non-goal: moving machine-specific system mounts (`/cpe`, `/uenv`, `/opt`,
  `/udsl`) out of bwrap — that's item 3. They just become entries in the list.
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
   the toolchain and cache; for podman the toolchain and cache.
2. **harness** — `core.SHARED_BINDS` + `harness.binds` (incl. `skill_bind`,
   `claude_binds`). `seed` entries are not mounts and stay out of the list.
   After the home-dir PR this layer is much smaller (per-arch binds over the
   home, the bundled skill).
3. **user** — `-w`, `-r`, `-x` on the command line, **and the project dir**
   (`-a`, default cwd). The project is the user's choice, and Chris wants it to
   win over a harness bind at the same path (running from inside `~/.claude`
   is "the harness's problem"), so it ranks with the user's flags. Consequence
   of rule 1: `-w`/`-r` of exactly the project path is a same-layer duplicate
   → error (proposed; see Open questions).

Chris's order is *global config < harness config < what the user specifies*.
Item 3's host config is "global", so it will sit with or just above built-in,
below harness; item 4's project config is the user's, between harness and CLI
flags. Exact placement is item 3/4's decision. The planner takes layers as an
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
   is dropped. **Decided:** this includes a user mount or the project replacing
   a harness config bind — e.g. `-r ~/.claude` to test the real, unsandboxed
   Claude config inside the sandbox. Never an error. A warning is printed when the dropped entry is a *harness*
   bind (it may carry a login the harness needs); replacing a built-in (e.g.
   a `-w` replacing a toolchain or system mount) is silent. A hide at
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

### Interaction of same-path mounts with config mounts (decided)

User mounts and the project mount a host path at the *same* path; config
(harness) binds mount an Agent Box dir at a *different* path. Reviewed
2026-12-12; Chris's decisions:

- **A user/project mount at or inside a config bind's destination** — allowed,
  higher layer wins (rule 2). E.g. `-r ~/.claude` (real config replaces the
  sandbox's), `-r ~/.claude/projects` (real dir grafted inside the sandbox's
  config), running from inside `~/.claude`. Not an error.
- **The same files visible at two paths** (e.g. `-r ~/.config/agent-box/claude`
  shows Claude's config at that path *and* at `~/.claude`) — fine and useful:
  the agent sees it at the path Chris sees. Consequence: a `-x` on one of the
  two paths doesn't hide the other (add to the hide limits in the docs).
- **Mounting a parent of Agent Box's dirs** (e.g. `-r ~/.config`) exposes the
  host-only files in them. The ban (see Ban list) must protect only those
  host-only parts — not whole Agent Box trees, because mounting a harness
  subdir (e.g. `-r ~/.config/agent-box/opencode` into a Claude session to
  debug opencode) is a real use. After the home-dir PR the host-only files live
  in their own place (`~/.agent-box/`, proposed), which makes this simpler.
- Symlinks inside a mounted tree resolve inside the sandbox's namespace, so
  they can't reach a host path that isn't mounted. Hardlinks can (documented
  limit).

### How a hide is mounted

- **file:** read-only bind of `/dev/null` over it (reads empty; shows as a char
  device). Works on both sandboxes.
- **dir:** read-only bind of one shared, always-empty host directory,
  `~/.local/state/agent-box/empty` (created by `ensure_sources`; top-level
  `AGENT_STATE` is host-only — only per-harness subdirs are mounted; moves to
  wherever the home-dir PR puts host-only files). Same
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

### Ban list (proposed — not yet approved, see Open questions)

`-w`/`-r` (and the project) refuse these. Read-only does not stop `connect()`
on a unix socket or writes to a device node, so sockets/devices are banned
outright, not just rw. Matching: `realpath` the request and compare with each
entry in raw and resolved form (`/var/run` → `/run`; macOS `/tmp`, `/var`,
`/etc` → `/private/…`); refuse if the request **equals, is inside, or is an
ancestor of** a banned path. Researched by a subagent 2026-12-12.

Decided by Chris: `/`, `/home`, `$HOME` and its ancestors, `~/.ssh`. Anything
below `~/<something>` (incl. single files in `~`) is allowed unless listed.

**Hard ban (rw and ro), proposed:**
- Agent Box's host-only files (host config, approved hashes, OpenCode master
  credentials, the bwrap passwd/group overlays) — exact set depends on the
  home-dir layout; *not* the harness config subdirs (see above).
- `/run`, `/var/run` — docker/podman/containerd/libvirt sockets, system D-Bus,
  systemd, munge (HPC: `sbatch` outside the sandbox), sssd, and
  `/run/user/<uid>` (session bus → `systemd-run --user`, ssh/gpg agents,
  rootless podman API, Wayland, PipeWire).
- `/tmp` itself and its known sockets/secrets: `/tmp/.X11-unix`,
  `/tmp/.ICE-unix`, `/tmp/ssh-*`, `/tmp/krb5cc_*`, `/tmp/tmux-<uid>` (X11
  keystroke injection, ssh-agent, Kerberos tickets, `tmux send-keys`).
  Ordinary `/tmp/<proj>` stays allowed.
- `/proc` (host `/proc/<pid>/{root,mem,environ}` of own processes), `/dev`
  (TIOCSTI via ttys/pts, `/dev/kvm`, `/dev/fuse`, `/dev/shm`).
- `~/.ssh`, `~/.gnupg` (keys; gpg-agent socket).
- Container runtime state: `~/.local/share/containers` (image store — poisoning
  the agent-box image; on macOS the podman-machine SSH key = root in the VM),
  `~/.config/containers` (hooks/runtime config run on the host), Docker
  Desktop/Colima/Lima state (`~/.docker/run`, `~/.colima`, `~/.lima`).
- Credential stores with no agent use: `~/.password-store`,
  `~/.local/share/keyrings`, `~/Library/Keychains`, browser profiles
  (`~/.mozilla`, `~/.config/{google-chrome,chromium,BraveSoftware}`,
  `~/Library/Application Support/{Google,Firefox}`, `~/Library/Cookies`),
  password managers (`~/.config/{1Password,Bitwarden}`).
- The Agent Box checkout as an **extra `-w`** (a writable launcher = escape on
  the next run). Running *from* the checkout as the project stays allowed
  (Chris develops Agent Box with agents; that launcher is the one being run).
- macOS: `/System`, `/Library`, `/Applications`, `/Volumes` (never useful).

**Generic check:** refuse a request that `stat`s as a socket, char or block
device (catches sockets in unpredictable places).

**Ban rw only (ro is fine for debugging), proposed:**
- Next-login code execution: shell rc files (`~/.bashrc`, `~/.bash_profile`,
  `~/.profile`, `~/.zshrc`, `~/.zprofile`, `~/.config/fish`),
  `~/.config/systemd/user`, `~/.config/autostart`, `~/.config/environment.d`,
  `~/.pam_environment`, `~/.xprofile`, `~/.xinitrc`, `~/.local/bin`, `~/bin`,
  `~/.gitconfig`, `~/.config/git`, macOS `~/Library/LaunchAgents`. Open-ended;
  keep it short and say so in the docs.
- `/sys` (ro useful: lscpu/GPU/cgroups; rw reaches delegated cgroups).
- System dirs bwrap already binds ro (`/usr`, `/etc`, `/bin`, `/sbin`,
  `/lib*`, `/opt`, `/var/lib/ca-certificates`) — rw is useless (root-owned) and
  could shadow the passwd/resolv.conf overlays. **Under podman ban them even
  ro**: they'd shadow the image's own `/usr`/`/etc` (Mach-O on macOS).

**Not banned (proposed):** cloud/tool credentials an agent might legitimately
drive (`~/.aws`, `~/.kube`, `~/.docker/config.json`, `~/.config/gcloud`,
`~/.netrc`, `~/.git-credentials`, `~/.npmrc`, host `~/.config/gh`, the real
`~/.claude`, shell history) — no warning tier, to keep the code small.
Root-only paths (`/boot`, `/root`, `/etc/shadow`, keytabs, `munge.key`) are
already protected by host permissions; `/var/log`, Slurm config, HPC data dirs
(`/scratch`, `/lustre`, `/gpfs`) are useful.

**Shape in code:** two path tables (hard ban, rw-only ban) plus the socket/
device check, applied to user-layer entries only. No env-var-derived checks
(`$SSH_AUTH_SOCK`, `$XDG_RUNTIME_DIR`, …) — proposed out to keep it small; the
tables already cover their usual locations.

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
the sandbox's built-in entries only — no harness or user layer (so no
project) — rendered the same way, so run and install can't drift.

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
lands it, and update item 4's "Exclusion when mounting `~`" paragraph: mounting
`~` is now banned).

## Decided with Chris

- Order = path hierarchy, independent of flag order (approach A); the sandbox
  classes only render the finished list.
- Precedence: built-in < harness < user; same path in one layer is an error,
  even with the same permission.
- User mounts and the project may replace or nest inside config binds; the
  same files at two paths is fine.
- Bans so far: `/`, `/home`, `$HOME` and its ancestors, `~/.ssh`; anything
  below `~/<x>` allowed unless the (proposed) ban list says otherwise.
- Do the Agent Box home dir first; this item follows it.
- `-x PATH`, repeatable. Missing path → skip with a warning.
- Any mount strictly inside a hide → error, in either direction.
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
  those mountpoints (revisit after the home-dir PR).
- Names and module placement of the entry type and planner (a new
  `agtbox/mounts.py` is the obvious home), the exact warning/error text, and
  the tree's formatting.

## Open questions (settle before planning)

1. **Ban list** — approve, trim or extend the proposed hard-ban and rw-only
   tables, the socket/device check, and the checkout rule (banned as an extra
   `-w`, allowed as the project). Also: no warning tier for cloud credentials;
   no env-var-derived socket checks.
2. **Project in the user layer** — then `-w`/`-r` of exactly the project path
   is a same-layer duplicate → error. Alternative: a separate "project" layer
   between harness and user (so `-r <project>` makes the project read-only
   without an error). Item 4's project config needs a slot near here too.
3. **My calls awaiting review:** warn when a harness bind is replaced (silent
   for built-ins); hide existence/type judged by the sandbox's view and before
   rule 2's drop; `-x` realpath'd like `-w`/`-r`; rule 0 covers ancestors of
   `$HOME` and `-a`; `agtbox/mounts.py` as the module.
4. **After the home-dir PR:** re-derive rule 5's "Agent Box's own dirs"
   exception, the host-only paths in the ban list, the empty-dir location for
   dir hides, rule 3's `~/.ssh` example, and the `--print-mounts` example
   against the new layout.
