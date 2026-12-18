# Symlink-aware mount requests — design

Reworks PR #63 (`symlink-mounts`, now based on `main` after v0.2.0).

## Intent

Mount requests (`-r`, `-w`, config `mounts.rw`/`mounts.ro`) often go through
symlinks. On the work HPC hosts a few root-owned links point into NFS, e.g.
`/pe -> /mnt/pe/<arch>`: the shared tree is per arch, and admins re-point one link
per arch. Inside the sandbox those paths must work exactly as typed, so module
environments, scripts and logs read the same as on the host (path parity).

At the same time a rogue agent must not be able to use a symlink to widen its
access on the next launch. Today (`main`, v0.2.0) it can: the launcher binds
`realpath()` of every request, so if the agent replaces `proj/.git` in its rw
project with a link to the real `~/.ssh`, a later `-a proj -r proj/.git` mounts
the real `~/.ssh` (read-only) at `~/.ssh`, overriding the built-in hide (verified
with `--print-mounts`). PR #63 avoided that by never binding a link's target, but
silently dropped the requested bind (a `-r` protection under a rw mount vanished),
broke when `$HOME` is a symlink, and failed on stale copied links.

## Goals

- Root-owned links are trusted and followed; links owned by anyone else are
  reproduced in the sandbox as links, never followed by the launcher.
- Requested paths appear in the sandbox at the path as typed.
- Hides and blocks also protect the real location behind a symlink.
- The launcher never creates, deletes or chmods anything on the host outside
  Agent Box's own storage.
- Folders the launcher creates only to reach a mount are read-only (0500) where
  that's cheap, as a hint to the agent that it can't write there.

## Non-goals

- `$HOME` itself being a symlink (not used here; not specially handled).
- Mounting dotfile links in the home through the link (user-owned links are
  placed, not followed; mount the target directly).
- An agent that lies to get a real directory mounted rw (social engineering).
- Another host user planting links (the threat is the agent; other users' links
  are simply not followed).
- An agent copying a file it can read to somewhere it can write.
- Podman: placeholder mountpoints for system dirs that aren't in the image
  (future feature), and 0500 parents (container root ignores modes).
- Old bwrap versions (`--perms` needs bwrap 0.5+; we just use it).

## Anti-goals

- A request through a symlink that silently binds something other than what the
  user asked for, or silently binds nothing.
- Any launcher write outside Agent Box's own storage.

## Approaches considered

1. **`realpath()` everything (main today).** Simple, path parity at the real
   path, but follows agent-planted links: the `~/.ssh` hole above.
