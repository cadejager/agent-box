# Mapped mounts

## Why

The `symlink-mounts` branch makes launches follow symlinks safely: every launch
works out where each link points and whom to trust. It adds about 1,900 lines
(about 600 of code) for one feature. This design replaces it with something
smaller. Symlinks are resolved **once**, when the user configures a mount, and
the user confirms the result. A launch only checks that nothing has changed
since: every host path it is about to use must contain no symlinks. Paths that
don't match are refused, not repaired.

Configuration also moves out of the launch, so `create`/`add` can print
warnings and ask for confirmation in a plain terminal. Today those warnings are
printed and then hidden when a full-screen TUI starts.

This is a breaking change. Agent Box is in beta and has no other users, so
there is no migration. Old configs are refused with a message that says how to
recreate them.

## Command line

```
agtbox.py -h
agtbox.py <harness> [-h] [-s SANDBOX] [-p DIR] [-- HARNESS_ARGS...]
agtbox.py update    [-h] [-s SANDBOX] [-H HOME]
agtbox.py build     [-h] [-s SANDBOX]
agtbox.py show      [-h] [-s SANDBOX] [-p DIR]
agtbox.py create    [-h] [-p DIR] [-H HOME] [-w PATH]... [-r PATH]... [-x PATH]... [-y]
agtbox.py add       [-h] [-p DIR] [-H HOME] [-w PATH]... [-r PATH]... [-x PATH]... [-y]
```

- argparse subparsers: one per command and one per discovered harness, with a
  shared parent parser for `-s` and `-p`. The command or harness comes first and
  its flags come after it. Each subcommand gets its own `-h`. Harness names and
  command names share one namespace, and a test keeps them distinct.
- Harness args still go after `--`, passed verbatim. `agtbox.py claude` needs no
  `--`.
