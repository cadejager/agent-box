# Harness plugins

A **harness** is one AI coding CLI that Agent Box can launch inside the sandbox
(e.g. `claude`, `opencode`, `codex`, plus `bash` as an audit shell). Each is a
small plugin: one file in this directory defining a subclass of `Harness`.

Plugins are **discovered at runtime** (`agtbox/discovery.py` scans this folder),
so adding one requires **no** edits to the CLI, argparse choices, or install
tables — drop the file and it appears in `--help` and as a launch target.

## How to add a harness

1. Create `agtbox/harnesses/<name>.py`. **The file name must equal the harness's
   `name`** (`claude.py` → `name = "claude"`); a test enforces this.
2. Define a class subclassing `Harness` (from `agtbox.harnesses.base`) and set the
   fields below.
3. Add a test to `test/test_harnesses.py` asserting its `bin`/`packages`/`skills_dir`.
4. Run `python3 -m unittest discover -s test`.

That's it — no registry to update.

## Fields and properties

Subclass `agtbox.harnesses.base.Harness` and set what you need. Everything except
`name` has a sensible default, so a minimal harness is a few lines.

| Member | Kind | Default | Meaning |
|--------|------|---------|---------|
| `name` | class attr `str` | `""` (**required**) | The CLI name, the argparse choice, the discovery key. Must match the file name. |
| `packages` | class attr `tuple[str]` | `()` | **npm** package names, installed with `npm install -g` into the home's toolchain (`~/.local`) the first time this harness is launched. `()` if the harness ships no npm package (e.g. `bash`). |
| `default_args` | class attr `tuple[str]` | `()` | Args always passed to `bin`, **before** the user's args after `--` (opencode: `--standalone`). |
| `setup_args` | class attr `tuple[str]` | `()` | If set, `bin *setup_args` runs in the harness's normal sandbox (same binds/env) before every launch; a failure warns and the launch continues (opencode: `service set disabled true`). |
| `ports` | class attr `tuple[int]` | `()` | Ports inside the sandbox the host should reach for this harness (codex: `(1455,)`, its login callback server). On the harness run only, the podman sandbox publishes each host-free declared port as `127.0.0.1:<port>` on the host's loopback → container port `<port> + 10000`, and pre-launches a stdlib TCP relay (`container/port-relay.py`, bind-mounted read-only) in the container bridging `<port> + 10000` → `127.0.0.1:<port>` — codex binds its login server to the container's loopback, which published ports cannot reach directly. A busy host port: stderr warning, no publish, the launch continues. Loopback-only on the host; bwrap ignores it (its network is shared). `()` for harnesses that open no ports. |
| `skills_dir` | class attr `str` | `""` | Home-relative dir the bundled `agent-box` skill is mounted into, read-only, at `<home>/<skills_dir>/agent-box`, for this harness only (claude `.claude/skills`; codex, opencode, pi `.agents/skills`). `""` = no skill (`bash`). |
| `bin` | property `str` | `f"{core.HOME}/.local/bin/{name}"` | Path to the executable **inside the sandbox**. The default points at where `npm -g` installs binaries (npm's default prefix is `~/.local`). Override only for a system binary (`bash` → `/usr/bin/bash`). |
| `run(sandbox, ctx)` | method | setup, then exec | Launch the harness after sandbox/toolchain preparation. On a network filesystem, OpenCode uses a per-project database and lock, held across setup and `sandbox.wait(ctx)` (which forwards termination signals and returns the exit status). |

Use **tuples** (not lists) for `packages`/`default_args`/`setup_args` so the
shared class-level default can never be mutated in place and leak between harnesses.

### Config lives in the home

There is no `binds`. Every harness runs with one persistent **Agent Box home**
mounted as `$HOME`, so its config, logins and data simply live at the paths the
tool already uses (`~/.gemini`, `~/.config/<tool>`, …) and persist with no
declaration. All harnesses share that home and can read each other's config; a
harness that needs separation is run with a different `--home`. Only one thing
needs declaring:

- `skills_dir` — see the table; the launcher mounts the skill, the harness file
  builds no mount.

## Worked example

A hypothetical `gemini` harness (npm package `@google/gemini-cli`, config in
`~/.gemini`; the user lists `GEMINI_API_KEY` in their config `env`):

```python
# agtbox/harnesses/gemini.py
from agtbox.harnesses.base import Harness


class Gemini(Harness):
    name = "gemini"
    packages = ("@google/gemini-cli",)
    skills_dir = ".gemini/skills"
```

Launch it with `./bin/agtbox.py gemini` — its npm package installs on first run,
its config persists in the home (`~/.gemini`), the bundled skill is mounted in `~/.gemini/skills`, and `GEMINI_API_KEY` is
passed when you have it exported and listed in a config file's `env`.

See `claude.py` (skills dir), `opencode.py` (per-project databases and locks on network filesystems), `codex.py` (minimal), `pi.py` (minimal), and `bash.py` (degenerate: a system
binary, no packages or skill) for real examples.
