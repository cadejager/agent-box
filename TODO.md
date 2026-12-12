# TODO — roadmap

Five pieces of work, agreed 2026-12-12, to be done **in this order**, each as its
own design → plan → PR, likely by a different agent session on a different day.
Each section records what was already decided or found, so a fresh session can
start from here instead of re-deriving it. Anything marked **open** still needs a
decision with Chris before planning. Check the code before trusting a file/line
reference here — it may have moved.

Workflow per item: brainstorm the open questions → short design doc in
`docs/superpowers/specs/` → plan → branch → PR. Tick the item off (or delete
its section) in the same PR that lands it.

---

## 1. Rename "agents" → "harnesses"  *(smallest; do first)*

**Why:** the tools we launch (Claude Code, opencode, codex, pi, bash) are
*harnesses*; the "agent" is the model-driven thing running inside one. Naming
them "agents" in the code was a mistake. Doing this first means every later
item is written with the new names and nothing has to rebase across a
repo-wide rename.

**Scope (code refactor):** `agtbox/agents/` → `agtbox/harnesses/`, `Agent` base
class → `Harness`, `discover_agents()`, `RunContext.agent`, the argparse
positional, tests, `CLAUDE.md`/`README.md`/`agtbox/agents/README.md` wording.

**Open:**
- What stays "agent": the product name (Agent Box / `agtbox`), and the
  on-disk paths `~/.config/agent-box/<name>` etc. My recommendation: keep both
  — renaming the data dirs would break every existing install for no gain.
- Env vars / identifiers with `AGENT_` in them (`AGENT_TOOLS`, `AGENT_CONFIG`,
  …) name the *Agent Box* dirs, not the harness — probably leave them.
- `skills/agent-box/SKILL.md` talks to the in-sandbox agent — "agent" is
  correct there.

---

## 2. Mount ordering + a "hide" mount

**Why:** let a nested mount reliably override its parent (rw inside ro, ro
inside rw), and add a mount kind that hides a path's contents entirely
(e.g. mount `~` but hide `~/.ssh`). Item 4 depends on this.

**Found:**
- **Today's bug:** `Sandbox.bind_args` (`agtbox/sandboxes/base.py`) emits the
  harness binds, then all `-w`, then all `-r`. So `-w ~/proj -r ~` works but
  `-r ~ -w ~/proj` does not — the ro `~` is mounted last and covers `~/proj`,
  making it read-only. bwrap applies mounts in argv order.
- **podman** already sorts mounts parent-before-child regardless of flag order
  (verified, podman 5.4.2).
- Existing nested binds rely on order too: `core.skill_bind()` mounts one skill
  dir ro *inside* the harness's rw skills dir.

**Decided direction:** sort all mounts by destination path so a parent is
always mounted before its children ("the inner path wins"), independent of
the order flags are typed. Matches podman's behaviour and the mental model.

**Hide mechanics (tested on this box, bwrap + rootless podman 5.4.2):**
- file: bind `/dev/null` read-only over it (`--ro-bind /dev/null P` /
  `-v /dev/null:P:ro`). Reads empty; shows as a char device.
- dir: bwrap `--tmpfs P` works (empty, writable, ephemeral) or bind an empty
  dir ro. **podman: `--tmpfs` / `--mount type=tmpfs` did NOT cover a dir inside
  a bound dir** (the real contents stayed visible, either flag order) — use a
  read-only bind of an empty directory instead. Use the empty-dir bind on both
  for consistency.
- The covered path can't be renamed/removed (`EBUSY`) and can't be unmounted
  (no caps in either sandbox). Sibling files can still be created normally.
- **Limits to document:** the *name* stays visible (only contents are hidden);
  a hardlink elsewhere, or another bind reaching the same file by a different
  path, bypasses it; if the hidden path doesn't exist, the sandbox creates an
  empty mountpoint *on the host* — so only hide paths that exist (or decide
  what a hide of a missing path means).

**Open:** CLI spelling for hide (e.g. `-x PATH`); whether a hide outside every
mounted tree is an error or a no-op; behaviour for a missing path.

**Suggested addition:** a `--print-mounts` / dry-run flag that prints the
final, sorted mount table and exits. Cheap, and it makes items 2–4 debuggable
and testable.

---

## 3. Host config: minimal bwrap mounts + machine-specific extras outside the repo

**Why:** `Bwrap.base_args` (`agtbox/sandboxes/bwrap.py`) hard-codes mounts that
only matter on particular machines. Reduce it to what any Linux needs and move
the rest to a per-host config file that is not in the repo.

