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
3. Add a test to `test/test_harnesses.py` asserting its `bin`/`packages`/`skills_dir`/`per_arch_paths`/env.
4. Run `python3 -m unittest discover -s test`.

That's it — no registry to update.

## Fields and properties

Subclass `agtbox.harnesses.base.Harness` and set what you need. Everything except
`name` has a sensible default, so a minimal harness is a few lines.

| Member | Kind | Default | Meaning |
|--------|------|---------|---------|
| `name` | class attr `str` | `""` (**required**) | The CLI name, the argparse choice, the discovery key. Must match the file name. |
| `packages` | class attr `tuple[str]` | `()` | **npm** package names, installed with `npm install -g` into the home's toolchain (`~/.local`) the first time this harness is launched. `()` if the harness ships no npm package (e.g. `bash`). |
| `obsolete_packages` | class attr `tuple[str]` | `()` | npm packages `npm uninstall -g`'d right before `packages` are installed — for a renamed package that ships the same binary (opencode: `opencode-ai` → `@opencode/cli`). |
| `default_args` | class attr `tuple[str]` | `()` | Args always passed to `bin`, **before** the user's args after `--` (opencode: `--standalone`). |
| `setup_args` | class attr `tuple[str]` | `()` | If set, `bin *setup_args` runs in the harness's normal sandbox (same binds/env) before every launch; a failure warns and the launch continues (opencode: `service set disabled true`). |
| `skills_dir` | class attr `str` | `""` | Home-relative dir the bundled `agent-box` skill is mounted into, read-only, at `<home>/<skills_dir>/agent-box`, for this harness only (claude `.claude/skills`; codex, opencode, pi `.agents/skills`). `""` = no skill (`bash`). |
| `per_arch_paths` | class attr `tuple[str]` | `()` | Home-relative paths that hold CPU-specific files (native binaries, addons), beyond the global ones in `core.PER_ARCH_PATHS`. Each is stored as `<path>_<arch>` in the home and mounted over `<path>` (pi: `.pi/agent/{npm,git,bin,tmp}`). |
| `bin` | property `str` | `f"{core.HOME}/.local/bin/{name}"` | Path to the executable **inside the sandbox**. The default points at where `npm -g` installs binaries (npm's default prefix is `~/.local`). Override only for a system binary (`bash` → `/usr/bin/bash`). |
| `env_forward` | class attr `tuple[str]` | `()` | Env var **names** forwarded from the host **only when set** — API keys, base URLs, model overrides. An unset var is never passed (so it can't shadow mounted config). |
| `env_literal` | class attr `tuple[str]` | `()` | `"KEY=VALUE"` strings **always** set for this harness (feature flags, etc.). |
| `run(sandbox, ctx)` | method | setup, then exec | Launch the harness after sandbox/toolchain preparation. On a network filesystem, OpenCode uses a per-project database and lock, held across setup, credential seeding, `sandbox.wait(ctx)` (which forwards termination signals and returns the exit status) and the credential push-back. |

Use **tuples** (not lists) for `packages`/`obsolete_packages`/`default_args`/`setup_args`/`env_forward`/`env_literal`/`per_arch_paths` so the
shared class-level default can never be mutated in place and leak between harnesses.

### Config lives in the home

There is no `binds`. Every harness runs with one persistent **Agent Box home**
mounted as `$HOME`, so its config, logins and data simply live at the paths the
tool already uses (`~/.gemini`, `~/.config/<tool>`, …) and persist with no
declaration. All harnesses share that home and can read each other's config; a
harness that needs separation is run with a different `--home`. Only two things
need declaring:

- `skills_dir` — see the table; the launcher mounts the skill, the harness file
  builds no mount.
- `per_arch_paths` — only for CPU-specific files outside the global list
  (`.local/bin`, `.local/lib`, `.local/include`, `.local/share/uv`, `.cache`),
  so one home can serve x86_64 and aarch64 machines. Config and data are
  arch-independent and need nothing.

## Worked example

A hypothetical `gemini` harness (npm package `@google/gemini-cli`, config in
`~/.gemini`, forwards a `GEMINI_API_KEY`):

```python
# agtbox/harnesses/gemini.py
from agtbox.harnesses.base import Harness


class Gemini(Harness):
    name = "gemini"
    packages = ("@google/gemini-cli",)
    env_forward = ("GEMINI_API_KEY",)
    skills_dir = ".gemini/skills"
```

Launch it with `./bin/agtbox.py gemini` — its npm package installs on first run,
its config persists in the home (`~/.gemini`), the bundled skill is mounted in `~/.gemini/skills`, and `GEMINI_API_KEY` is
forwarded when you have it exported.

See `claude.py` (skills dir, several forwards), `opencode.py` (per-project databases and locks on network filesystems), `codex.py` (minimal), `pi.py` (`per_arch_paths`, no env forwards — it signs in with its own `/login`), and `bash.py` (degenerate: a system
binary, no packages/skill/env) for real examples.
