# TODO — roadmap

Two pieces of work left (the harnesses rename, the Agent Box home dir, mount
ordering + hide + block + JSON config layers, and env in the config layers are
done). Each is its own design → plan → PR. Each section records what was already decided or found, so a
fresh session can start from here instead of re-deriving it. Anything marked
**open** still needs a decision with Chris before planning. Check the code
before trusting a file/line reference here — it may have moved.

Workflow: brainstorm the open questions → short design doc in
`docs/superpowers/specs/` → plan → branch → PR. Delete the section in the same
PR that lands it.

---

## 1. Keep env values out of process argv

**Goal:** no env value (API keys, tokens) appears on a command line, where any
user on a shared host (HPC login nodes) can read it with `ps` or
`/proc/<pid>/cmdline` while the sandbox runs.

**Found / notes for the design:**
- Today both sandboxes get every env pair as argv: bwrap `--setenv NAME VALUE`
  (`Bwrap.fmt_env`), podman `-e NAME=VALUE` (`Podman.fmt_env`). This covers the
  harness run, the setup step, the skeleton copy and the toolchain install
  (`ensure_tools` passes the whole run env, config `env` included).
- Config `env` invites literal secrets (`"ANTHROPIC_AUTH_TOKEN=sk-…"`), and
  bare names pass exported keys the same way, so both forms are exposed.
- Likely shape: podman takes a bare `-e NAME` and reads the value from the
  podman process's own env; bwrap inherits its process env unless
  `--clearenv`, so exec it with a clean, built env instead of `--clearenv` +
  `--setenv`. Check that `/proc/<pid>/environ` is owner-only on the target
  hosts (it is on Linux), and that `os.execvpe` / `subprocess(env=…)` reach
  every launch path.
- A failed install's `CalledProcessError` traceback prints the argv, secrets
  included; deliberately left as is (the full command helps debugging). Moving
  values out of argv fixes that too.

## 2. Network layer  *(largest; last; expect to iterate)*

**Goal:** allow and/or block by port and by hostname, including wildcard
hostnames (`*.github.com`). **Optional**, at least at first: with no
`network` rules configured, the network stays shared as today.

**What each sandbox offers (brainstormed 2026-12-13):**
- **bwrap:** only `--unshare-net` (its own network namespace, loopback only).
  No NAT, port forwarding or rules. Anything more comes from outside: a bound
  Unix socket, or user-mode networking (`pasta`/`slirp4netns`, probably not
  installed on clusters). `--seccomp` can also block internet sockets as a
  second layer (optional).
- **Rootless podman:** `--network none` (= `--unshare-net`); default `pasta`
  networking (full outbound NAT, port forwards, no outbound filtering);
  `podman network create --internal` (no route out) + a proxy container on
  both networks as the only exit (works rootless, but two containers and
  netavark to audit); firewall rules inside the rootless netns (messy, still no
  hostnames). Podman has more mechanisms, but not hostname rules, so it isn't
  the network layer by itself.
- **Neither filters by hostname:** that needs a proxy, whichever sandbox.

**Cluster findings:**
- Container options there: bwrap (what we use), Apptainer, podman only through
  [pseudopod](https://github.com/LLNL/pseudopod), and Charliecloud (ruled
  out: no read-only mounts).
- `bwrap --unshare-net` works unprivileged on the cluster (2026-12-13:
  `bwrap --unshare-net --dev-bind / / true` → ok; `ip -br link` inside shows
  only `lo`, UP). So the bwrap design below covers the clusters; podman via
  pseudopod or Apptainer isn't needed for networking.
- Apptainer (not verified): supports `--bind src:dst:ro`; unprivileged users
  can probably use `--net --network none`, while real networks need admin
  settings in `apptainer.conf` (`allow net users/networks`). Only worth a look
  if bwrap stops being available somewhere.

**Likely shape:**
- One filtering proxy on the host, the same for both sandboxes, and per
  sandbox "no network + one path to the proxy": bwrap `--unshare-net` /
  podman `--network none`, the proxy's Unix socket bound in, and a small
  forwarder inside listening on `127.0.0.1:<port>` and relaying to the socket;
  `HTTP(S)_PROXY` points at that port. Prior art: Anthropic's open-source
  sandbox-runtime does this with bwrap on Linux (check its design before
  starting).
- A CONNECT proxy filters HTTPS on the CONNECT host (or TLS SNI): no TLS
  interception, no extra CA. Plain HTTP filters on `Host`. IP-level rules from
  DNS lookups break on CDNs and shared IPs.
- It fails closed: a tool that ignores the proxy env, or an agent that kills
  the forwarder (same uid inside), gets no network rather than a leak.
- No DNS inside the sandbox: the proxy resolves names, which also closes DNS
  exfiltration.
- Stdlib Python looks feasible for both pieces (a CONNECT-only proxy with an
  allowlist plus the forwarder, a few hundred lines); `python3` is on the hosts
  and in the image. Avoids a new dependency. **Open:** confirm when designing.
- Behind a corporate proxy, ours must chain to it (forward CONNECT to the
  host's `HTTPS_PROXY`). The host trust store and the podman cert bake-in
  don't change: we don't intercept TLS.

**Known gaps / to check:**
- `git` over SSH (keys in the home's `~/.ssh`) needs its own path: an ssh
  `ProxyCommand` through the proxy, or a port rule.
- Domain fronting can get around hostname rules.
- Proxy env support per harness: Claude Code and most CLIs honour
  `HTTPS_PROXY`; Node's built-in `fetch` only with `NODE_USE_ENV_PROXY=1`.
  Failing closed makes this breakage, not a leak, but test each harness.
- Today host `127.0.0.1` services are reachable; a cut-off sandbox fixes that.
- **macOS podman (open, to test on a Mac):** podman runs in a VM, so a host
  Unix socket bound through the VM's shared dirs may not work. Options: run
  the proxy inside the VM, or the `--internal` network + proxy container
  pattern on macOS only.
- Telling the agent its rules saves it probing. Rules go in a `network`
  section of the JSON config files (`~/.agent-box/config.json`,
  `~/.agent-box/config/<dir>_<hash>.json`), beside `mounts`; the agent can't
  read those today (`~/.agent-box/` is never mounted), so exposing them
  read-only is part of this item.
