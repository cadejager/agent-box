# Simplify the codebase (stacked on PR 59)

## Why

Agent Box's goals are security (no escape through the filesystem), ease of
auditing, and speed of setup. This pass makes the source shorter and plainer
without weakening any filesystem check. Network controls are out of scope.

## Rules

- Source comments say **what** the code does. Design reasoning lives in
  `CLAUDE.md`; stale comments are deleted.
- `CLAUDE.md` is revised **last**, so reasoning removed from the source is not
  also lost from it.
- Every filesystem safety check stays: symlink/ownership walks, `O_NOFOLLOW` /
  `O_EXCL` writes, blocks, hides, mount order.
- Backwards-compatibility code and docs can go (the owner is rebuilding config).
- Dated specs/plans in `docs/superpowers/` are historical and left alone.

## Changes (all approved)

**Behaviour unchanged**

1. Comments: move rationale to `CLAUDE.md`, fix or drop stale ones (pi's env
   note, the Containerfile's old toolchain path, `STAMP`'s "host-only" label,
   `mounts.plan`'s "Rules 1-6 of the design").
2. One safe-write helper: `replace_file` moves to `core` and also writes bwrap's
   passwd/group files.
3. `launch_lock` raises the contention `SystemExit` itself (same wording); the
   `LockHeld` class and `lock_held_exit` go. The lock's lifetime is unchanged.
4. Install script: one bash wrapper handles a tool's failure for both tree and
   bins installs; `install_env` folds into `ensure_tools`; the skip check reads
   straight.
5. Home: drop the test-only branch of `_tmp_split` (tests patch `tmp_base`);
   simplify base creation in `prepare`.
6. Small tidy-ups: inline `Sandbox.env_args` and `project_id`; merge
   `sort_mounts`/`_sort_key`; derive `TOP_KEYS`/`MOUNT_KEYS` from `SKELETON`;
   `skill_mount` beside `Mount` (no function-level import).

**Removed**

- B1: the harness `env` attribute (empty for every harness; OpenCode adds
  `OPENCODE_DB` in `run`, which is unaffected). `resolve_env` takes only the
  config files.
- B2: `obsolete_packages` / `AGT_NPM_REMOVE` (OpenCode v1 removal), and the
  README's migration / "moving from before" text.
- B4: discovery's empty-name and duplicate-name checks.
- B5: `AGENT_CERTS_DIR`; podman always reads `~/.local/share/certs`.

**Kept (decided)**

- `bubblewrap` in the podman image (Claude Code can use it; lets the project be
  tested inside podman).
- The `releases.py` table (easier to audit than hand-written bash).

## Approaches considered

- Comment-only pass: low risk, little shrinkage. Rejected as too small.
- Cleanups + owner-approved feature removals (chosen): the size savings come
  from removing what no one uses, each item approved one by one.
