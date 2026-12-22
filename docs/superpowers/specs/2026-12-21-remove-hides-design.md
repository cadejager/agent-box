# Remove hides, simplify the mount planner

## Why

Agent Box should be easy to audit and test, with few loopholes. Hides are the
hardest part to reason about: a hide names a host object, is placed inside other
mounts wherever they show it, and complicates the override, missing-source and
"nothing inside a hide" rules. The owner doesn't trust them enough to justify
that.

Safety rests on simpler things instead:

- paths are resolved once, by `config`, and the user confirms the result;
- a launch refuses a configured host path that contains a symlink;
- a short block list refuses mounts that are almost certainly mistakes;
- a read-only mount is never also reachable through a read-write one.

## Goals and non-goals

- Goal: less code and fewer interacting rules in `mounts.py` and `configure.py`.
- Goal: close the read-only-inside-read-write loophole (below).
- Not in scope: OpenCode's database and lock, the installer, the sandbox
  plugins, network controls.
- Anti-goal: a smaller planner that silently mounts more than the user
  confirmed.

## Approaches considered

1. **Remove hides and blocks, add one fixed rule** protecting `~/.agent-box`.
   Least code, but `-r ~/.config` would then expose the `gh` token and browser
   profiles with only the preview as a warning.
2. **Remove hides, keep blocks (chosen).** Blocks are a separate yes/no check
   run before planning, so they add little complexity. Folders that mix
   credentials with ordinary files become blocks.
3. **Keep both and tidy up.** Leaves the interactions that make the planner hard
   to audit.

## Hides go

Removed: `mounts.hide` in all three config layers, `config -x`, hide placement
and its rules in the planner, `Mount.hidden`, the `hidden-dir`/`hidden-file`
placeholders, and the hide lines in the preview and mount tree.

A config that still has a `hide` key, even an empty one, is refused as an unknown
key, naming the file. There is no migration: the user deletes the key. Ignoring
it would silently expose what it used to hide. Leftover `~/.agent-box/hidden-*`
files are unused and left alone.

## Blocks stay

The semantics don't change:

- A blocked path, or any folder containing it, can't be a mount source, the
  project or the home. A path inside it is allowed when named, since that is
  taken as intentional. A trailing `/*` also refuses everything inside.
- Any layer can add blocks and none can remove them. They are checked by
  `config` and again at every launch, against the host path only.

`~` is already blocked, so the real home can never be mounted, by any layer.

The built-in list drops the two placeholder files and gains:

| Block | Holds, among ordinary files |
|---|---|
| `~/.config` | `gh`, `glab`, `gcloud`, browser profiles |
| `~/.local/share` (so `~/.local` too) | keyrings, KDE wallet, container storage |
| `~/Library`, `~/Library/Application Support` | macOS keychains, cookies, browser profiles |
| `~/snap` | Firefox and Chromium profiles |

`~/.ssh`, `~/.aws` and the like need no entry: only naming them exposes them.

**Matching.** Blocks and the overlap rule share one helper: is host path A at or
inside host path B? It resolves both, then compares A and each of its parents
with B, by name or with `os.path.samefile`. This replaces the macOS case and
Unicode folding, since the filesystem itself decides what is the same directory.
The name comparison covers paths that don't exist yet.

## Read-only inside read-write is refused

Today this is accepted, and it doesn't hold. With a read-write `tree` and a
read-only `tree/a/vendor`, an agent can't write to `vendor`, but it can rename
`a` to `b`. On the next launch the original files are writable at `b/vendor`
(tested in bwrap, 2026-12-21).

Rule: a host or project `ro` entry is refused when its **host** source is at or
inside the host source of any `rw` mount in the plan, including the project and
the Agent Box home. The error names both paths and where each came from.

- Only host paths count. A read-only mount shown inside the sandbox's `$HOME` is
  fine, because its source is elsewhere.
- Sources are fully resolved first: `config` writes real paths, and a launch
  refuses a symlinked source before planning.
