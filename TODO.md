# TODO — roadmap

One piece of work left (the harnesses rename, the Agent Box home dir, and mount
ordering + hide + block + JSON config layers are done). It's its own
design → plan → PR. The section records what was already decided or found, so a
fresh session can start from here instead of re-deriving it. Anything marked
**open** still needs a decision with Chris before planning. Check the code
before trusting a file/line reference here — it may have moved.

Workflow: brainstorm the open questions → short design doc in
`docs/superpowers/specs/` → plan → branch → PR. Delete the section in the same
PR that lands it.

---

## 1. Network layer  *(largest; last; expect to iterate)*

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
- Telling the agent its rules saves it probing. Rules go in a `network` section of the JSON config files (`~/.agent-box/config.json`, `~/.agent-box/config/<dir>_<hash>.json`), beside `mounts`; the agent can't read those today (`~/.agent-box/` is never mounted), so exposing them read-only is part of this item.
- Must keep working behind corporate TLS-intercepting proxies and on HPC hosts
  (see the CA/proxy notes in `CLAUDE.md`), and on macOS podman.
- Stdlib-only Python constrains writing our own proxy; an external one is a new
  dependency. **Open.**