2. **Never follow; copy the first link (PR #63).** Safe against planted links,
   but drops the requested bind, so a `-r` protection disappears silently; also
   breaks a symlinked `$HOME` and stale copies.
3. **Trust by owner (chosen).** The agent always writes as the user (bwrap runs as
   the user; rootless podman maps container root to the user), so every link the
   agent could ever have made is owned by the user. Root-owned links can't be
   agent-made (nor made by another user's agent), so they are followed; any other
   link is placed as a link. Cost: the user's own links (dotfiles) aren't followed.
   An earlier variant ("refuse links inside a rw mount of this launch") was
   rejected: it misses a link planted in a previous launch whose rw mount isn't
   repeated now.

## Design

### Owned storage (the only host writes)

Agent Box may create/delete/chmod only in: the Agent Box home (`Home.root`, at
`$HOME` in the sandbox), `~/.agent-box/` (config, passwd/group overlays, hide
placeholders), its `/tmp/<user>/agent-box/<id>` dir, and the repo's
`container/certs/`. Everything else on the host is read only (lstat/readlink).

### 1. Resolve each request (new pass, before planning)

Input: a request path (made absolute and lexically normalized, as `abspath`
does), its mode (`rw`/`ro`), layer and origin. Walk it from `/`, one component at
a time, tracking two paths: `dst` (the path as typed: where it appears in the
sandbox) and `host` (where that component really is on the host).

- **Plain directory/file:** append to both.
- **Trusted link** — the link is root-owned (`lstat().st_uid == 0`) *and* every
  directory from `/` down to the link's own directory is root-owned and not
  group/world-writable (user: any level that isn't root-owned, or is writable by
  anyone but root, breaks the trust — otherwise the agent could move a
  root-owned link, or rename a root-owned folder holding one, e.g. a chroot
  built with `sudo` inside the project; sticky `/tmp`-style dirs count as
  writable). Every link in the chain, including links inside a trusted link's
  target, must pass this test. Plain directories *after* a trusted link (inside
  its target, e.g. a user-owned `/mnt/pe/<arch>`) needn't be root-owned: the
  agent can only change them through a rw mount it already has, and swapping one
  for a link is caught by this test. Append the component to `dst`;
  `host` becomes the link's target, resolved. If the target path itself contains
  an untrusted link, refuse the request (error).
  Loops / too many links (40) → error.
- **Any other (untrusted) link:** stop. The result is a **link entry** at `dst` with the
  link's literal target text. Nothing behind it is bound. If the target is
  relative and `dst`'s parent differs from the link's real host directory (a root
  link was crossed), rewrite it to the absolute host target so it still points to
  the same place — *my call*.
- **End of path without hitting a non-root link:** the result is a **bind entry**
  `dst <- host` with the requested mode. So a root link as the last component
  binds its target *at the link's path* (`-r /pe` binds `/mnt/pe/<arch>` at
  `/pe`, which is a folder in the sandbox); a root link mid-path becomes a folder
  in the sandbox (`-r /pe/proj6` binds `/mnt/pe/<arch>/proj6` at `/pe/proj6`).
  Example from the discussion: `/pe` root link + `/pe/proj5` user link → folder
  `/pe` in the sandbox, link `/pe/proj5` placed.
- **Missing component:** existing missing-source rules (`rw` error, `ro` warning,
  `optional` dropped).

**The project dir (`-a`, default the current dir)** does not use this walk: it
keeps following every link (`realpath`), so a user's own link such as
`~/scratch -> /lustre/...` keeps working. Instead its real path gets the same
checks as any request: **refused at or below a hide** (either form; landing
above a hide is fine, the hide then applies inside) and **refused at or above a
block** (landing inside a block is fine) — blocks already check the realpath;
the hide check is added. This closes `-a proj/sub` with `sub -> ~/.ssh`. The
project still opens at its real path, not the typed one (user: `-a` is rarely
used; landing somewhere surprising would be noticed).

`Mount` gains kind `"symlink"` (src = link text), as in PR #63. Resolution happens
for every request before any ordering, so planning sees the final binds and links.

### 2. Plan over binds and links together

The existing planner (same-layer dupes, hides, highest layer per path, nothing
inside a hide, missing sources, sort parent-first) runs over the combined list.

- **A link that a bind already shows** (the nearest entry above it shows the
  host's own path there, `_shows_host`) is dropped: the real link is visible.
  E.g. `-r /pe` plus `-r /pe/proj5`: `/pe` binds `/mnt/pe/<arch>`, whose real
  `proj5` link shows through, so the second request adds nothing.
- **A bind and a link at the same `dst`:** the bind wins.
- **Mode checks run for every link result**, placed or dropped (a dropped link
  is still the path the user asked for, so `-a proj -r proj/.git` with `.git ->
  ~/.ssh` errors "target not visible" instead of silently doing nothing) — *my
  call; follows from the anti-goal*. The checks (after planning, using the mount that covers
  the link target as seen in the sandbox):
  - target covered by nothing that shows the host's own path → **error**
    (the requested path wouldn't work);
  - requested `rw`, target covered read-only → **error**, telling the user which
    path to mount rw;
  - requested `ro`, target covered rw → **warning** (printed before launch; it
    stays in the terminal scrollback after the harness's TUI exits).

### 3. Hides and blocks

- **Hides** protect a host *object*: the hide path and its realpath. A hide is
  applied at every sandbox path where some bind shows that object, mapped through
  the bind's source (a bind `dst <- host` that contains the object shows it at
  `dst + (object - host)`), not only where src == dst. So with a root link
  `/users -> /nfs/home`, `-r /users/chris` still gets `~/.ssh` hidden at
  `/users/chris/.ssh` — *my call; follows from "protect the real location"*. A request whose typed path or resolved host path is at
  or below either form is refused, unless a higher-priority layer names that
  exact path (the existing "same dst, higher layer overrides" rule; overriding
  through a symlink doesn't count). `-x` on a path with a symlink component no
  longer errors; it hides both forms.
- **Blocks** keep today's rule: equal-or-above refused, inside allowed, `/*`
  refuses inside; compared raw and realpath'd on both sides (`_forms`), so a
  symlinked blocked path protects its real path and everything above it. For
  requests, check the typed path, `dst` and the resolved host path. Add tests;
  none cover symlinked blocks today.

### 4. Creating mountpoints and placing links

Where each bind mountpoint and link ends up:

- **Inside owned storage mounted in the sandbox** — the Agent Box home (dst under
  `$HOME`) and the per-home `/tmp` dir (dst under `/tmp`), handled the same way
  (*my call*): created host-side in that dir with the fd-based, no-follow walk (PR #63's `symlinks.place` style,
  extended). Missing folders on the way are created **0500**; a file mountpoint is
  an empty file **0400**; existing folders keep their mode (to create deeper under
  a 0500 folder, briefly add `u+w` and restore). **A symlink in the way is
  deleted** (any symlink, at the final name or a parent component); a non-link
  that's in the way of a link, or a non-dir parent, is an error. Links are placed
  host-side the same way and persist in the home. Built-in/skill mountpoints
  (`.ssh`, the skill dir) keep today's modes via `ensure_home_dir`.
- **Inside another host bind** (e.g. under a `/mnt` ro mount): nothing is created
  or deleted. Mounts use the same path as the host, so the mountpoint normally
  exists; if it doesn't → error. Links shown by the bind are dropped (above); a
  link that would have to be written into a host bind → error.
  - **The bundled skill** under a host bind (e.g. `-r ~/.claude`): previously its
    mountpoint was created in the real host dir; now the skill is **skipped with
    a warning**. This removes the last host-side `plan.create` use.
- **Anywhere else** (the sandbox's throwaway root):
  - bwrap: links via `--symlink TARGET DST`; every parent folder of a mount or
    link that isn't itself covered by a bind is emitted as
    `--perms 0500 --dir PATH` (parent first) before the binds. Computed from the
    planned paths; no filesystem walk. (Verified on bwrap 0.12: explicit
    `--perms 0500 --dir` parents are `500` and unwritable, the bind under them
    keeps its own mode; parents bwrap auto-creates are `700` and writable.)
  - podman: links via the in-container bootstrap from PR #63 (`python3 -I`,
    root-filesystem-only, no-follow placement) before exec'ing the command; no
    0500 work. If the image already has a real entry at a link's path (e.g.
    `/var` on macOS-style paths) → warning and skip that link — *my call*.

Hides and blocks protect opposite sides: nothing may land **on** either, but a
request may not land **below a hide** nor **above a block**.

Accepted residual (user): deleting a symlink in the way also removes a link the
user placed in the Agent Box home on purpose (e.g. its `~/.cache` redirected to
scratch for quota) when a mount lands inside it. Refusing instead would stop
Agent Box from cleaning up links it placed itself; handling redirected home
folders is out of scope.

### 4a. Toolchain dirs in a fresh home

No new blocks (user). Accepted residual: on a brand-new home, a request inside
`~/.local`, `~/.config` or `~/.cache` creates that folder 0500 before the first
install, so the install can fail; the fix is to delete the home (after
`chmod -R u+w`) and launch again.

### 5. Output

- `--print-mounts` shows binds and links (`symlink` kind, target `repr`'d) in one
  tree, plus the folders that will be created.
- Errors name the request (flag/config file), the link, its owner and what to do
  (e.g. "mount `<target>` directly").

### 6. Docs

CLAUDE.md (rationale, per repo convention), README (user-facing rules: root links
followed, other links placed, examples with `/pe`), bundled skill if the 0500
hint needs explaining to agents.

## Tests (beyond the existing suite)

Owner checks are stubbed (no real root-owned files in tests). Cover:
- the `proj/.git -> ~/.ssh` regression (link placed or dropped, `~/.ssh` never
  bound, hide intact);
- root link last → bind at the link path; root link mid-path → folder + bind;
- root link then user link (`/pe/proj5`) → folder + placed link; with `-r /pe`
  also requested → only the `/pe` bind;
- order independence (same plan whatever the request order);
- placed-link checks: target not visible → error; rw into ro → error; ro into rw
  → warning;
- root-owned link in a user-writable or group/world-writable dir → untrusted
  (placed, not followed);
- `-a` whose real path is at or below a hide, or at or above a block → refused;
  above a hide or inside a block → allowed; `-a` through a
  user's own link elsewhere → works at its real path;
- hide reached through a root-link bind (`/users/chris/.ssh`) → still hidden;
- root link whose target contains an untrusted link → error; link loop → error;
  relative target rewritten when a root link was crossed;
- hides through a symlink (at and below, both forms; exact-path override);
  `-x` on a symlinked path hides both forms;
- blocks on a symlinked path protect the real path and its parents;
- home: symlink in the way deleted (final and parent component); real file in
  the way of a link → error; created folders 0500, file mountpoint 0400, existing
  folder modes untouched; a symlinked parent can't redirect mkdir/chmod/unlink
  outside the home;
- host bind: missing mountpoint → error, nothing created on the host; skill
  under a host bind skipped with a warning;
- bwrap argv: `--symlink`, `--perms 0500 --dir` for uncovered parents only,
  parents before children;
- podman argv: bootstrap arguments, no `-v` for links; existing real entry in
  the image → warning, skipped.

## Left to the builder

Function/module boundaries (resolver in `mounts.py` or a new module), how much of
PR #63's code to keep, error wording, and the exact data passed to the sandbox
plugins — keeping the core harness-agnostic and the code easy to audit.
