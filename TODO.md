## Implementation plan from the whole-project review

The main use case is running an agent in auto mode without giving it the
host's SSH keys, cloud credentials or unrelated files. Keep it easy to stop,
add a directory with `config -r` or `-w`, check the preview and restart.
Keep one private home per trust domain (typically two or three homes total).
Projects may be shared with other users. A project checkout should never
supply launcher code, configuration or secrets just because it is the cwd.
Treat explicit mappings as intentional. Keep the launcher stdlib-only.

Where a step below differs from its design doc, the design doc is current.
Work in this order. Numbers in parentheses refer to the review findings at
`b0583b1`. The numbered backlog below owns the longer-running items. In
particular, leave Podman proxy inheritance for the network work in item 2.

### Step A — Protect credentials and locate OpenCode storage

[Design for step A](docs/superpowers/specs/2026-12-22-credentials-and-storage-design.md)

- **Process arguments (#1)**. Start with backlog item 1 below. Keep it a
  separate PR if it needs changes across both backends.
- **Podman certificates (#3)**. In `Podman.refresh_certs` and
  `container/Containerfile`, stage only public CA certificates from
  `~/.local/share/certs`. Use a fresh temporary build context containing
  the Containerfile and a certs directory, even when empty. Avoid modifying
  the checkout or reusing stale files. Skip dotfiles, symlinks, directories,
  special files and unrelated extensions. Report unreadable or malformed
  candidates by name without printing contents. Check for a single PEM
  certificate with no extra material, including private keys, even in a
  file named `.crt`. Test a mixed directory, an empty one, a combined
  cert/key file and two builds after removing a cert.
- **Certificate formats**. The guest image determines the trust-store
  format. Today's image is Debian trixie on every Podman host. Use one PEM
  certificate per `.crt` in `/usr/local/share/ca-certificates`, then run
  [update-ca-certificates](https://manpages.debian.org/trixie/ca-certificates/update-ca-certificates.8.en.html).
  Ubuntu uses the [same convention](https://documentation.ubuntu.com/server/how-to/security/install-a-root-ca-certificate-in-the-trust-store/).
  If we add other base images, keep PEM as the portable input and change
  the destination and update command per image. [RHEL](https://docs.redhat.com/en/documentation/red_hat_enterprise_linux/7/html/security_guide/sec-shared-system-certificates)
  accepts PEM or DER in `/etc/pki/ca-trust/source/anchors` with
  `update-ca-trust`. [SUSE](https://documentation.suse.com/cloudnative/os-manager/1.8/en/installation/custom-certificate.html)
  documents PEM in `/etc/pki/trust/anchors` with `update-ca-certificates`.
  No need to copy arbitrary `.pem`, `.key`, bundles or DER files into the
  Debian image. bwrap already uses the host trust store.
- **OpenCode (#4)**. Allow sharing just `~/.config/opencode` with a host
  installation. This is independent of the SQLite data and requires no
  lock changes. A writable mapping also lets the agent change host settings,
  and the existing service-disable setup writes there. Test both.
- For shared **data**, prefer locating the lock beside the effective DB.
  Support directory mappings with the existing layout selection. Leave
  arbitrary XDG_DATA_HOME and OPENCODE_DB routing out of scope. Refuse
  ambiguous overrides for mapped storage and suggest a directory mapping.
  Resolve the sandbox path through the deepest matching destination in
  `ctx.mounts` (reuse the planner's component-aware lookup), then append
  the relative suffix to its source. Resolve the projects directory too,
  since it can be mounted separately. Detect the filesystem at the actual
  storage location. Keep the lock, path record and status message consistent
  with the selected database. Preserve no-symlink checks and avoid creating
  files in read-only mappings. Give a clear error if a requested shared DB
  cannot be safely coordinated, including a separately mounted DB file.
- **Cost estimate**. Mapping ordinary directory binds is a small change,
  roughly half a day including tests. Budget another day or two to verify
  redirected data, overrides and filesystem boundaries. A lookup scans the
  final mounts once per path, with no new daemon. Test local home/network
  data, the reverse, two homes sharing data, nested mappings, and an
  unchanged config-only bind. The lock is cooperative. An OpenCode process
  started outside Agent Box does not acquire it. Sharing settings alone is
  the simplest way to keep independent sessions safe.

### Step B — Make repeated launches work as the host layout changes

[Design for step B](docs/superpowers/specs/2026-12-22-mountpoint-reuse-design.md)

- **Directory modes (#5)**. Use `0700` for new directory placeholders in
  private Agent Box storage. The owner can already chmod a `0500` directory.
  The tradeoff is that writes after unmount can now silently land in the
  home. Keep the skill's guidance about leftover directories current. Leave
  bwrap's ephemeral parent dirs and file modes alone. Handle old
  `0500` placeholders when they become parents, without recursively changing
  permissions. Test `~/src` then `~/src/sub` in one home, including an old
  placeholder, and the reverse order.
- **Type changes (#7)**. Compare existing mountpoint type against the
  source in `_missing_mountpoints`. Automatically replace obsolete empty
  placeholders in managed storage in either direction. Use emptiness and type without a registry,
  including empty user-created regular files or directories. Recheck at creation time, never follow
  links, and preserve nonempty files, nonempty directories, special files and
  external project contents. Report conflicts with both paths. Test both
  conversions and data preservation. The config preview should show
  replacements and make no filesystem changes.
- **Missing sources (#8)**. If simpler, replace the broad exemption for
  everything below `own_roots` with an internal `Mount` flag indicating
  that preparation supplies this source (home, tmp, bwrap identity files).
  Keep source creation separate from destination creation. No new JSON
  option needed. Test missing user rw/ro entries under managed roots,
  including override ordering, and first launch with no home yet.
- **Accepted (#6)**. Leave creation of the bundled skill's empty mountpoint
  under a mapped parent alone. The skill itself is bind-mounted read-only.
  This exception does not authorize replacing existing user content.

### Step C — Simplify installation and recovery

[Design for step C](docs/superpowers/specs/2026-12-22-installation-recovery-design.md)

- **Recovery (#9)**. For now, only invalidate the core stamp before a
  required core update can modify the installation. Restore it on core
  success. Leave it alone for harness-only installs. Test a failed update
  with a pre-existing stamp followed by a launch that retries core setup.
  Preserve best-effort optional downloads. Defer serialization and atomic
  upgrades.
- Move the Bash body to `agtbox/install.sh`. Read it relative to the module,
  keep `releases.render` and its substitutions, and run the rendered script
  inside the sandbox as today. Test rendering for both architectures,
  `bash -n` on the rendered script, and a launch from outside the checkout.
- Extract only the repeated preparation steps from `_launch` and `_update`
  if that reduces code. Keep separate entry points. Launch requires project
  config, prepares run mountpoints and copies skel. Update uses host defaults
  or `-H`, reads no project config and gets only install mounts. Assert that
  neither install path gets the project, skill or extra user mounts.

### Step D — Validation, documentation and CI

[Design for step D](docs/superpowers/specs/2026-12-22-validation-and-ci-design.md)

- **Permissions (#10)**. Correct README and CLAUDE.md to distinguish modes
  on creation from checks on existing dirs. Existing base, arch and tmp
  levels must be real, owned by the user and not group/world-writable.
  Launch restores the arch root to `0700` after skel. Existing `.ssh` is
  checked for links and directory type without enforcing its mode.
- **JSON (#11)**. Use stdlib `json.loads(object_pairs_hook=...)` with a
  small duplicate-key check at every nesting level. Reuse that decoder
  when editing existing project files. Keep filename diagnostics, reject
  NUL in paths, and test repeated `block`, `mounts.rw` and entry keys.
- **Python (#12)**. Require Python 3.13 or newer and test only 3.13.
  Run pinned Ruff, unittest and a real bwrap smoke test in one standard
  ubuntu-24.04 job. Trial the namespace and proc probe on GitHub before
  requiring it. No paid runners or privileged tests. Keep real Podman
  opt-in locally and avoid live toolchain downloads in routine CI.
- **Diagnostics (#13)**. Only add a small handler for common operational
  failures if it saves repetition. Include the failing operation and exit
  status or OS error. Avoid dumping argv. Preserve Ctrl-C and harness exit
  codes. Leave unexpected programming errors visible.
- Add regression tests with each change. Keep CLAUDE.md accurate as the
  implementation changes. Leave broad pruning to a Claude Code session.
  **After stabilization**, add a short README introduction covering the
  trust model, shared homes, project writes, network access and the
  stop/configure/restart workflow.

---

## Existing backlog

Keep the design notes below with their respective items. Confirm open
design choices with Chris, then write a short design in
`docs/superpowers/specs/`, plan, branch and open a PR. Remove completed
work in the PR that lands it. Check references against the current code.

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
- Use one private temporary-file lifecycle across backends (step A).
  bwrap reads its file via --args FD and Podman via --env-file. Keep
  values away from host process settings. Test cleanup and interactive
  signal behavior when replacing the ordinary exec path with wait.
- A failed install's `CalledProcessError` traceback prints the argv, secrets
  included. Test dummy literal and inherited secrets against both argv and
  stderr on failures. Cover exec, locked wait, setup, capture and install.
- Preserve host executable lookup and Podman's own host environment. Avoid
  applying arbitrary guest settings to the launcher or sandbox binary
  itself (especially PATH, HOME and loader variables). Test empty values,
  spaces, newlines and unrelated host variables. Keep key files in private
  Agent Box homes supported. No requirement to migrate them into env.

## 2. Network layer  *(largest; last; expect to iterate)*

**Goal:** allow and/or block by port and by hostname, including wildcard
hostnames (`*.github.com`). **Optional**, at least at first: with no
`network` rules configured, the network stays shared as today.

**Podman proxy inheritance (review #2, part of this network work).**
[Podman defaults](https://docs.podman.io/en/latest/markdown/podman-run.1.html#http-proxy)
can inject proxy variables from the Podman process (server for a remote
client), including credentials. Pass `--http-proxy=false` consistently to
run, setup, capture, architecture probe and install. Forward only explicitly
configured proxies or the filtering proxy selected here. Check build-time
proxy needs separately. Test upper- and lower-case names, unset, explicit,
and empty values, including a real container with a dummy host proxy.
Update the environment documentation with this change.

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

## 3. GPU devices for in-sandbox inference (llama.cpp)

**Goal:** let an agent run its own llama.cpp (or similar) on the GPU, opt-in,
for faster model testing.

**Found / notes for the design:**
- `-w /dev/dri` does **not** work today (tested 2026-12-13, bwrap): the dir
  mounts, but bwrap's `--bind` is `nodev`, so opening `/dev/dri/renderD128`
  fails with EACCES. `--dev-bind /dev/dri /dev/dri` works (the user's real
  `render`/`video` groups still apply inside, though they show as `nogroup`).
- Likely shape: a new opt-in mount kind for device paths (config
  `mounts.dev` + a flag), refused outside `/dev`, rendered as bwrap
  `--dev-bind` and podman `--device`. Rootless podman may also need
  `--group-add keep-groups` for the render/video group.
- What each GPU needs:
  - Vulkan / Mesa (llama.cpp's Vulkan backend; Intel, AMD, the Pi's v3d):
    `/dev/dri/renderD*`. bwrap gets the ICDs from the host `/usr`; the podman
    image would need `mesa-vulkan-drivers`. Device enumeration may need
    `-r /sys`.
  - NVIDIA CUDA: `/dev/nvidia0…`, `/dev/nvidiactl`, `/dev/nvidia-uvm`
    (+ `-tools`); driver libs from the host `/usr` under bwrap; podman needs
    CDI (nvidia-container-toolkit, `--device nvidia.com/gpu=all`).
  - AMD ROCm: `/dev/kfd` + `/dev/dri`, and `/sys/class/kfd`.
- macOS: podman's VM can't use Metal (only a virtualized Vulkan path with
  libkrun/krunkit, unverified). Simpler there: run llama.cpp on the Mac and
  point the agent at it (already supported through config `env`).
- Security: not a filesystem escape, but GPU drivers are a large kernel attack
  surface, so keep it opt-in. Model files are big: give them a `-w`/`-r` dir.

## 4. Optional: block nested user namespaces (bwrap `--disable-userns`)

**Goal:** an opt-in setting (flag or config) that stops the agent creating
user namespaces inside the bwrap sandbox. Not on by default.

**Found / notes for the design:**
- Inside bwrap today `unshare -Ur` works, so an agent can get e.g.
  `CAP_NET_ADMIN` in a nested namespace: the usual route to kernel bugs
  (netfilter and similar). Podman allows it too (tested 2026-12-13).
- `--unshare-user --disable-userns` (bubblewrap >= 0.8.0; 0.12.0 here) blocks
  it; tested: the uid stays the user's, and a nested `bwrap` then fails with
  "Creating new namespace failed … ENOSPC". Check the cluster's bwrap version.
- Why not by default: it breaks everything that sandboxes itself with user
  namespaces: Claude Code's own sandbox mode (bwrap), rootless podman/buildah
  inside, headless Chrome/Chromium/Electron (Puppeteer, Playwright) unless
  `--no-sandbox`, Flatpak, Apptainer.
- Related gaps found in the same review (no work planned yet):
  - bwrap shares the host network namespace, so host abstract Unix sockets
    are reachable (12 seen on a desktop: systemd, D-Bus, the compositor's
    bus); there is no file to hide, only `--unshare-net` closes it (item 2).
    Path sockets are fine: `/run` isn't mounted, `/tmp` is private, and the
    real home's socket dirs are only there if the user mounts them (`~/.config`
    and `~/.local/share` are blocked as a whole).
  - TTY injection (`TIOCSTI`): bwrap runs on the user's real terminal
    (host fix: `dev.tty.legacy_tiocsti=0`); podman `-t` gives the container
    its own pty. A launcher-owned pty relay would close it for bwrap.
  - Both sandboxes: the rw project dir lets an agent plant code the user later
    runs on the host (`.git/hooks`, `core.hooksPath`/`core.fsmonitor` in
    `.git/config`, `.envrc`, Makefiles, editor tasks). Needs a design;
    `.git/config` must stay writable (`git push -u`).
  - podman runs with `--security-opt label=disable` (no SELinux confinement
    on SELinux hosts).

## 5. MicroVM sandboxes (one VM per launch)

**Goal:** an optional sandbox that gives the agent its own guest kernel, so
escaping needs a hypervisor bug rather than a host-kernel one (bwrap and
podman share the host kernel; unprivileged user namespaces are a common
local privilege escalation route). It does **not** close the bigger accepted
gaps (shared network, harnesses reading each other's logins, whatever is
mounted): items 1 and 2 matter more.

**Found / notes for the design (discussed 2026-12-17):**
- Two thin plugins, both close to `Podman` (image + `-v src:dst` + `-e`),
  likely subclasses of it:
  - **Linux: podman `--runtime krun`** (crun built with libkrun, a KVM
    microVM per container; Fedora packages it as `crun-krun`, Debian
    unknown). Available = podman + a krun-enabled crun + accessible
    `/dev/kvm`. Testable on the Pi 5 here if KVM and krun are present.
  - **macOS: Apple's `container`** (1.0, June 2026; one lightweight VM per
    container through the Virtualization framework, Apple silicon only;
    check networking limits before macOS 26). No long-running podman VM: each
    VM sees only its own mounts, where today a container that breaks out
    reaches the podman VM, which shares all of `$HOME`. It would also remove
    the README/CLAUDE.md caveat that the home and project must sit in the
    VM's shared dirs.
  - One libkrun-based plugin for both (krunvm: KVM on Linux,
    Hypervisor.framework on macOS) was considered and rejected: a third
    image toolchain (buildah), and Apple's tool is more active.
- Details to settle per plugin: image build, TTY flags, file ownership of
  what the agent writes (podman's rootless root mapping today), `/tmp`,
  `install_machine()`, cert bake-in (`refresh_certs`).
- Costs: a VM boot per launch (fast, not free); file I/O through virtiofs
  (slower for `npm install`-style work); network unchanged.
- HPC unaffected: users rarely get `/dev/kvm`, so bwrap stays there.
- **Open: default priority.** Proposed order microVM → bwrap → podman.
  On macOS (no bwrap) that just puts `container` ahead of podman. On Linux
  it auto-switches every machine with KVM to the slower virtiofs I/O. The
  alternative is microVM first on macOS only and opt-in (`-s`) on Linux.
  Priorities are class constants today (bwrap 20, podman 10), so a
  per-platform order needs a small change to `resolve_sandbox` or
  `priority`.
- Related: NVIDIA OpenShell (v0.1.13, Apache 2.0) has a libkrun microVM
  backend plus Landlock/seccomp and supervisor-mediated egress with
  credential placeholders. Worth evaluating on a workstation; it needs Linux
  6.2+ and Docker 28+ or Podman 5 with cgroups v2, so it can't replace bwrap
  on the HPC hosts.
