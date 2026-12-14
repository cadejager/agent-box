# OpenCode database layout: explicit config, no credential sync — design

Scope: `agtbox/harnesses/opencode.py`, `agtbox/config.py`, `agtbox/locking.py`,
`agtbox/opencode_store.py` (removed), `agtbox/sandboxes/{base,podman}.py`,
`config.json`, tests, `README.md`, `CLAUDE.md`. Stacked on `per-arch-home` (PR #56).
Replaces the network-filesystem design in
`2026-11-24-opencode-per-project-db-design.md`.

## Revision (2026-12-13, after the first implementation)

The `opencode_db` config key was dropped. The layout is now picked by the same
detection the network check used: a network filesystem gives per-project
databases, anything else (including an unknown type) the shared database. There is
no override and no notice. The bundled skill explains per-project browser logins
and how to move API keys into `opencode.json`, so the agent can answer "why do I
keep logging in?". Accepted costs: no way to force a shared database on a network
filesystem; a failed detection falls back to shared (as before); a home used both
locally and over the network keeps two separate sets of history. The sections
below describe the original design; where they mention `opencode_db` or the
refusal message, this revision wins.

The starter `opencode.json` was dropped too: writing it could fail (quota, a
read-only dir) or leave a truncated file that was never repaired, and many users
bring their own `opencode.json` from a config repo. The bundled skill carries a
commented provider example instead.

## Why

The current OpenCode database handling works, but it is too complicated to audit.
Most of the code exists to copy logins between per-project databases: a host-only
master credential file, `auth import`/`auth export` round trips, a merge that tracks
active flags, `Sandbox.capture` with timeouts and podman container cleanup,
`SignalGuard` (written for Slurm, which Agent Box is never run under), and
symlink-hardened host-side writes into the agent-writable home. Since the shared
home (PR #54), every agent can already read every project database and Claude's
login, so keeping the master host-only no longer protects anything.

## Goals

- One small, auditable code path per database layout.
- Browser logins (e.g. Anthropic via `opencode auth login`) work across projects
  where the shared database is used (home machine, local disk).
- API keys for several LiteLLM servers at once work in every project, including on
  NFS machines, without logging in per project.
- Forgetting to configure an NFS machine is loud, not silently dangerous.

## Non-goals / anti-goals

- No credential copying between databases, in any form.
- No Slurm or signal-queueing handling. Agent Box is not run inside batch jobs.
- No macOS filesystem detection.
- No migration from the old per-project master credentials (this stack already
  breaks the home layout without migration).

## Verified facts (opencode 2.5.1, tested in a throwaway home)

- Custom providers in `~/.config/opencode/opencode.json`
  (`"npm": "@ai-sdk/openai-compatible"`, `options.baseURL`, `options.apiKey`) are
  listed by `opencode models` with no credential stored in the database
  (`auth list`: "No authenticated integrations").
- The key is sent as `Authorization: Bearer …`: a literal `apiKey`, and
  `{file:~/path}`, both worked; `{env:VAR}` substitution also exists.
- The config is read at every startup, not stored in the database: changing the
  file between two runs on the same database changed the key that was sent.
- Browser (OAuth) logins are stored only in the database; there is no config or
  env route for them.

## Approaches considered

- **A. Explicit layout in config, no sync (chosen).** Shared database by default
  (browser logins work everywhere, one copy of each refresh token); per-project
  databases when the config says so, with API keys from `opencode.json`. Cost: on a
  per-project machine a browser login is per project.
- **B. Always per-project, slimmed sync** (master in the home, `auth import <file>`
  on new projects, newest-wins merge on exit). About half today's size, but still
  copies OAuth credentials, whose refresh tokens may rotate and invalidate the
  other copies (today's design has the same weakness).
- **C. Always shared, global lock on NFS.** Simplest, but only one OpenCode at a
  time on HPC — the reason the per-project design was introduced.

## Design

### Config key

New top-level key `opencode_db` in the config layers (built-in, host
`~/.agent-box/config.json`, project): `""` (unset, default), `"shared"` or
`"per-project"`. Any other value, or a non-string → exit 1 naming the file, like
other bad values. The highest layer that sets it wins, like `home`. Skeletons gain
`"opencode_db": ""`.

### Behaviour

| `opencode_db` | Behaviour |
|---|---|
| unset | Shared database. If the OpenCode data dir is on a network filesystem, refuse to launch (below). Detection failure or a non-Linux host → launch shared, silently. |
| `"shared"` | Shared database, no check. Plain `exec` like every other harness. |
| `"per-project"` | Per-project database + lock, no check. |

**Network check (unset only).** Host side, Linux only: `stat -f -c %T` on the host
path of the home's data dir (`<home>/<arch>/.local/share/opencode`, created first
as today via `ensure_home_dir`). Network types: `nfs`, `nfs4`, `lustre`, `gpfs`,
`cifs`, `smb2`, `smb3`, `ceph`, `fhgfs` (BeeGFS), `panfs` (Panasas), `afs` (added after review). On a match, exit 1:

```
Agent Box: the OpenCode data directory <path> is on a network filesystem (<type>).
A shared OpenCode database there can be corrupted by launches on other nodes.
Set one of these in ~/.agent-box/config.json:
  "opencode_db": "per-project"   (one database per project; recommended)
  "opencode_db": "shared"        (one database; only if you never run two nodes at once)
```

The check runs on the host because under podman the sandbox sees the VM's
filesystem, not the NFS mount. `AGTBOX_OPENCODE_NETFS` is removed (the config
value replaces it).

### Per-project mode

- `project_id(app_dir)` unchanged (moves out of `opencode_store.py`, e.g. to
  `opencode.py`, still `core.path_id(app_dir, "-")`).
- In `<data>/projects/` (created via `ensure_home_dir`): `<id>.db` (+ `-wal`/`-shm`),
  `<id>.path` (realpath of the project), `<id>.lock`.
- The sandbox gets `OPENCODE_DB=projects/<id>.db`; the launcher prints the database
  and lock paths as today.
- `launch_lock` unchanged (O_EXCL, owner JSON, inode check, `LockHeld` → today's
  duplicate-launch message with the `rm --` line).
- Under the lock: `run_setup`, then run the harness and wait for it (no exec, so the
  lock can be released), then release the lock and exit with the harness's status.
  While waiting (`Sandbox.wait`, today's behaviour without `SignalGuard`), the
  launcher forwards SIGTERM/SIGHUP to the sandbox and gives SIGINT a Python no-op
  handler (the terminal's Ctrl-C reaches OpenCode directly; not `SIG_IGN`, which
  children would inherit); when OpenCode exits, the lock is released. A crash or SIGKILL may leave the lock, as today.

### Removed

- `agtbox/opencode_store.py` (master dir, read/write, `parse_credentials`,
  `merge_credentials`) and its tests.
- Seed (`auth import`) and push-back (`auth export`), `replace_file`'s use for
  anything but `<id>.path` (keep it, or write `.path` plainly — builder's call; the
  write is host-side into the agent-writable home, so keep `O_NOFOLLOW` semantics).
- `Sandbox.capture`, `capture_argv`, `cleanup_after_timeout`,
  `CAPTURE_TIMEOUT_CODE`, podman's `agtbox-capture-*` naming and `podman rm`,
  `test/manual/podman_capture_timeout.py`.
- `SignalGuard` and the guard parameter of `Sandbox.wait` (`wait` itself may stay
  in a simpler form if the per-project path uses it).
- macOS `/sbin/mount` parsing in `filesystem_type`.
- `~/.agent-box/opencode/*` from the built-in `block` list in `config.json`.

### Starter `opencode.json`

On every OpenCode launch (either layout), if `~/.config/opencode/opencode.json` is
missing in this arch's home, the launcher writes a starter (host side: the dir via
`ensure_home_dir`, the file with `O_CREAT|O_EXCL|O_NOFOLLOW`, mode 0600; an existing
file or name is never touched). Content: the `$schema` line and an empty
`"provider"` object holding a commented-out OpenAI-compatible (LiteLLM) example with
`baseURL` and `"apiKey": "{file:~/.config/opencode/litellm.key}"`. Verified on 2.5.1:
comments (and a trailing comma) are accepted and the commented example adds no
models; an *uncommented* placeholder would add a fake model that fails only when
picked, so the example stays commented out.

### Docs

- README: the `opencode_db` setting and the NFS refusal; an `opencode.json` example
  with two LiteLLM providers (literal key and `{file:…}`, key files `0600`); browser
  logins are per project in per-project mode; one `opencode.json` per arch home.
- CLAUDE.md: replace the "OpenCode storage and network-filesystem locking" section
  and the `SignalGuard`/`capture` text in the architecture overview.

## Calls made in this design (check these)

- The key is a top-level `opencode_db` in Agent Box's config, so the core config
  schema names one harness. Accepted for simplicity over a generic per-harness
  section.
- The per-project lock stays (cross-node safety for one project); the master
  credentials lock goes.
- The starter `opencode.json` is written only when missing, never updated; a later
  change to the starter's text doesn't reach existing homes.

## Left to the builder

- Exact placement of `project_id` and the reduced `filesystem_type`.
- Whether `Sandbox.wait` survives in simplified form or the per-project path uses
  `subprocess` directly.
- Test reshaping: keep stub-sandbox tests for shared exec, per-project env/lock/exit
  status, the NFS refusal, the `shared` override, and config validation.
