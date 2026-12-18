# Agent Box

Run terminal AI coding agents in their harnesses — **Claude Code**, **opencode**, **OpenAI Codex**, and **pi** — inside an unprivileged sandbox. Agent Box defaults to **[bubblewrap](https://github.com/containers/bubblewrap)** on Linux and falls back to **Podman** over a slim Linux image. Experimental microVM options are available on Linux and Apple Silicon. The sandbox backends share the same per-user Agent Box home and toolchain.

The implementation is the `agtbox/` Python package; `bin/agtbox.py` is a thin shim over it.

## Why

- **Isolation.** Each agent runs in a fresh sandbox: under bwrap your real `$HOME` is replaced by a dedicated **Agent Box home** and the whole filesystem is read-only except a handful of dirs; under podman the rootfs is a throwaway image and the host filesystem isn't visible at all except the same handful of dirs. Either way the agent can only persist to the project, the Agent Box home and its own `/tmp` dir. A prompt-injected agent can't read your dotfiles/keys or scribble on your system.
- **Uses what you already have.** System packages (python, git, ripgrep, gcc, …) come straight from your host. Only the bits that aren't system-wide — node, `uv`, the harness CLIs, and the GitHub/GitLab CLIs (`gh`/`glab`) — are installed into the Agent Box home on first run.
- **One launcher, no obfuscation.** `agtbox.py` runs any of the harnesses and passes each harness's *own* flags straight through — put them after a `--` separator (`agtbox.py claude -- --resume`) and there's nothing else to learn.
- **One home persists; the rest of the sandbox doesn't.** Harness config and logins, the toolchain, anything an agent installs globally, and download caches all live in one directory — the **Agent Box home** (default `~/.agent-box/home`), mounted as the sandbox's `$HOME` — so logins, history, and installed tools survive while each run starts from a clean sandbox.

## Requirements

- **A sandbox.** Agent Box automatically selects **bubblewrap** (`bwrap`, with unprivileged user namespaces) or **Podman**, in that order. On macOS, set up Podman with `brew install podman && podman machine init && podman machine start`. For an explicit microVM backend, see [MicroVM sandboxes](#microvm-sandboxes).
- **python3** — the launcher itself is a Python 3 script (stdlib only, no third-party packages). Under bwrap, the host also supplies the tools the agents lean on (`git`, `curl`, `tar` during setup; `ripgrep`/`jq`/compilers as projects need them); under podman those come from the image, so the host needs only podman + python3.
- Everything else — node, `uv`, and the harness CLIs — is **installed automatically on first run** into the Agent Box home, under `~/.local` (the same toolchain for both sandboxes), with `uv`, `gh`, and `glab` fetched from their GitHub/GitLab release tarballs. Local-model *serving* is out of scope (run e.g. [LM Studio](https://lmstudio.ai) separately and point an agent at it; see below).

## Quick start

```bash
git clone https://github.com/cadejager/agent-box
cd agent-box

cd ~/src/myproject
~/agent-box/bin/agtbox.py config      # set the project up (once): shows what it will write, asks
~/agent-box/bin/agtbox.py claude      # Claude Code in this project
~/agent-box/bin/agtbox.py opencode    # opencode
~/agent-box/bin/agtbox.py codex       # OpenAI Codex
~/agent-box/bin/agtbox.py pi          # pi
```

A project must be set up with `config` before its first launch; a launch in a directory nobody configured stops with a message saying so. The **first** launch installs the toolchain (node + `uv` + the requested harness's CLI + `gh`/`glab`) into the Agent Box home — a one-time download, done inside the sandbox so the installers can't touch your host (under podman it also builds the image first). `uv` is installed from its GitHub release tarball; later launches start instantly. The project directory is bound into the sandbox **at its real absolute path**, so any path the agent prints is valid on your host. `bin/agtbox.py` can be run from anywhere.

## Usage

```
agtbox.py -h
agtbox.py <harness> [-h] [-s SANDBOX] [-p DIR] [-- HARNESS_ARGS...]
agtbox.py update    [-h] [-s SANDBOX] [-H HOME]
agtbox.py build     [-h] [-s SANDBOX]
agtbox.py config    [-h] [-s SANDBOX] [-p DIR] [-H HOME] [-w PATH]... [-r PATH]... [-x PATH]... [-y]
```

The harness or command comes **first**, its flags after it; each has its own `-h`. To pass arguments to the harness, put them **after a `--` separator** — everything after `--` is forwarded verbatim (the same convention as `cargo run --`, `kubectl exec --`, `env`). A bare `agtbox.py <harness>` needs no `--`. Run `agtbox.py <harness> -- --help` for a harness's own help.

`bash` is also a harness choice: it drops you into an interactive shell **inside the sandbox** with the same binds and env, so you can audit/verify the sandbox setup directly (`agtbox.py bash`, or `agtbox.py bash -- -c '…'`) instead of finding the container/namespace and attaching. It runs the system `/usr/bin/bash`.

| Command | What it does |
|---------|--------------|
| `<harness>` | Run `claude`, `opencode`, `codex`, `pi` or `bash` in the project's sandbox |
| `config` | Print the project's config files, sandbox, home, planned mounts (with layers and overrides) and env names. With `-w`/`-r`/`-x`/`-H`, or when the project has no config yet, it first shows the changes and the resulting mounts and asks before writing. Works with no sandbox installed (without the sandbox's own mounts) |
| `update` | Refresh the core toolchain and every harness's packages in a home; works in any directory |
| `build` | Fetch the current base image and rebuild the sandbox image (no-op under bwrap) |

| Flag | Meaning |
|------|---------|
| `-p DIR`, `--project DIR` | The project directory (default: the current directory) |
| `-s SANDBOX` | Select `bwrap`, `podman`, `krun`, or `container`. Automatic selection tries bwrap, then Podman. |
| `-w PATH` | (`config`) mount PATH **read-write** (repeatable) |
| `-r PATH` | (`config`) mount PATH **read-only** (repeatable) |
| `-x PATH` | (`config`) **hide** PATH's contents inside the sandbox (repeatable); see [Hides](#hides) |
| `-H HOME`, `--home HOME` | (`config`/`update`) the Agent Box home dir; its `<arch>` subdirectory is mounted as `$HOME` (default: the host config's `home`, else `~/.agent-box/home`) |
| `-y` | (`config`) apply without asking (the preview is still printed, with a warning) |

```bash
agtbox.py config -w ~/datasets -r ~/reference-data   # set up this project with two extra dirs
agtbox.py config -r ~/src -x ~/src/client-x          # later: all of ~/src read-only, one dir hidden
agtbox.py config -H ~/work/clientx-home              # a separate home: its own logins, config and tools
agtbox.py config                                     # what this project gets, layer by layer
agtbox.py claude                                     # run in the current (configured) directory
agtbox.py claude -p ~/src/myproject                  # run against another configured directory
agtbox.py claude -- --resume                         # resume — pick a claude session interactively
agtbox.py codex -- resume 0f3c1a…                    # resume a specific codex session
agtbox.py claude -- --model opus --effort high       # the harness's own flags, after --
agtbox.py update                                     # update the toolchain and every harness CLI
```

Session handling is just each harness's native syntax, after `--`: claude `--continue` / `--resume [ID]` / `--fork-session`; opencode `--continue` / `--session ID` / `--fork`; codex `resume [ID]` / `fork [ID]`; pi `--continue` / `--resume` / `--session ID` / `--fork ID`.

pi signs in with its own `/login` (subscription OAuth or a pasted API key), saved in `~/.pi/agent/auth.json` in the home, so it persists across runs and projects. An exported `ANTHROPIC_API_KEY` etc. reaches pi only if you list it in a config file's `env`.

opencode is **v2**, launched `--standalone` (a private server per run) with its shared background service disabled. That setting is saved as `service.json` in its config dir (`~/.config/opencode` in the home): commit or gitignore it.

OpenCode shares its **config, state, cache, and software environment** across
projects. Its data lives in `~/.local/share/opencode` inside the home. The host's
`OPENCODE_DB` is not passed unless you list it in a config file's `env` (on a network filesystem OpenCode's per-project value replaces it). The project (`-p`, default the current directory)
sets the sandbox's working directory and primary writable project mount.

**Servers and API keys** go in `~/.config/opencode/opencode.json` in the home
(on the host: `~/.agent-box/home/<arch>/.config/opencode/opencode.json`; one per
arch). Agent Box never writes or changes it. OpenCode reads it on every launch, in every project,
so a key you add there works everywhere at once. Several OpenAI-compatible
servers (e.g. LiteLLM) side by side:

```jsonc
{
  "$schema": "https://opencode.ai/config.json",
  "provider": {
    "litellm-a": {
      "npm": "@ai-sdk/openai-compatible",
      "name": "LiteLLM A",
      "options": {
        "baseURL": "https://litellm-a.example.com/v1",
        "apiKey": "{file:~/.config/opencode/litellm-a.key}"
      },
      "models": { "gpt-x": { "name": "GPT X" } }
    },
    "litellm-b": {
      "npm": "@ai-sdk/openai-compatible",
      "name": "LiteLLM B",
      "options": { "baseURL": "https://litellm-b.example.com/v1", "apiKey": "sk-…" },
      "models": { "claude-y": { "name": "Claude Y" } }
    }
  }
}
```

Keep keys in their own files (`chmod 600 ~/.config/opencode/*.key`) and point to
them with `{file:…}`, or put them inline. Like every login in the home, they are
readable by any agent that uses this home.

**Browser logins** (`opencode auth login`, e.g. Anthropic or GitHub Copilot) are
stored in OpenCode's database, so where they work depends on where the home is.
Agent Box picks the database layout itself:

- **Local filesystem (or one it can't identify)** — one shared `opencode.db` for
  every project, and launches run concurrently; log in once and every project has it.
- **Network filesystem** (on Linux: NFS, Lustre, GPFS, CIFS/SMB, Ceph, BeeGFS,
  Panasas, AFS, StorNext, and any FUSE mount such as sshfs) — one database and lock per project, because launches on other
  nodes could corrupt a shared SQLite database there. Different projects run at
  the same time from any node. Browser logins are then per project: log in once
  in each project. API keys in `opencode.json` still work everywhere, so on a
  network filesystem prefer API keys there. The bundled skill tells OpenCode
  this, so it can explain it if you ask why it keeps asking you to log in.

The per-project files, in the home:

```
~/.local/share/opencode/projects/<name>-<hash>.db    # the project's database
~/.local/share/opencode/projects/<name>-<hash>.path  # which project it belongs to
~/.local/share/opencode/projects/<name>-<hash>.lock  # held while it runs
```

`<name>` is the project directory's name and `<hash>` comes from its real path on
the launching node. Moving or renaming a project starts a fresh database (the old
one stays); a project reached through different mount paths on different nodes
gets different databases. The shared `opencode.db` and the per-project databases
are separate files: a home used both from a local disk and over the network keeps
both sets of history, each used where it applies.

A second launch of the **same project** is refused with the owner's host,
launcher PID, start time, project, and an exact `rm -- …/<name>-<hash>.lock`
recovery command. A killed launcher or crashed host can leave the lock behind:
remove it only after confirming the original run has stopped or its node is down.
Locks are never broken automatically. The lock is cooperative (OpenCode run
outside Agent Box ignores it) and it doesn't make SQLite's
[WAL mode network-safe](https://sqlite.org/wal.html); it only keeps two Agent Box
launches off one database.

`agtbox.py update` updates the toolchain and every harness's npm package in place, in the home it prints (`-H` picks another). Run it any time you want the latest agent CLIs.

## MicroVM sandboxes

Both microVM backends are experimental and selected with `-s`. They use the Debian image in `container/Containerfile` and the project's existing mount plan, including the persistent Agent Box home and per-home `/tmp`. Shell launches and install steps each start a guest.

- **Linux** — `agtbox.py bash -s krun` uses local Podman with the `krun` OCI runtime. Install Podman and `krun` (the `crun-krun` package on Fedora), and make sure your user can read and write `/dev/kvm`. Use rootless Podman so writes are owned by your host user. [krun manual](https://github.com/containers/crun/blob/main/krun.1.md)
- **Apple Silicon** — install Apple Container 1.3 or later, run `container system start`, then launch with `agtbox.py bash -s container`. Apple Container shares the configured host paths with the guest directly and runs the workload using your numeric UID and GID. Agent Box uses Apple Container's path masks for hides. macOS 15 has additional networking limits. [Install Apple Container](https://github.com/apple/container#install-or-upgrade) · [macOS 15 limitations](https://github.com/apple/container/blob/1.3.0/docs/technical-overview.md#macos-15-limitations)

On a configured scratch project, start with `agtbox.py bash -s krun -- -c 'uname -a; id; pwd'` on Linux or substitute `-s container` on macOS. Before using a project with sensitive data, verify on that host that the guest can write to the project and `/tmp`, a read-only mount rejects writes, and a hidden test file inside a mounted directory no longer shows its contents. Try an interactive shell and Ctrl-C, too. To rebuild either image after changing your CA certificates, run `agtbox.py build -s krun` or `agtbox.py build -s container`.

## How it works

- **Package + shim.** The implementation lives in the `agtbox/` Python package (stdlib only). `bin/agtbox.py` is a thin shim — it adds the repo root to `sys.path` and calls `agtbox.cli.main()`. You can also run it as `python3 -m agtbox`.
- **Harnesses and sandboxes are discovered at runtime.** `cli.main()` scans `agtbox/harnesses/` and `agtbox/sandboxes/` for subclasses of `Harness` and `Sandbox` — no hardcoded lists. The argparse harness subcommands and the `-s` sandbox choices are built from whatever is found. Fork the repo and drop a new file in either directory to add a plugin without touching any other code.
- **Launcher.** `cli.main()` builds the sandbox command as an argv array. Most launches exec it. OpenCode with per-project databases takes the project's lock, forwards signals and waits for the sandbox to exit, then releases the lock. The config files' `env` lists control which host settings reach the sandbox.
- **Locked-down sandbox (bwrap).** `/usr`, `/bin`, `/lib`, `/etc`, … are bound **read-only** (machine-specific dirs like `/opt` or `/uenv` come from your host config); `$HOME` is the Agent Box home and `/tmp` is a per-home dir; networking is shared (the agents reach their APIs); and only these are writable, each bound at its real path: your **project**, the **Agent Box home**, the sandbox's `/tmp` dir, and any `rw` mounts. Nothing else on the host is even visible — your real home, SSH/cloud keys and `~/.agent-box/`'s host-only files (config, bwrap identity files) stay outside.
- **Container sandbox (podman).** When bwrap isn't available, the same dirs are bind-mounted (`-v`, with `:ro` for read-only mounts) at the same paths into a throwaway container built from `container/Containerfile` (`debian:trixie` + git/ripgrep/openssh-client/build-essential/… — node/uv/the CLIs live in the home, so an image rebuild never touches them). It runs as the container's root, which rootless podman maps to your host user, so the files the agent writes stay owned by you; networking is shared. The image auto-builds on first use; `agtbox.py build` rebuilds it.
- **Toolchain at native paths.** node, `uv`/`uvx`, `gh`/`glab`, the harness CLIs and anything an agent installs globally (`npm -g`, `uv tool`, `uv python install 3.12` — which also puts `python3.12` on the PATH — and `pip install --user`) live in the home at their tools' default paths (`~/.local/bin`, `~/.local/lib`, `~/.local/share/uv`, …), with `PATH` starting at `~/.local/bin`. Installs persist across runs and are shared between harnesses, so they stick around and the CLIs can auto-update. Plain `pip install` targets the system Python, which is read-only in bwrap, so use `uv`, a venv, or `pip install --user`. Project dependencies still belong in the project (a `.venv`, `node_modules`, …).
- **A bundled skill.** `skills/agent-box/SKILL.md` tells the agent what its sandbox provides (`uv`/`uvx`/`npm`/`npx`/`gh`/`glab`, how to get more software without asking, what persists). It's mounted read-only as a single `agent-box` directory inside the **launched** harness's skills dir (`~/.claude/skills` for Claude, `~/.agents/skills` for Codex, opencode, and pi), so your own skills are untouched; put them in the same dir in the home. Don't name your own skill `agent-box`: that name is the bundled mount point. An empty `agent-box` folder may be left in the skills dir of other harnesses (they ignore it).

## The Agent Box home

One persistent directory is mounted as the sandbox's `$HOME` (at the same path as your real home, so paths in tools' output look familiar). Each project config names its home: `config` records the default, `~/.agent-box/home` (or the host config's `home`), or the one you give with `-H` (resolved to its real path; created with mode 0700 on the first launch). The directory actually mounted is that path's **`<arch>` subdirectory** (`~/.agent-box/home/aarch64`, `~/.agent-box/home/x86_64`, …), so each CPU architecture gets a complete home of its own. The home is **self-contained** — config, logins, harness data, the toolchain and the caches are all inside — so copying or deleting one is complete, and a project that needs separation just uses its own home. Each launch copies anything missing from `/etc/skel` into it, never overwriting your files (from your host under bwrap, from the image under podman).

**All harnesses that share a home can read and change each other's config and logins** — Claude's token and settings (including hooks a later `claude` runs), opencode loading Claude's `CLAUDE.md` and skills, a `bash` shell seeing everything. That's deliberate (debug one harness with another); to keep harnesses or projects apart, give them different homes.

```
~/.agent-box/                        host-only; never mounted into a sandbox
  home/<arch>/                       the default home for this arch (mounted at $HOME)
  passwd, group                      bwrap identity overlays
  config.json                        host config (skeleton written by the first config)
  config/<dir>_<hash>.json           per-project config, one per project dir
  hidden-dir, hidden-file            mode-0000 placeholders mounted over hidden paths

<home>/<arch>/                       any home, default or -H; both levels mode 0700
  .bashrc, .profile, …               from /etc/skel (missing files only)
  .claude/, .claude.json, .codex/,   harness config + logins, at native paths
  .pi/, .config/opencode/, …
  .config/git/, .config/gh/,         git / gh / glab, natively
  .config/glab-cli/
  .ssh/                              mode 0700; keys + known_hosts for git push
  .local/share/opencode/             OpenCode DB(s), repos, logs
  .local/state/…                     harness state
  .local/bin/, .local/lib/, .cache/  toolchain and caches, at their native paths

/tmp/<USERNAME>/agent-box/<home-id>/  → the sandbox's /tmp
```

`<home-id>` is the home folder's name + `_` + 12 hex of the SHA-256 of its real path (default home: `home_<hash>`). It names the home you configured, not its `<arch>` subdirectory, so `/tmp` is shared by all of that home's arches.

- **One home per arch.** The home you configure (the project config's `home`, set by `config`) holds one complete home per CPU architecture, in `<home>/<arch>` (`x86_64`, `aarch64`; macOS's `arm64` counts as `aarch64`). Only this machine's arch dir is mounted. On a filesystem shared by machines of different architectures (e.g. an HPC cluster), each arch has its own toolchain, caches, config, logins and sessions, so you log in once per arch, and the first run on each new arch does its own one-time install. Both the home you configure and its arch dir must be private to you (not a symlink, not owned by someone else, not group/world-writable).
- **`/tmp`.** The sandbox's `/tmp` is `/tmp/<USERNAME>/agent-box/<home-id>` on the host (`$TMPDIR/agent-box/<home-id>` on macOS), so it survives between runs and follows your host's `/tmp` clean-up. Each level is created 0700, and a launch is refused if one is a symlink, owned by someone else, or group/world-writable.
- **Mounting paths under your home.** A project or mount whose path is under `$HOME` is mounted at that path *inside the Agent Box home*; the launcher creates the empty mountpoint there, read-only (a 0500 directory or 0400 file, never deleted; the bundled skill tells agents it's just a mountpoint), so writing to it after the mount is removed fails instead of quietly writing into the home. Under bwrap, the directories bwrap itself makes to reach a mount outside every other mount (e.g. `/mnt` for a `/mnt/data` mount) are read-only too. A project at `~` itself, or `~`, `~/.agent-box` or a parent of either as a mount or home, is refused (see blocks below): it would mount your real home, keys and all, over the Agent Box home. A home must be yours alone: one owned by someone else or group/world-writable is refused, since anyone who can write it could run code as you through it and read your logins.

## Mounts: config files, hides and blocks

Every mount comes from one of six **layers**, lowest first:

1. **built-in** — the home at `$HOME`, the per-home `/tmp`, and the built-in hides
2. **sandbox** — bwrap's system mounts (`/usr`, `/etc`, `/bin`, `/lib`, `/dev`, `/proc`, …); none under podman
3. **host** — `~/.agent-box/config.json`
4. **project dir** — the project (`-p`, default the current dir), read-write, at its real path
5. **project** — `~/.agent-box/config/<dir>_<hash>.json`
6. **skill** — the bundled skill, always on top

A higher layer replaces a lower one at the **same path** (a project `ro` entry for the project dir makes it read-only; one at `~/.config/gh` uncovers a built-in hide), and `config` flags every such override with what it replaced (`[overrides built-in hide]`). Mounts are applied **parent before child** whatever order they are listed in, so a read-only `~/src` and a writable `~/src/proj` give a writable `proj` inside a read-only `src`. The same path twice in one layer is an error. A missing **read-write** source is an error; a missing **read-only** source is skipped with a warning (host configs on a shared home list machine-specific dirs that exist on some nodes only), unless skipping it would expose a lower mount at the same path (say, a host read-write mount of a path the project makes read-only): then it's an error.

### Configuring a project

Mounts are set up **outside a launch**, with `config`, so their warnings and questions show in a plain terminal before any TUI starts. Run with no flags in a configured project, it only prints the config file names and the mounts. With `-w`/`-r`/`-x`/`-H`, or in a project with no config yet (which starts from an empty one with the default home), it:

1. **Resolve each path once.** `-w PATH`/`-r PATH` become `{"dst": PATH, "src": realpath(PATH)}`: the sandbox sees the mount at the path you typed (written `~/…` under `$HOME`), backed by the real directory behind any symlinks. `-x PATH` and `-H HOME` are resolved to their real paths too.
2. **Check everything before writing:** every source exists, blocks allow it, and the whole config plans without error (so a `dst` already in the project config is refused as given twice). No sandbox is started.
3. **Preview** each new entry as `dst → src`, marked `(through a symlink)` when the two differ, plus any `home` change and whether the host config skeleton is about to be written, then the full report of the result: the mount tree with every override marked, and every warning. A `dst` over one of the sandbox's own mounts (say `/usr`) shows as `[overrides sandbox ro]`.
4. **Ask** `Apply these changes? [y/N]`. With `-y` it applies without asking but still prints the preview, followed by a warning. Without a terminal and without `-y` it stops and changes nothing.
5. **Write** the files (mode 0600).

There is no replace or remove: edit the project file for that (`config` prints its path). The project is always identified by its real path, so a symlinked name for the same directory uses the same config, mount and OpenCode database.

**Launches never resolve a symlink.** They check that every configured host path (the home, each `src`, each existing host/project hide) still contains no symlink anywhere from `/`, and that nothing on the way to any mountpoint has been turned into one (only the sandbox's own fixed system mounts, like bwrap's `/etc/passwd`, are not walked), and refuse to start otherwise:

```
Error: /home/you/data (mounted at ~/data, /home/you/.agent-box/config/…json) contains a symlink: /home/you/data
```

Configs from before this format (plain path strings in `rw`/`ro`, or a project file with no `home`) are refused with an error naming the file: remove the project file and run `config` again.

### Config files

Three JSON files share one shape: the **built-in** `config.json` in this repo, the **host** file `~/.agent-box/config.json`, and one **project** file per project dir, `~/.agent-box/config/<dir>_<hash>.json` (`<dir>` = the project folder's name, `<hash>` = 12 hex of the SHA-256 of its real path). `config` writes the project file, and the host file as an empty skeleton if it's missing:

```json
{
  "home": "/gpfs/you/.agent-box/home",
  "block": [],
  "mounts": {
    "rw": [{"dst": "~/data", "src": "/gpfs/you/data"}],
    "ro": [{"dst": "/opt/tools", "src": "/opt/tools"}],
    "hide": ["/gpfs/you/data/.env"]
  },
  "env": []
}
```

- `home` — the Agent Box home. A launch reads it **only from the project file**, which `config` always fills in with a resolved path. The host and built-in values are defaults for `config` and `update`.
- `mounts.rw`, `mounts.ro` — `{"dst", "src"}` entries: `dst` is the path inside the sandbox (absolute, or `~/…` for the sandbox `$HOME`), `src` the host path (absolute or `~/…`). A plain mount is just one with `dst` equal to `src`. The lists add up across layers.
- `mounts.hide` — host paths to hide (absolute or `~/…`). A hand-written `~/…` (in `src`, `hide` or `home`) expands to your `$HOME` as is; if that goes through a symlink, launches refuse it like any other symlinked path, so write the real path there.
- `env` — environment variables for the sandbox (below).
- `block` — paths that may never be mounted (below). The lists add up; no layer can remove a block.
- Unknown keys, wrong types and invalid JSON stop the launch with an error naming the file. Hand edits are checked at every launch like `config`'s own entries.

A host file for an HPC system might be:

```json
{
  "home": "",
  "block": [],
  "mounts": {
    "rw": [{"dst": "/scratch/you", "src": "/scratch/you"}],
    "ro": [{"dst": "/uenv", "src": "/uenv"},
           {"dst": "/cpe", "src": "/cpe"},
           {"dst": "/opt", "src": "/opt"}],
    "hide": []
  }
}
```

`~/.agent-box/` is never mounted, so the agent can neither read nor change these files, and a cloned repo can't bring its own mounts.

### Environment

The sandbox starts with an empty environment. Agent Box sets `HOME`, `PATH` and `PIP_BREAK_SYSTEM_PACKAGES` (plus `TZ` under podman, from the host's zone unless you configure one; OpenCode on a network filesystem sets `OPENCODE_DB`, replacing any you configure). Everything else comes from `env` in the config files, the same convention as `podman run -e` and Docker Compose's `environment:` list:

- `"NAME"` passes your shell's value, only when it's set (and not empty).
- `"NAME=VALUE"` always sets it (`"NAME="` sets it empty).

The built-in file passes only your terminal and locale (`TERM`, `COLORTERM`, `LANG`, `LANGUAGE`, `LC_ALL`, `LC_CTYPE`). Proxies, API keys, endpoints, model names and feature flags are yours to add. For the same name, the higher layer wins (project over host over built-in), so a project can turn a host setting off by giving its own value. A name listed twice in one file, an invalid name, a null byte, or a name Agent Box reserves (`HOME`, `PATH`, `PIP_BREAK_SYSTEM_PACKAGES`, `npm_config_prefix`/`NPM_CONFIG_PREFIX` — the harness must install into `~/.local` — and anything starting with `AGT_`, the install's own settings) stops the launch with an error naming the file. Every harness gets the same variables, including the `bash` shell, and so does the toolchain install (so a configured proxy reaches its downloads).

A work host file might be:

```json
{
  "env": ["HTTP_PROXY", "HTTPS_PROXY", "NO_PROXY",
          "ANTHROPIC_BASE_URL", "ANTHROPIC_AUTH_TOKEN",
          "ANTHROPIC_DEFAULT_OPUS_MODEL=claude-opus-5-5",
          "CLAUDE_CODE_DISABLE_EXPERIMENTAL_BETAS=1"]
}
```

### Hides

A hide covers a host object's contents: a directory looks empty (mode 0000 under bwrap, so listing it says "Permission denied"; under podman the container's root ignores the mode and sees an empty, read-only dir), a file reads as empty. A hide names a **host path** and acts wherever a mount shows that object, at whatever path inside the sandbox: hiding `~/src/client-x` does something with a mount of `~/src` (or of `~/src` at another `dst`), and nothing without one. A hide that doesn't exist yet, or that no mount shows, is skipped silently; `config` marks one that doesn't exist yet in the preview, and its mount tree shows where each hide lands. A hide inside another hide adds nothing and is dropped. On macOS, whose filesystems ignore case by default, hides and blocks are matched ignoring case and Unicode form, so `-r ~/library` still gets the `~/Library` hides. The built-in hides are resolved to their real paths at launch; your own are resolved once, by `config`.

Nothing can be mounted **inside** a hide (it's an error, naming both paths). To uncover part of a hidden tree, mount the hidden path itself, which overrides the hide.

Limits: only the contents are hidden, the name stays visible; a hardlink, or another mount that reaches the same file by a different path, bypasses it; the hidden path can't be renamed or removed inside the sandbox.

The built-in hides are every well-known key and key dir:

| Hidden | Why |
|---|---|
| `~/.ssh`, `~/.gnupg` | SSH and GPG keys |
| `~/.aws`, `~/.azure`, `~/.kube`, `~/.config/gcloud` | cloud and cluster credentials |
| `~/.netrc`, `~/.git-credentials`, `~/.config/gh`, `~/.config/glab-cli` | git and forge tokens |
| `~/.docker/config.json`, `~/.docker/run`, `~/.colima`, `~/.lima`, `~/.config/containers`, `~/.local/share/containers` | container registry logins and runtime sockets |
| `~/.local/share/keyrings`, `~/.local/share/kwalletd`, `~/Library/Keychains` | OS credential stores |
| `~/.mozilla`, `~/.config/mozilla`, `~/snap/firefox`, `~/snap/chromium`, `~/.config/google-chrome`, `~/.config/chromium`, `~/Library/Application Support/{Firefox,Google/Chrome,Chromium}`, `~/Library/Safari`, `~/Library/Cookies` | browser profiles (cookies, saved passwords) |

So `-r ~/.config` shows your config with `gh`, `gcloud`, `containers` and the browser profiles hidden. None of these is in the sandbox unless you mount a parent: the sandbox's `~/.ssh` is the Agent Box home's own.

### Blocks

Blocking a path refuses mounting **it or anything above it** (the project, every mount's `src`, and the home), because mounting a parent would expose it. Paths **inside** a blocked path are still allowed when named directly. An entry ending in `/*` also refuses everything inside. Both the block and the path are compared with symlinks resolved (on macOS also ignoring case and Unicode form), by `config` and again at every launch. A mount's `dst` is not checked: it only decides where a source appears inside the sandbox.

| Blocked | Why |
|---|---|
| `~` | your real home over the Agent Box home would expose everything (so `/home` and `/` are refused too) |
| `~/.agent-box` | Agent Box's host-only files; a path inside it (another home) is fine |
| `~/.agent-box/config.json`, `~/.agent-box/config/*` | a config the agent could write would let it widen its own sandbox |
| `~/.agent-box/hidden-dir`, `~/.agent-box/hidden-file` | a writable placeholder would break every hide |
| `~/.agent-box/passwd`, `~/.agent-box/group` | the bwrap identity files: a writable one would change `/etc/passwd` in every running bwrap sandbox |
| `/run/*`, `/var/run/*` | container-runtime and D-Bus sockets, ssh/gpg agents |
| `/proc/*` | |
| `/System`, `/Library`, `/Applications`, `/Volumes` | macOS system roots |

## Pointing an agent at a local model

Serve the model yourself (e.g. LM Studio), then:

- **Claude Code** — set `ANTHROPIC_BASE_URL` (and optionally `ANTHROPIC_AUTH_TOKEN` / `ANTHROPIC_DEFAULT_SONNET_MODEL`) in a config file's `env`, e.g. `"ANTHROPIC_BASE_URL=http://localhost:1234"`, or list the bare name and export it.
- **Codex** — set the endpoint in `~/.codex/config.toml` in the home (codex ignores `OPENAI_BASE_URL`), or `./bin/agtbox.py codex --oss --local-provider lmstudio`.
- **pi** — add the endpoint to `~/.pi/agent/models.json` in the home.
- **opencode** — add it as a provider in `~/.config/opencode/opencode.json` in the home (see above).

## Layout

```
agtbox/
  cli.py                  # entry point: argparse subcommands, launch, update, build
  configure.py            # config layers -> mounts, shared checks, the config command
  paths.py                # lstat walks: symlink checks, mountpoints
  core.py                 # constants, env tables, hide placeholders, shared helpers
  config.py               # the JSON config layers (built-in, host, project)
  mounts.py               # the mount planner: layers, blocks, hides, overrides, ordering, tree
  install.py              # ensure_tools + install_script
  releases.py             # the downloadable-tool table (node, uv, gh, glab)
  context.py              # RunContext dataclass
  home.py                 # the Agent Box home: per-arch layout, /tmp, skeleton
  discovery.py            # discover_harnesses / discover_sandboxes
  harnesses/
    base.py               # Harness ABC
    claude.py             # Claude Code
    opencode.py           # opencode
    codex.py              # OpenAI Codex
    pi.py                 # pi
    bash.py               # audit shell
  sandboxes/
    base.py               # Sandbox ABC
    bwrap.py              # bubblewrap sandbox
    podman.py             # podman sandbox
bin/
  agtbox.py               # thin shim: sys.path + agtbox.cli.main()
config.json               # the built-in config layer: default home, blocks, hides
skills/
  agent-box/
    SKILL.md              # bundled skill, mounted read-only into each harness's skills dir
container/
  Containerfile           # the podman sandbox's image (debian:trixie + runtime/build packages)
test/
  test_agtbox.py          # stub-sandbox integration tests
  test_cli.py             # argv split, argparse subcommands, sandbox resolution
  test_configure.py       # the shared config checks, config resolution
  test_paths.py           # the lstat walks
  test_core.py            # paths, placeholders, arch_names, env tables
  test_config.py          # config files: parsing, writing, layers
  test_mounts.py          # blocks, the planner, the tree printer
  test_home.py            # the Agent Box home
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

- **The agent can persist only to:** the project, the Agent Box home, the per-home `/tmp` dir, and any `rw` mounts. Everything else is read-only; global installs persist in the home (and are shared between runs and harnesses) by design.
- **What stays *readable*:** `/usr` and `/etc` are bound read-only (needed for the toolchain, DNS, and the CA trust store), so system files there — including things like `/etc/passwd` and host config — are visible to the agent, just not writable. Your real home directory, SSH/cloud keys, and the rest of the filesystem are hidden entirely (`$HOME` is the Agent Box home).
- **Concurrent runs share** the home (so agents see each other's config, logins and installs); simultaneous installs of the same package could race, and concurrent writes to one harness's files aren't locked against each other.
- **Shared network.** The agent reaches the network like the host does — including services on `127.0.0.1` and cloud metadata endpoints. That's required for it to reach its APIs, but don't bind sensitive dev services to loopback while an agent is running.
- **Recommended host hardening (TTY injection).** A sandboxed process sharing your terminal can use the legacy `TIOCSTI` ioctl to push keystrokes into your shell — commands that would run *after* the agent exits. Close it once on the host (it's the kernel default on some distros but not all): `echo 'dev.tty.legacy_tiocsti=0' | sudo tee /etc/sysctl.d/99-agtbox.conf && sudo sysctl --system`. This doesn't affect clipboard copy/paste (that's OSC 52 / `xclip`-style, unrelated to `TIOCSTI`).
- **macOS / podman.** podman runs a Linux VM that shares your `$HOME`, so the Agent Box home, your project, and this repo checkout (the bundled skill is mounted from it) must live where the VM can reach them: by default, **under `$HOME`**. Agent Box doesn't check this (your VM may share more); podman fails to start with a missing-path error if one isn't shared.
- **Shared home across different-arch machines (HPC).** If the same `$HOME` is mounted on nodes of different CPU architectures (e.g. x86_64 and aarch64), that's fine: each arch gets its own home in `<home>/<arch>` (see above), with its own toolchain, config and logins, so log in once per arch. The first run on each new arch does its own one-time install.
- **Behind a corporate proxy?** If a TLS-intercepting proxy sits between you and the internet, the **podman** sandbox bakes your company's CA certs into the image at build time: drop them (PEM, `.crt` extension) into `~/.local/share/certs/` and they're trusted inside the container. The **bwrap** sandbox needs nothing — it reuses your host's own trust store (the `/etc` CA binds, plus `/var/lib/ca-certificates` on SLES/openSUSE, where `/etc/ssl` symlinks into `/var`), so whatever your host already trusts, the agents trust too. List your proxy variables (`HTTPS_PROXY` etc.) in your host config's `env` so they reach the sandbox and the toolchain install.
- **Locked-down network?** The harness CLIs (node + npm) are **required**; `uv`, `gh`, and `glab` are **auxiliary** and installed best-effort. They need only `github.com` and `gitlab.com`: the latest version is read from the `releases/latest` redirect, not from `api.github.com`, so there is no API host to allowlist and no API rate limit. The warning names the host each tool contacts first. If they're blocked while the node/npm registries are allowed, the install **warns and continues** — the core toolchain still completes (so the harnesses run) and isn't re-downloaded every launch. Run `agtbox.py update` to retry the skipped tools once they're reachable (e.g. via a proxy or once a host is allowlisted).
- See [`CLAUDE.md`](CLAUDE.md) for the architecture-level reference.

## License

[GNU AGPL v3](LICENSE).
