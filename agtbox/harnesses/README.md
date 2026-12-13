# Harness plugins

A **harness** is one AI coding CLI that Agent Box can launch inside the sandbox
(e.g. `claude`, `opencode`, `codex`, plus `bash` as an audit shell). Each is a
small plugin: one file in this directory defining a subclass of `Harness`.

Plugins are **discovered at runtime** (`agtbox/discovery.py` scans this folder),
so adding one requires **no** edits to the CLI, argparse choices, or install
tables — drop the file and it appears in `--help` and as a launch target.

## How to add a harness

1. Create `agtbox/harnesses/<name>.py`. **The file name must equal the harness's
   `name`** (`claude.py` → `name = "claude"`); discovery and a test enforce this.
2. Define a class subclassing `Harness` (from `agtbox.harnesses.base`) and set the
   fields below.
3. Add a test to `test/test_harnesses.py` asserting its `bin`/`packages`/`binds`/env.
4. Run `python3 -m unittest discover -s test`.

That's it — no registry to update.

## Fields and properties

Subclass `agtbox.harnesses.base.Harness` and set what you need. Everything except
`name` has a sensible default, so a minimal harness is a few lines.

| Member | Kind | Default | Meaning |
|--------|------|---------|---------|
| `name` | class attr `str` | `""` (**required**) | The CLI name, the argparse choice, the discovery key. Must match the file name. |
| `packages` | class attr `tuple[str]` | `()` | **npm** package names, installed with `npm install -g` into the shared toolchain the first time this harness is launched. `()` if the harness ships no npm package (e.g. `bash`). |
| `obsolete_packages` | class attr `tuple[str]` | `()` | npm packages `npm uninstall -g`'d right before `packages` are installed — for a renamed package that ships the same binary (opencode: `opencode-ai` → `@opencode/cli`). |
| `default_args` | class attr `tuple[str]` | `()` | Args always passed to `bin`, **before** the user's args after `--` (opencode: `--standalone`). |
| `setup_args` | class attr `tuple[str]` | `()` | If set, `bin *setup_args` runs in the harness's normal sandbox (same binds/env) before every launch; a failure warns and the launch continues (opencode: `service set disabled true`). |
| `bin` | property `str` | `f"{core.AGENT_TOOLS}/bin/{name}"` | Path to the executable **inside the sandbox**. The default points at where `npm -g` installs binaries. Override only for a system binary (`bash` → `/usr/bin/bash`). |
| `binds` | property `list[core.Bind]` | `[]` | The harness's own config/state directories to persist across runs (see below). |
| `env_forward` | class attr `tuple[str]` | `()` | Env var **names** forwarded from the host **only when set** — API keys, base URLs, model overrides. An unset var is never passed (so it can't shadow mounted config). |
| `env_literal` | class attr `tuple[str]` | `()` | `"KEY=VALUE"` strings **always** set for this harness (feature flags, etc.). |
| `run(sandbox, ctx)` | method | setup, then exec | Launch the harness after sandbox/toolchain preparation. On a network filesystem, OpenCode uses a per-project database and lock, held across setup, credential seeding, `sandbox.wait(ctx)` (which forwards termination signals and returns the exit status) and the credential push-back. |

Use **tuples** (not lists) for `packages`/`obsolete_packages`/`default_args`/`setup_args`/`env_forward`/`env_literal` so the
shared class-level default can never be mutated in place and leak between harnesses.

### `binds` — persisting the harness's config

Each `Bind(source, dest, kind)` mounts a host directory onto the path the harness
expects inside the sandbox. The **source** lives under one of the four
persistent Agent Box bases (namespaced so nothing collides), and the **dest** is
wherever the tool looks:

- `core.AGENT_CONFIG` — config (`~/.config/agent-box`)
- `core.AGENT_TOOLS` — data / installed files (`~/.local/share/agent-box/<arch>`)
- `core.AGENT_STATE` — state (`~/.local/state/agent-box`)
- `core.AGENT_CACHE` — disposable cache (`~/.cache/agent-box`; use a per-arch
  subdir, `{core.AGENT_CACHE}/{core.ARCH}/<harness>`, when it holds native binaries)

`kind` (default `"dir"`):

- `"dir"` — bind the directory (created on the host if absent).
- `"file"` — bind a single file, seeded with `{}` if absent or empty (for tools that
  demand a valid-JSON file, e.g. `~/.claude.json`).
- `"ro"` — bind an **existing** path read-only (e.g. the bundled skill via
  `core.skill_bind`). Never created: if the source is missing the launcher exits
  with a clear error.
- `"seed"` — **not mounted**; an empty file created inside an already-bound dir,
  for tools that write via temp-file-and-rename and can't have the target itself
  be a mountpoint (this is how the shared git config is handled).

You do **not** declare git/gh/glab/ssh here — those are shared infrastructure
that `core.SHARED_BINDS` provides to every harness automatically.

If the harness supports skills, also add `core.skill_bind(<its skills dir>)`
(e.g. `~/.claude/skills`, `~/.agents/skills`). It mounts the bundled
`skills/agent-box` read-only *inside* that dir, beside the user's own skills.
`bash` deliberately has none.

**Nested binds go after their parent.** A bind whose dest is *inside* another
of the harness's binds must come later in the list, or the parent mount hides it.
Use this to split per-arch native code out of an otherwise shared config dir:
`pi.py` binds `~/.pi` from `AGENT_CONFIG`, then mounts `~/.pi/agent/{bin,tmp}`
from `{core.AGENT_CACHE}/{core.ARCH}/pi` and `~/.pi/agent/{npm,git}` from
`{core.AGENT_TOOLS}/pi` on top of it.

## Worked example

A hypothetical `gemini` harness (npm package `@google/gemini-cli`, config in
`~/.gemini`, forwards a `GEMINI_API_KEY`):

```python
# agtbox/harnesses/gemini.py
from agtbox import core
from agtbox.harnesses.base import Harness


class Gemini(Harness):
    name = "gemini"
    packages = ("@google/gemini-cli",)
    env_forward = ("GEMINI_API_KEY",)

    @property
    def binds(self):
        return [core.Bind(f"{core.AGENT_CONFIG}/gemini", f"{core.HOME}/.gemini")]
```

Launch it with `./bin/agtbox.py gemini` — its npm package installs on first run,
its config persists under `~/.config/agent-box/gemini`, and `GEMINI_API_KEY` is
forwarded when you have it exported.

See `claude.py` (dir + JSON-file binds, several forwards), `opencode.py` (shared
data/state/config/cache, and per-project databases and locks on network filesystems), `codex.py` (minimal), `pi.py` (per-arch binds nested inside its config bind, no env forwards — it signs in with its own `/login`), and `bash.py` (degenerate: a system
binary, no packages/binds/env) for real examples.
