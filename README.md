# Agent Box

Run terminal AI coding agents in their harnesses — **Claude Code**, **opencode**, **OpenAI Codex**, and **pi** — inside an unprivileged sandbox, behind one small launcher. On Linux it uses **[bubblewrap](https://github.com/containers/bubblewrap)** over your host's own tools; on macOS (or any host without bwrap) it uses **podman** over a slim Linux image. Either way the agents are walled off from the rest of your machine, and the same per-user toolchain is shared between both.

The implementation is the `agtbox/` Python package; `bin/agtbox.py` is a thin shim over it.

## Why

- **Isolation.** Each agent runs in a fresh sandbox: under bwrap your real `$HOME` is replaced by an empty tmpfs and the whole filesystem is read-only except a handful of dirs; under podman the rootfs is a throwaway image and the host filesystem isn't visible at all except the same handful of dirs. Either way the agent can only persist to the project and to `~/.{config,cache,local/share,local/state}/agent-box`. A prompt-injected agent can't read your dotfiles/keys or scribble on your system.
- **Uses what you already have.** System packages (python, git, ripgrep, gcc, …) come straight from your host. Only the bits that aren't system-wide — node, `uv`, the harness CLIs, and the GitHub/GitLab CLIs (`gh`/`glab`) — are installed into a per-user toolchain on first run.
- **One launcher, no obfuscation.** `agtbox.py` runs any of the harnesses and passes each harness's *own* flags straight through — put them after a `--` separator (`agtbox.py claude -- --resume`) and there's nothing else to learn.
- **Config and tools persist; the sandbox doesn't.** Your harness config lives in `~/.config/agent-box`, the toolchain + anything an agent installs globally lives in `~/.local/share/agent-box/<arch>`, and download caches in `~/.cache/agent-box` — all bound in, so logins, history, and installed tools survive while each run starts from a clean sandbox.

## Requirements

- **A sandbox:** either **bubblewrap** (`bwrap`) + **unprivileged user namespaces** — the default on most modern Linux, no root/setuid (Debian/Ubuntu: `apt install bubblewrap`) — **or podman** (used automatically when bwrap is absent, e.g. on **macOS**: `brew install podman && podman machine init && podman machine start`). The launcher prefers bwrap when present; force one with `-s bwrap|podman`.
- **python3** — the launcher itself is a Python 3 script (stdlib only, no third-party packages). Under bwrap, the host also supplies the tools the agents lean on (`git`, `curl`, `tar` during setup; `ripgrep`/`jq`/compilers as projects need them); under podman those come from the image, so the host needs only podman + python3.
- Everything else — node, `uv`, and the harness CLIs — is **installed automatically on first run** into `~/.local/share/agent-box` (the same toolchain for both sandboxes), with `uv`, `gh`, and `glab` fetched from their GitHub/GitLab release tarballs. Local-model *serving* is out of scope (run e.g. [LM Studio](https://lmstudio.ai) separately and point an agent at it; see below).

## Quick start

```bash
git clone https://github.com/cadejager/agent-box
cd agent-box

./bin/agtbox.py claude        # Claude Code in the current directory
./bin/agtbox.py opencode      # opencode
./bin/agtbox.py codex         # OpenAI Codex
./bin/agtbox.py pi            # pi
```

The **first** launch installs the toolchain (node + `uv` + the requested harness's CLI + `gh`/`glab`) into `~/.local/share/agent-box` — a one-time download, done inside the sandbox so the installers can't touch your host (under podman it also builds the image first). `uv` is installed from its GitHub release tarball; later launches start instantly. Your current directory is bound into the sandbox **at the same absolute path**, so any path the agent prints is valid on your host. `bin/agtbox.py` can be run from anywhere.

## Usage

```
agtbox.py [flags] <claude|opencode|codex|pi|bash> [-- harness args…]
```

Flags come **before** the harness name. To pass arguments to the harness, put them **after a `--` separator** — everything after `--` is forwarded verbatim (the same convention as `cargo run --`, `kubectl exec --`, `env`). A bare `agtbox.py <harness>` needs no `--`. Run `agtbox.py <harness> -- --help` for a harness's own help. `-h` shows the launcher's help.

`bash` is also a harness choice: it drops you into an interactive shell **inside the sandbox** with the same binds and env, so you can audit/verify the sandbox setup directly (`agtbox.py bash`, or `agtbox.py bash -- -c '…'`) instead of finding the container/namespace and attaching. It runs the system `/usr/bin/bash`.

| Flag | Meaning |
|------|---------|
| `-a DIR` | Project directory, bound at the same path inside (default: current dir) |
| `-w VOL` | Extra dir, bound **read-write** at the same path (repeatable) |
| `-r VOL` | Extra dir, bound **read-only** at the same path (repeatable) |
| `-s SANDBOX` | Sandbox: `bwrap` or `podman` (default: auto — highest priority available) |
| `-b` | Rebuild the sandbox image (no-op for sandboxes without one) |
| `-u` | Refresh the toolchain + the harness's packages, then run |
| `-h` | Show help |

```bash
./bin/agtbox.py -a ~/src/myproject claude              # run against a specific directory
./bin/agtbox.py claude -- --resume                     # resume — pick a claude session interactively
./bin/agtbox.py codex -- resume 0f3c1a…                # resume a specific codex session
./bin/agtbox.py claude -- --model opus --effort high   # the harness's own flags, after --
./bin/agtbox.py -w ~/datasets opencode                 # bind an extra directory (read-write)
./bin/agtbox.py -r ~/reference-data opencode           # bind an extra directory read-only
./bin/agtbox.py -u claude                              # update toolchain + claude, then run
```

Session handling is just each harness's native syntax, after `--`: claude `--continue` / `--resume [ID]` / `--fork-session`; opencode `--continue` / `--session ID` / `--fork`; codex `resume [ID]` / `fork [ID]`; pi `--continue` / `--resume` / `--session ID` / `--fork ID`.

pi signs in with its own `/login` (subscription OAuth or a pasted API key), saved in `~/.config/agent-box/pi/agent/auth.json`, so it persists across runs and projects. Agent Box doesn't forward provider API-key env vars into pi, so an exported `ANTHROPIC_API_KEY` etc. won't reach it.

opencode is **v2**, launched `--standalone` (a private server per run) with its shared background service disabled. Upgrading from v1: `./bin/agtbox.py -u opencode`. V1 plugins don't run under v2 — port them in your opencode config (`~/.config/agent-box/opencode`), which also gains a `service.json` to commit or gitignore.

OpenCode shares its **config, state, cache, and software environment** across
projects. Its data lives under `~/.local/share/agent-box/<arch>/opencode/`,
mounted as `~/.local/share/opencode` inside each sandbox. The host's
`OPENCODE_DB` is not forwarded. `-a` still sets the sandbox's working directory
and primary writable project mount, even when launched from a subdirectory.

**On local disks** nothing changes: every project uses the one shared
`opencode.db` and launches run concurrently.

**When the data directory is on a network filesystem** (NFS, Lustre, GPFS,
CIFS/SMB, Ceph), or when detection fails (with a warning), each project gets its
own database and lock, so different projects run at the same time from any host:

```
~/.local/share/agent-box/<arch>/opencode/projects/<name>-<hash>.db    # the project's database
~/.local/share/agent-box/<arch>/opencode/projects/<name>-<hash>.path  # which project it belongs to
~/.local/share/agent-box/<arch>/opencode/projects/<name>-<hash>.lock  # held while it runs
```

`<name>` is the project directory's name and `<hash>` comes from its real path on
the launching node. Moving or renaming a project starts a fresh database (the old
one stays); a project reached through different mount paths on different nodes
gets different databases. The old shared `opencode.db` is left untouched; its
history is still readable on a local-disk host or with `AGTBOX_OPENCODE_NETFS=0`.

A second launch of the **same project** is refused with the owner's host,
launcher PID, start time, project, and an exact `rm -- …/<name>-<hash>.lock`
recovery command. A killed launcher or crashed host can leave the lock behind:
remove it only after confirming the original run has stopped or its node is down.
Locks are never broken automatically. The lock is cooperative (OpenCode run
outside Agent Box ignores it) and it doesn't make SQLite's
[WAL mode network-safe](https://sqlite.org/wal.html); it only keeps two Agent Box
launches off one database.

**Logins carry over to new projects.** When a session ends, Agent Box copies its
stored credentials into `~/.local/share/agent-box/opencode/credentials.json`
(private to you, shared by every CPU architecture, invisible to agents). A
project's *first* launch starts with those credentials. Log in once in any
project and every new project after it is authenticated. Limits:

- Projects that already have a database don't pick up later logins; log in there
  too if a key changes.
- If copying the credentials into a new project fails, Agent Box warns and that
  project starts without them (it isn't retried); log in there once.
- Logging out in one project doesn't remove the credential from the master.
- An old project with an outdated key can overwrite a newer one in the master
  when it exits; log in again to fix it.
- If two projects finish at the same moment, one of them warns that its changes
  weren't saved to the master (its own database still has them).
- Sign-in (OAuth) logins are copied too, but their refresh tokens rotate, so
  copies in other projects can go stale.

Set `AGTBOX_OPENCODE_NETFS=1` to use per-project databases on a local disk (for
testing), or `0` to force the shared database.

`./bin/agtbox.py -u claude` updates the toolchain and claude's npm package in place, then runs. Run with `-u` any time you want to pull the latest agent CLIs.

## How it works

- **Package + shim.** The implementation lives in the `agtbox/` Python package (stdlib only). `bin/agtbox.py` is a thin shim — it adds the repo root to `sys.path` and calls `agtbox.cli.main()`. You can also run it as `python3 -m agtbox`.
- **Harnesses and sandboxes are discovered at runtime.** `cli.main()` scans `agtbox/harnesses/` and `agtbox/sandboxes/` for subclasses of `Harness` and `Sandbox` — no hardcoded lists. The argparse `harness` choices and the `-s` sandbox choices are built from whatever is found. Fork the repo and drop a new file in either directory to add a plugin without touching any other code.
- **One launcher, two sandboxes.** `cli.main()` builds a `bwrap …` (or `podman run …`) command as an argv array — no `eval`. Most launches exec it; on a network filesystem OpenCode's launcher stays alive instead: it takes the per-project lock, seeds a new project's database with the master credentials, forwards signals and waits for the sandbox to exit, then saves the session's credentials back to the master before releasing the lock. Harness plugins supply their binds and environment, using the same tables for both sandboxes.
- **Locked-down sandbox (bwrap).** `/usr`, `/bin`, `/lib`, `/etc`, … are bound **read-only**; `$HOME` and `/tmp` are fresh tmpfs; networking is shared (the agents reach their APIs); and only these are writable, each bound at its real path: your **project**, `~/.config/agent-box`, `~/.local/share/agent-box/<arch>` (only the per-arch toolchain dir — OpenCode's master credentials in `~/.local/share/agent-box/opencode/` stay outside the sandbox), `~/.local/state/agent-box`, `~/.cache/agent-box`. Nothing else on the host is even visible.
- **Container sandbox (podman).** When bwrap isn't available, the same dirs are bind-mounted (`-v`, with `:ro` for `-r`) at the same paths into a throwaway container built from `container/Containerfile` (`debian:trixie` + git/ripgrep/openssh-client/build-essential/… — node/uv/the CLIs stay in the bind-mounted toolchain, so an image rebuild never touches them). It runs as the container's root, which rootless podman maps to your host user, so the files the agent writes stay owned by you; networking is shared. The image auto-builds on first use; `-b` rebuilds it.
- **Persistent toolchain + global installs.** `~/.local/share/agent-box/<arch>` holds node, `uv`, the harness CLIs, the `gh`/`glab` git-hosting CLIs, and anything an agent installs globally (`npm -g`, `uv tool`, `uv python install 3.12` — which also puts `python3.12` on the PATH — and `pip install --user`). It persists across runs and is shared between harnesses, so installs stick around and the CLIs can auto-update. It's **namespaced by CPU architecture** (`x86_64`, `aarch64`, …) so a single shared home can serve machines of different arches (see the shared-filesystem caveat below); your config and state stay un-namespaced and shared. Plain `pip install` targets the system Python, which is read-only in bwrap, so use `uv`, a venv, or `pip install --user`. Project dependencies still belong in the project (a `.venv`, `node_modules`, …).
- **Config, wired straight in.** Each harness's config is bound from `~/.config/agent-box/<harness>` onto the path the harness expects (`~/.claude`, `~/.codex`, `~/.pi`, opencode's XDG dirs, `~/.claude.json`, `gh`/`glab`/`git` config so logins and git identity persist, and `~/.ssh` so SSH keys/`known_hosts` are available for git push). Drop your SSH key into `~/.config/agent-box/ssh/`. opencode and omos also get Claude's `~/.claude` and `~/.claude.json`, so a Claude login made by a claude-agent tool persists and is shared with `agtbox.py claude`. That means opencode and omos can read your Claude token and transcripts and change Claude's settings, including hooks that later `claude` runs execute; opencode may also load your Claude `CLAUDE.md` and skills. Avoid running them at the same time as `claude`, since concurrent writes to `~/.claude.json` may lose changes or corrupt it. One dir to back up or wipe.
- **Download caches** (npm/pip/uv) live in `~/.cache/agent-box` and persist, so re-installs are fast. The OpenCode and omos caches hold downloaded native binaries (e.g. `rg`), so they're per CPU arch: `~/.cache/agent-box/<arch>/opencode` and `…/omos`. So are pi's `fd`/`rg` downloads and `pi -e` package cache (`…/pi/bin`, `…/pi/tmp`); the packages pi installs (`pi install`) go to the per-arch toolchain dir (`~/.local/share/agent-box/<arch>/pi/{npm,git}`), since they can carry native addons.
- **A bundled skill.** `skills/agent-box/SKILL.md` tells the agent what its sandbox provides (`uv`/`uvx`/`npm`/`npx`/`gh`/`glab`, how to get more software without asking, what persists). It's mounted read-only as a single `agent-box` directory inside the harness's own skills dir (`~/.claude/skills` for Claude, `~/.agents/skills` for Codex, opencode, omos, and pi), so your own skills are untouched. Put your own skills in `~/.config/agent-box/claude/skills/` (Claude), `~/.config/agent-box/opencode/skills/` (opencode), or `~/.config/agent-box/pi/agent/skills/` (pi) — not in `~/.agents/skills`, which is wiped every run. Don't name your own skill `agent-box`: that name is the bundled mount point, which also leaves an empty `agent-box` directory in your Claude skills folder.

## Pointing an agent at a local model

Serve the model yourself (e.g. LM Studio), then (these env vars are forwarded into the sandbox when set):

- **Claude Code** — export `ANTHROPIC_BASE_URL` (and optionally `ANTHROPIC_AUTH_TOKEN` / `ANTHROPIC_DEFAULT_SONNET_MODEL`).
- **Codex** — set the endpoint in `~/.config/agent-box/codex/config.toml` (codex ignores `OPENAI_BASE_URL`), or `./bin/agtbox.py codex --oss --local-provider lmstudio`.
- **pi** — add the endpoint to `~/.config/agent-box/pi/agent/models.json`.

## Layout

```
agtbox/
  cli.py                  # entry point: argparse, discover, resolve, run
  core.py                 # constants, Bind type, env tables, shared helpers
  install.py              # ensure_tools + install_script
  releases.py             # the downloadable-tool table (node, uv, gh, glab)
  context.py              # RunContext dataclass
  discovery.py            # discover_harnesses / discover_sandboxes
  harnesses/
    base.py               # Harness ABC
    claude.py             # Claude Code
    opencode.py           # opencode
    omos.py               # omos (opencode-based)
    codex.py              # OpenAI Codex
    pi.py                 # pi
    bash.py               # audit shell
  sandboxes/
    base.py               # Sandbox ABC
    bwrap.py              # bubblewrap sandbox
    podman.py             # podman sandbox
bin/
  agtbox.py               # thin shim: sys.path + agtbox.cli.main()
skills/
  agent-box/
    SKILL.md              # bundled skill, mounted read-only into each harness's skills dir
container/
  Containerfile           # the podman sandbox's image (debian:trixie + runtime/build packages)
test/
  test_agtbox.py          # stub-sandbox integration tests
  test_cli.py             # argv split, argparse, sandbox resolution
  test_core.py            # paths, Bind, arch_names, env tables
  test_install.py         # install-script assembly + end-to-end skip path
  test_releases.py        # the downloadable-tool table
  test_harnesses.py       # harness plugins
  test_sandboxes.py       # sandbox plugins
  test_discovery.py       # plugin discovery
.github/workflows/
  lint.yml                # CI: Python 3.11 + ruff + the Python test suite
CLAUDE.md                 # terse architecture reference (for AI assistants)
```

## Notes & caveats

- **The agent can persist only to:** the project and the four `agent-box` dirs (`~/.config`, `~/.local/share`, `~/.local/state`, `~/.cache`). Everything else is read-only or an ephemeral tmpfs; global installs persist (and are shared between runs) by design.
- **What stays *readable*:** `/usr` and `/etc` are bound read-only (needed for the toolchain, DNS, and the CA trust store), so system files there — including things like `/etc/passwd` and host config — are visible to the agent, just not writable. Your home directory, SSH/cloud keys, and the rest of the filesystem are hidden entirely (`$HOME` is an empty tmpfs).
- **Concurrent runs share** the config/cache/toolchain dirs (so agents see each other's installs); simultaneous installs of the same package could race.
- **Shared network.** The agent reaches the network like the host does — including services on `127.0.0.1` and cloud metadata endpoints. That's required for it to reach its APIs, but don't bind sensitive dev services to loopback while an agent is running.
- **Recommended host hardening (TTY injection).** A sandboxed process sharing your terminal can use the legacy `TIOCSTI` ioctl to push keystrokes into your shell — commands that would run *after* the agent exits. Close it once on the host (it's the kernel default on some distros but not all): `echo 'dev.tty.legacy_tiocsti=0' | sudo tee /etc/sysctl.d/99-agtbox.conf && sudo sysctl --system`. This doesn't affect clipboard copy/paste (that's OSC 52 / `xclip`-style, unrelated to `TIOCSTI`).
- **macOS / podman.** podman runs a Linux VM that shares your `$HOME`, so the `agent-box` dirs, your project, and this repo checkout (the bundled skill is mounted from it) must live **under `$HOME`**.
- **Shared home across different-arch machines (HPC).** If the same `$HOME` is mounted on nodes of different CPU architectures (e.g. x86_64 and aarch64), that's fine: the toolchain lives under `~/.local/share/agent-box/<arch>`, so each arch installs and uses its own native binaries while sharing config, state, and npm/pip/uv caches. The first run on each new arch does its own one-time install.
- **Behind a corporate proxy?** If a TLS-intercepting proxy sits between you and the internet, the **podman** sandbox bakes your company's CA certs into the image at build time: drop them (PEM, `.crt` extension) into `~/.local/share/certs/` (or set `AGENT_CERTS_DIR`) and they're trusted inside the container. The **bwrap** sandbox needs nothing — it reuses your host's own trust store (the `/etc` CA binds, plus `/var/lib/ca-certificates` on SLES/openSUSE, where `/etc/ssl` symlinks into `/var`), so whatever your host already trusts, the agents trust too. The launcher also forwards `http_proxy`/`https_proxy`/`no_proxy` (and the uppercase forms) into the sandbox when they're set.
- **Locked-down network?** The harness CLIs (node + npm) are **required**; `uv`, `gh`, and `glab` are **auxiliary** and installed best-effort. They need only `github.com` and `gitlab.com`: the latest version is read from the `releases/latest` redirect, not from `api.github.com`, so there is no API host to allowlist and no API rate limit. The warning names the host each tool contacts first. If they're blocked while the node/npm registries are allowed, the install **warns and continues** — the core toolchain still completes (so the harnesses run) and isn't re-downloaded every launch. Re-run with `-u` to retry the skipped tools once they're reachable (e.g. via a proxy or once a host is allowlisted).
- **Coming from the old build?** The old image-based build (and its Charliecloud path) is gone; podman is back as the macOS sandbox but now uses a slim `agent-box` image built on demand. Config in `~/.config/agent-box` carries over; `podman image rm agent-box` forces a fresh image build next run.
- **Upgrading the caches.** The old shared `~/.cache/agent-box/opencode` and `~/.cache/agent-box/omos` dirs are no longer used and can be deleted. Each arch downloads its own cache once on first run.
- See [`CLAUDE.md`](CLAUDE.md) for the architecture-level reference.

## License

[GNU AGPL v3](LICENSE).
