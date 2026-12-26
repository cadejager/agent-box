# Device Forwarding Implementation Plan

**Goal:** pass the devices listed in the config to the sandbox's own device option.

**Spec:** `docs/superpowers/specs/2026-12-25-device-forwarding-design.md` (approved 2026-12-26).
Built in one session, test first; standard library only.

## Review focus

- An older config without `devices` still works.
- A relative entry (`.`, `..`) is a folder to bubblewrap, so the block list must see it too.
- `config -d` with a device already in the project file changes nothing.
- The toolchain install and `update` get no devices.

## Tasks

- [x] **1. Config.** `config.SKELETON["devices"] = []`; `ConfigFile.devices: list[str]`,
  validated by `_devices(value, path)` (non-empty strings, no null byte).
  `configure.devices(files) -> list[str]`: all layers, first mention kept.
  `check_config` adds `os.path.abspath(entry)` of every entry to the block requests.
  Tests: `test_config.py`, `test_configure.py`.
- [x] **2. The `config` command.** `-d DEVICE` (`ns.devices`), `Change.devices` (only the
  new ones), a `device  X` line in the preview and `devices:` in the report.
  Tests: `test_cli.py`, `test_agtbox.py`.
- [x] **3. Sandboxes.** `RunContext.devices: list`, set by `_launch` only.
  `Bwrap.build_run_argv`: `--dev-bind X X` after the mounts. `Podman.build_run_argv`:
  `--device X`, and `--group-add keep-groups` when there is any.
  Tests: `test_sandboxes.py`, `test_agtbox.py`.
- [x] **4. Docs.** README, CLAUDE.md, TODO.md item 3 removed.
- [x] **5. Check.** Full suite, ruff, both smoke tests, `vulkaninfo` through a real launch.