- The rule runs on the mounts left after overrides. A project `ro` entry at the
  project's own path replaces the project mount, so a read-only project works.
- Read-write inside read-only stays allowed (a writable project in a read-only
  `~/src`).
- Agent Box's own read-only mounts (the skill, `/etc/passwd`) aren't checked.

Consequence: a host config with a read-only `/data/ref` stops a project at
`/data` from launching, because that project would make it writable.

## Planner order

`check_config` first refuses symlinks and blocked paths. Then `plan()`:

1. Refuse the same sandbox path twice in one layer.
2. Keep the highest layer for each sandbox path and record what it replaced.
   The replaced entries are gone from here on.
3. Check the remaining sources. Missing `rw`: error. Missing `ro`: warn and
   skip. Missing `optional` (the sandbox's own): skip silently. Agent Box's own
   storage may be missing, since the launch creates it.
4. Refuse read-only inside read-write.
5. Check mountpoints and list the ones to create (unchanged).
6. Sort parent before child.

Because step 2 comes first, skipping a missing `ro` can't bring back the
read-write mount it replaced. The three functions that prevent that today go.
Two results differ from today:

- A missing `ro` that replaces a lower mount is now a warning, not an error, and
  nothing is mounted for that entry. The sandbox may then lack something it
  needs (`/usr`, the project), but the replaced mount is never exposed. If a
  parent folder is mounted too, its own contents show at that path.
- A missing `rw` that a higher layer replaced is still ignored, as today.

## Other simplifications

- **One path walker.** `paths.walk` also does the no-symlink check on configured
  sources and the home; `first_symlink` goes. Symlink errors appear one at a
  time.
- **One config writer.** `core.replace_file` writes new and existing configs,
  still mode 0600 and swapped in whole; `config.write_new` goes. If two first
  `config` runs on one project race, the last one wins.
- **Host config.** `config` still creates `~/.agent-box/config.json` for the user
  to fill in, only when it is missing, and still says so in the preview.
- **`run_config`** is split into resolving the request, printing the preview and
  writing the files.
- **Install mounts** are planned from the home's and sandbox's own entries, by
  one helper shared by a launch and `update`.
- **Skill mountpoint.** Only the planner's create list makes it;
  `Home.prepare` no longer does.
- **Duplicate helpers** merge: `~` shortening and expansion, and error-list
  printing.

## Accepted limits

- The checks happen before the mount, so a sandbox already running on the same
  home or project could swap a path in between. Unchanged.
- The overlap rule covers one launch's mounts. Another project's config can
  still mount the same files read-write.
- Hardlinks, and one network filesystem mounted at two places, can show the same
  file under paths that don't match.
- Hand edits to a config aren't confirmed; only `config` asks. Blocks, symlinks
  and overlaps are still checked at launch.

## Docs and tests

- `README.md`: remove hides and `-x`; document the new blocks, the overlap rule
  and the missing-source rule.
- `skills/agent-box/SKILL.md`: remove the note about hidden paths.
- `TODO.md`: item 4 says hides cover the home's socket dirs; correct it.
- `CLAUDE.md`, revised last: the new design and its reasons, plus why the
  runtime has no dependencies. The launcher runs unsandboxed with the user's
  privileges, so a dependency would be trusted code and add supply-chain risk.
  Development-only tools such as ruff are fine.
- Tests for hides go. New tests cover: the rename loophole's layout refused; an
  overlap found through mapped paths; a read-only project; read-write inside
  read-only; `ro` inside the sandbox home with an outside source; each new block
  refusing the folder and allowing a named path inside it; a missing `ro` over a
  lower `rw` leaving neither mounted; a missing `rw` failing; a `hide` key
  refused.
- Ruff and the full suite pass, and one real bwrap launch confirms the rules.

## Rollout

One PR to `main`, landing before the microVM PR (#70), which then drops its hide
code.

## Left to the builder

Names, helper locations and exact error wording, within the existing style:
source comments say what the code does, and reasons go in `CLAUDE.md`.