**Found — candidates to move out:** `/cpe`, `/uenv` (HPC), `/udsl`, `/opt`.
Keep: `/usr`, `/etc`, resolv.conf realpath fix, CA-store fix
(`/var/lib/ca-certificates`), `/bin`, `/sbin`, `/lib`, `/lib64` (`-try`),
passwd/group. (Re-check each; the DNS and CA fixes are documented in
`CLAUDE.md` and must stay.)

**Constraints:**
- Python floor is 3.9, stdlib only. `tomllib` is 3.11+. Format options:
  JSON (stdlib, no comments), INI via `configparser` (stdlib, comments, flat),
  TOML only if we accept 3.11+ or a fallback. **Open — decide here; item 4
  reuses the same format.**
- Location: `~/.config/agent-box/<file>` at the top level. Verified that only
  per-harness *subdirs* of `~/.config/agent-box` are mounted into the sandbox,
  so a top-level file there is invisible to it — keep it that way (a config
  the sandbox can write could widen its own sandbox).
- The same config should probably also hold extra `-w`/`-r`/hide entries and
  default flags, not only system mounts. **Open.**
- Layering to decide (proposal): built-in defaults < host config < project
  config (item 4) < CLI flags.

---

## 4. Per-project config in `<project>/.agentbox/`

**Why:** project-specific settings (extra mounts, hides, later network rules)
next to the code, so they're easy to find and edit. Depends on 2 (hide) and 3
(format, layering).

**Decided so far:**
- The sandbox **may read** non-secret config (mounts, network rules) — it's
  useful for the agent to know its own limits instead of probing.
- The sandbox **must not write** it: a writable config lets the agent widen its
  own sandbox on the next launch (prompt injection, or "helpfully" fixing a
  permission error). Bind the config read-only over itself. Cover it even when
  absent, or otherwise stop the agent from creating one.
- **Secrets** (if any ever live here) go in a separate file that is always
  hidden (item 2) and always gitignored; the readable config never holds
  secrets. Keys only the launcher needs never enter the sandbox at all.
- **Git leaks:** a committed file is readable via `git show HEAD:…` from `.git`
  even when covered. Hidden files must be untracked + gitignored.

**Must-have — trust step:** a config that arrives with a cloned repo decides
what gets mounted. A hostile repo could ask for `-w ~`. Proposal (like
`direnv allow`): on first use or whenever the file's hash changes, show what it
requests and require approval; store approved hashes in host-only
`~/.config/agent-box/`. Without this, in-repo config is a sandbox escape.

**Open:** directory name (`.agentbox/` vs `.agtbox/`); file layout inside it;
whether project config may only *narrow* the sandbox without the trust step.

**Exclusion when mounting `~`:** hiding is a deny-list — anything forgotten
(`.gnupg`, `.netrc`, `.aws`, `.config/gh`, `.docker/config.json`, browser
profiles, shell history) stays visible. Default stays "mount only what's
needed". If home-mounting becomes a supported pattern, ship a default hide list
of well-known credential paths that users can extend.

---

## 5. Network layer  *(largest; last; expect to iterate)*

**Goal:** allow and/or block by port and by hostname, including wildcard
hostnames (`*.github.com`).

**Found / notes for the design:**
- Today network is fully shared in both sandboxes (no `--unshare-net`, no
  `--network`), so host `127.0.0.1` services are reachable too.
- Wildcard hostname rules are only practical at a **proxy** (filter on the
  HTTP `Host` / TLS SNI / `CONNECT` target). IP-level rules from DNS lookups
  break on CDNs and shared IPs.
- Likely shape: unshare the network (bwrap `--unshare-net`, podman
  `--network none` or a private network), run a filtering proxy on the host,
  expose it inside via a bound Unix socket or a single allowed port, and set
  `HTTP(S)_PROXY`. Needs real investigation: pasta / slirp4netns, and how each
  harness honours proxy env vars.
- Non-HTTP traffic: `git` over SSH (we bind `~/.ssh` so agents can push) needs
  its own path, e.g. an ssh `ProxyCommand` through the proxy, or port rules.
- Telling the agent its rules (readable config, item 4) saves it probing.
- Must keep working behind corporate TLS-intercepting proxies and on HPC hosts
  (see the CA/proxy notes in `CLAUDE.md`), and on macOS podman.
- Stdlib-only Python constrains writing our own proxy; an external one is a new
  dependency. **Open.**
