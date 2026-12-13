# One home per CPU arch — design

Stacked on `mount-ordering-hide` (PR #55).

## Intent

Replace the per-arch sibling dirs (`<path>_<arch>` mounted over `<path>`) with a
separate, complete Agent Box home per CPU arch. Simpler layout, no extra mounts,
no host-path translation, and no list of "which paths hold native code" to keep
current per harness.

## Decisions (user)

- The configured home is a **base**; the real home is its `<arch>` **subdirectory**:
  `~/.agent-box/home` → `~/.agent-box/home/aarch64` (or `x86_64`). Applies to the
  built-in default, the host/project config `home` and `-H` alike. `config.json`
  keeps `"~/.agent-box/home"`. A subdirectory (not a `_<arch>` suffix) so `-H` tab
  completes and the arch is always one more level — no special cases.
- **No migration, no notice.** Old-layout files in an existing `~/.agent-box/home`
  stay beside the new `<arch>/` dir, unused; the user deletes them by hand.
- **Accepted tradeoff:** on a filesystem shared by different-arch nodes, logins,
  config, sessions and OpenCode data are no longer shared across arches; you log
  in once per arch.

## Design

- `config.resolve_home` still returns the realpath'd **base**. `Home` gains the
  arch and computes `root = <base>/<arch>`; only `root` is mounted at `$HOME`, so a
  sandbox never sees another arch's home.
- `Home.prepare` creates base and `<arch>` 0700 and runs the private-dir check
  (ours, not group/world-writable) on **both**: whoever can write the base can
  swap the arch dir. The `<arch>` component must be a real dir, not a symlink.
- Arch = host `uname -m`, normalized (`arm64` → `aarch64`), as today.
- Block checks and the macOS "home under `$HOME`" check use the base.
- `Home.id` is derived from the **base** (`home_<hash>` for the default), not the
  arch dir: the `/tmp` dir is host-local, so it only ever sees one arch, and the
  arch adds nothing there (user). OpenCode master credentials share that id, so
  on a shared `~/.agent-box` they carry across arches — the simplest option; the
  OpenCode config is to be cleaned up in a later PR (user). The install stamp
  follows `root`.
- `--print-mounts` shows the full `<base>/<arch>` source.
- Removed: `core.PER_ARCH_PATHS`, `Harness.per_arch_paths` (claude, pi),
  `Home.host_path`'s translation and the arch binds in `mount_entries`/`prepare`,
  and every `paths` argument threaded for them.
- Kept: OpenCode's network-filesystem per-project DB/locking (same-arch nodes can
  still share a home over NFS).
- Docs: README (layout tree, per-arch and HPC notes), CLAUDE.md, bundled skill.

## Approaches

- **Arch joined in `Home` (chosen):** base stays visible for the privacy check and
  block/macOS checks; one place owns the layout.
- Arch joined in `resolve_home`: smaller diff, but the base escapes the privacy
  check. Rejected.
- `_<arch>` suffix on the path: no tab completion, double-suffix edge case. Rejected
  by the user in favour of the subdirectory.

## Left to the builder

`-H …/home/aarch64` yields `…/aarch64/aarch64`; no guard (builder's call).
Test updates follow the removed APIs.
