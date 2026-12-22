# C — Recover from an interrupted core install

Keep the existing one-stamp model and preserve the separation between
launch and update. A failed core refresh must cause the next launch to
retry core installation, even when the old harness binary still exists.

## Stamp lifetime

Inside the sandbox, in the AGT_DO_CORE branch, remove the previous stamp
with `rm -f -- "${AGT_STAMP:?}"` before the first tool can change the
installed tree. Abort if removal fails. The install may prepare its work
directory first. Preserve required Node failure and best-effort auxiliary
tools. Publish the stamp after core success, before installing npm packages.
Write the date to a sibling temporary file and rename it into place so a
failed write cannot leave an empty success marker. Keep harness-only runs
away from the stamp. A failed npm install after core success leaves the
core stamp intact.

This change provides retry on the next launch. It leaves concurrent
installers, atomic toolchain replacement, package repair and verification
of existing executables for separate work. Existing stamps remain valid.

## Shell source

Move the embedded script verbatim to `agtbox/install.sh` first. Read UTF-8
relative to `install.py`, retaining both release placeholders and the
existing indentation and architecture rendering. Pass the resulting script
to Bash in the install sandbox. There is no host shell execution, checkout
mount or new environment lookup. Keep the release table in Python.
Update repository layout references and file distribution instructions.

## Shared preparation

Keep `_launch` and `_update` independent. If it reduces duplication, extract
only the contiguous sequence that ensures the control directory, prepares
the selected home and applies the explicitly supplied plan's filesystem
operations. Leave context construction and sandbox preparation with the
caller. Never infer a plan from cwd or a missing harness.

| Behavior | Launch | Update |
| --- | --- | --- |
| Home | Required project setting | Explicit -H or host/built-in default |
| Config and env | All layers | Built-in and host only |
| Apply mountpoint operations | Run plan | Install plan |
| Skeleton and harness setup | Launch only | Neither |
| Packages | Missing selected harness as today | All discovered packages |

Both install calls use only home, tmp and sandbox mounts. Preserve block
checks before mutation and the launch-only chmod after skeleton copying.

## Acceptance

Check script extraction separately from stamp behavior and CLI cleanup.
Render x86_64 and aarch64, check substitutions and run `bash -n`. Render
from an unrelated cwd. With fake tools and disposable prefixes, preseed a
stamp, force required download failure, assert the stamp is gone and verify
the next launch requests core setup. Repeat with success, optional failure,
stamp removal failure, npm failure and harness-only mode. Use the existing
CLI stubs to verify update ignores even a broken project config, respects
-H, and never receives the project, extra mounts, skill or project env.