- `update` replaces `-u`. It refreshes the core toolchain and the packages of
  every harness in one home, and works in any directory: it reads no project
  config. The home is `realpath(-H HOME)`, else the resolved default (the host
  config's `home`, else the built-in one), resolved the same way as for
  `create`. It prints the home it is about to update.
- `build` replaces `-b`. It runs `sandbox.rebuild()` and does nothing for
  sandboxes without an image.
- `show` replaces `--print-mounts`. It prints the current configuration for `-p`
  (see "show" below) and changes nothing. In a directory with no project config
  it prints `<dir> is not configured for Agent Box` and exits 1, so scripts can
  tell the two cases apart.
- `create` writes a new project config. It fails if one already exists.
- `add` adds to an existing project config. It fails if there is none.
- `-p DIR` (`--project`; replaces `-a`, since the docs and messages already
  call it the project) defaults to the current directory. `os.getcwd()` is used as-is,
  already resolved. `$PWD` is never read.
- The old top-level `-a`/`-w`/`-r`/`-x`/`-H`/`-b`/`-u`/`--print-mounts` are removed.
  Mounts can no longer be added just for one launch.

## Resolved project path

The project is identified by `realpath(-p DIR)` everywhere. It keys the config
file (`~/.agent-box/config/<path_id>.json`, unchanged), the project mount and
OpenCode's per-project database. Inside the sandbox the project is mounted at
its **resolved** path, so the harness always sees one stable path. Claude Code's
per-directory sessions, for example, don't split between two symlinked names
for the same directory.

When you launch, `cwd` is resolved and must have a project config. If a symlink
somewhere sends you into a directory nobody configured, the launch stops:

```
Error: no Agent Box config for /gpfs/you/proj.
Run `agtbox.py create` there to set one up.
```

## Config format

There are three layers as today: built-in (`config.json` in the repo), host
(`~/.agent-box/config.json`) and project. All three share one shape. Every
`rw`/`ro` entry is a mapping:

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

- `dst` is the path inside the sandbox: absolute, or `~/…` for the sandbox
  `$HOME`.
- `src` is the host path. In host and project configs it must be absolute, and
  launch refuses it if any component is a symlink (see "Launch checks").
- A plain mount is just one with `dst == src`. There is no special form for it.
  One shape gives one code path.
- `hide` lists host paths. In host and project configs they must be absolute and
  are checked like `src`. The built-in config keeps its `~/…` hides, and those
  alone are resolved with `realpath` at launch. The built-in file can't know the
  user's resolved paths, and resolving a hide can only change what gets covered,
  never expose anything.
- `home` sets the home base. A launch reads it **only** from the project config,
  which `create` always fills in with a resolved path (`realpath` of `-H`, else
  of the host or built-in default). The host and built-in `home` values are
  defaults for `create` and `update` and nothing else, so a default like `~/.agent-box/home`
  under a symlinked `~` never reaches a launch unresolved.
- `block` and `env` are unchanged.
- Parse errors name the file, as today. An old-style string entry in `rw`/`ro`
  gets a specific message: entries are now `{"dst", "src"}`, recreate with
  `create`/`add`.

## create and add

1. Resolve every requested path. `-w PATH`/`-r PATH` give `dst =
   abspath(PATH)`, written as `~/…` when it is under `$HOME`, and `src =
   realpath(PATH)`. `-x PATH` gives `realpath(PATH)`. `-H HOME` gives
   `realpath(HOME)`. `create` with no `-H` records the resolved default home.
2. Validate everything before writing anything:
   - `src` exists and is a directory or file. For a mapped entry, dst ≠ src.
   - The block list allows both `src` and `dst`. Today blocks check only the
     source, which was enough while dst always equalled src.
   - `dst` is not equal to, and doesn't contain, a built-in or sandbox mount
     (`/`, `/usr`, `/etc`, `/dev`, `/proc`, `/tmp`, `$HOME`, …). A mount inside
     one is fine (e.g. `~/data`).
   - Under `add`, `dst` is not already in the project config. There is no
     replace or remove command: edit the file for that.
   - The whole resulting config, with all three layers, plans without error.
     This is the same `plan()` that launch runs.
3. Print the preview: each added entry as `dst → src`, marked `(through a
   symlink)` when the two differ, plus any change to `home`. Show every override
   it introduces (see "show"), every warning, and whether the host config
   skeleton is about to be written.
4. Ask `Apply these changes? [y/N]`. With no TTY on stdin and no `-y`, exit 1
   without asking.
5. With `-y`, skip the prompt but still print the full preview, followed by a
   prominent stderr warning:
   `WARNING: -y: applying the changes above without confirmation.`
6. Write. The host config skeleton is written if it is missing. `create` writes
   the project config with an exclusive create (`os.link` from a temp file, as
   `_write_skeleton` does today), so a concurrent `create` loses cleanly. `add`
   writes with `core.replace_file` (temp file + `os.replace`). Files are mode
   0600.
7. Print the new configuration, the same output as `show`.

## show

`show` prints:

- the config files in use (built-in, host, project) and the project path;
- the home base (and `<arch>` dir);
- the planned mount tree as today, where **every line names its layer**
  (`built-in`, `sandbox`, `host`, `project`, `project dir`, `skill`) and
  **every override is flagged** with what it replaced:
  `~/.ssh  rw  /gpfs/you/keys  project  [overrides built-in hide]`;
- the resolved env names (values omitted);
- any warnings.

The override marks exist for security. A higher layer can quietly replace a
mount or hide from a lower one, through a project config or a hand edit, and
the marks make that visible. They appear in the `create`/`add` preview too.
Refusing overrides of built-in hides outright is left for later.

## Launch checks

Launch never resolves user-configured paths. It checks that they still match
what was confirmed, and refuses otherwise. In order:

1. `project_dir = realpath(-p)`. The project config must exist.
2. Load and validate all three layers (shape errors exit 1).
3. Blocks: the project dir, the home base, and every host/project `src` and
   `dst`. These are the same checks as `create`, run again because configs can
   be hand-edited.
4. **No-symlink walk** (`lstat` every component from `/`; refuse a symlink): the
   home base (the components that exist; missing ones are created by
   `Home.prepare` as today), every host/project mount `src`, and every
   host/project hide that exists. This walk runs only on paths someone could
   change. Built-in and sandbox system binds (`/lib -> usr/lib`, the
   `resolv.conf` realpath bind, `/var/lib/ca-certificates`) are fixed and not
   walked. The error says what to do:
   `Error: /home/you/data is a symlink (in src of ~/data, project config). Recreate the entry with agtbox.py add.`
5. `plan()` (below).
6. Then the launch continues as today: home prepare, skeleton copy, install,
   harness.

Launch writes no config files. Only `create`/`add` do.

## Planner changes (`mounts.plan`)

- **Layers**: `BUILTIN < SANDBOX < HOST < PROJECT_DIR < PROJECT < SKILL`. The
  `USER` layer goes with the launch-time flags.
- **Hides by host path.** A hide names a host object. It is placed wherever that
  object is visible: for each bind whose `src` is at or above the hide, the
  placeholder goes at `bind.dst + relpath(hide, bind.src)`. A hide that is
  missing on the host, or not visible through any bind, is skipped silently. A
  higher-layer bind at the placement's `dst` overrides it, and `show` marks the
  override. This replaces `_nearest`/`_shows_host`. It is also the right rule
  for mapped mounts, where the same host object can appear under a different
  name.
- **Mountpoints inside writable trees.** For every mount, find the nearest bind
  above its `dst` (as `_missing_mountpoints` does). If that bind is `rw` (the
  home, `/tmp`, the project, any `rw` mount), walk the host mountpoint
  `parent.src/relpath(dst, parent.dst)` with the `ensure_home_dir` rule: refuse
  any existing component that is a symlink or not a directory. The agent can
  write there and could plant a link between launches, and bwrap follows links
  when it creates a mountpoint. This generalizes today's home-only walk.
  Missing components:
  - Inside Agent Box's own storage (the home, its `/tmp` dir): created on the
    host during the walk, for any layer. This is where mapped `dst`s such as
    `~/data` land. Main leaves these to the sandbox; creating them during the
    walk means the walk has checked every component. They are dirs in the
    Agent Box home and `/tmp` dir, never in the host's real home or `/tmp`.
  - Inside a user's host bind (the project, a `rw` mount): created for
    `BUILTIN`/`SKILL` entries only, refused for anything else. Unchanged from
    main.

  Mountpoints under a `ro` parent bind are handled as on main, with no walk:
  the agent can't change them.
- Unchanged: same `dst` twice in one layer is an error; the highest layer wins
  per `dst`; nothing inside an applied hide; a missing `rw` src is an error,
  while a missing `ro` src warns and is skipped (host configs on a shared home
  list machine-specific dirs such as `/cpe`, which exist on only some nodes);
  sort parent before child.

## What goes

- Launch-time `-w`/`-r`/`-x`/`-H` and the `USER` layer.
- `config.resolve_home`'s pass over the layers; launch reads only
  `project.home`.
- Skeleton creation during a launch (`load_layers(create=True)`).
- The nearest-entry hide logic, the `-x`-specific hide warnings and errors, and
  `realpath` of config paths at launch (except built-in hides).
- The whole `symlink-mounts` branch, which is not merged.

## Residuals (accepted)

- Time of check vs. time of use: a sandbox already running on the same home or
  project could swap a component between the walk and the mount. This is
  unchanged from today; fd-based binds would close it.
- A hidden path inside a `rw` bind can be renamed by the agent, for example by
  renaming its parent directory, so it shows up somewhere else at the next
  launch. The no-symlink walk on hides catches a symlink swap but not a rename.
  This exists today too.
- Warnings that remain at launch (a missing `ro` src) can still be hidden by a
  TUI. Everything else that used to warn now happens in `create`/`add`.

## Docs and tests

- `README.md`, `CLAUDE.md` and `skills/agent-box/SKILL.md` updated for the new
  commands and config shape.
- Unit tests: config parsing (mapping entries, absolute `src`, old-format
  message), `create`/`add` resolution and validation, the preview and `-y`
  warning, the no-symlink walk, hide placement through mapped binds, writable-
  tree mountpoint walks, `dst` checks against blocks and system mounts, override
  marks in `show`.
- Stub-sandbox integration tests: launch with no config fails; launch after
  `create` succeeds; a symlink planted in a `src`, the home path or a mountpoint
  inside the home is refused.
- Removed: tests for launch-time `-w`/`-r`/`-x`/`-H`/`-u`/`-b`/`--print-mounts`.

## Decided after review

- `update` takes `-H` and needs no project config, so it works anywhere.
- `show` in an unconfigured directory says so and exits 1.
- `-a` is renamed `-p`/`--project`.
