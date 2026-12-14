# Env vars in the config layers — Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Let the host and project config files choose which env vars reach the sandbox (`"env": ["NAME", "NAME=VALUE"]`), and stop hard-coding harness-specific vars.

**Architecture:** `config.parse` reads and validates an `env` list into `ConfigFile.env`. `core.resolve_env` merges, by name, generic pass list < harness `env` < built-in < host < project (highest entry wins), then resolves bare names against the host env. `cli.main` passes the loaded files in; the install keeps calling `resolve_env([])` and never sees config env.

**Tech Stack:** Python 3.9+ stdlib, `unittest`, ruff (CI).

**Spec:** `docs/superpowers/specs/2026-12-13-env-config-design.md`

## Global Constraints

- Entry format everywhere (config and harness attr): `"NAME"` = pass when set on the host (non-empty), `"NAME=VALUE"` = always set (`"NAME="` = set empty). Name = text before the first `=`, matching `[A-Za-z_][A-Za-z0-9_]*`.
- Harness attr `env` (tuple of entries, default `()`); generic constant `ENV_PASS_GENERIC`. No `env_forward`/`env_literal`/`ENV_FORWARD`/`ENV_LITERAL` left in code or docs (outside `docs/superpowers/`).
- Protected (config error): `HOME`, `PATH`, `PIP_BREAK_SYSTEM_PACKAGES`, `OPENCODE_DB`, `TZ`.
- A name twice in one file is an error. Config errors are `SystemExit("Error: <file>: ...")`.
- Claude's and codex's env lists end up empty; built-in `config.json` gets `"env": []`.
- Python 3.9 compatible; `ruff check .` clean.

## Review Focus

- A host bare `X` when X is unset on the host, over a lower layer's `X=1`: the higher entry wins, so X is absent. Pinned in Task 2.
- `"X="`: passed as an empty value. Pinned in Task 2.
- An existing host/project file without an `env` key keeps working (parses to empty). Pinned in Task 1.
- A non-string entry, `"=x"`, `"1A"`, a protected name, or a duplicate name: error naming the file. Pinned in Task 1.
- The install env never includes config env (no API keys in the install). Pinned in Task 2.

---

### Task 1: Parse and validate the `env` list

**Files:**
- Modify: `agtbox/config.py`, `agtbox/core.py` (add `ENV_PROTECTED`, `ENV_NAME` regex), `config.json`
- Test: `test/test_config.py`

**Interfaces:**
- Produces: `ConfigFile.env: list[str]` (default `[]`, entries kept verbatim); `SKELETON["env"] == []`; `core.ENV_PROTECTED` frozenset.

- [ ] **Step 1: Write failing tests** in `test/test_config.py`:
  - `test_skeleton_shape`: `SKELETON == {"home": "", "block": [], "mounts": {...}, "env": []}`.
  - `test_skeleton_round_trips_to_empty`: also `c.env == []`.
  - `test_env_parsed`: `parse('{"env":["A_1","B=x=y","C="]}', "f", "/h").env == ["A_1", "B=x=y", "C="]`.
  - `test_no_env_key_is_empty`: `parse('{}', ...).env == []`.
  - Extend `test_errors_name_the_file` with: `'{"env":{}}'`, `'{"env":"A"}'`, `'{"env":[1]}'`, `'{"env":["=x"]}'`, `'{"env":["1A"]}'`, `'{"env":["A-B"]}'`, `'{"env":["HOME"]}'`, `'{"env":["PATH=/x"]}'`, `'{"env":["A","A=1"]}'`.
  - `test_builtin_config_env_empty`: `load(BUILTIN_PATH, "/h", create=False).env == []`.
- [ ] **Step 2:** `python3 -m unittest test.test_config` — expect FAIL.
- [ ] **Step 3: Implement.** `TOP_KEYS` gains `"env"`; `_env(value, path)` checks list of strings, name regex, protected, duplicates; `config.json` gets `"env": []`.
- [ ] **Step 4:** `python3 -m unittest test.test_config` — PASS.
- [ ] **Step 5:** Commit `feat(config): env list of NAME and NAME=VALUE entries`.

### Task 2: Merge config env into the sandbox env; one harness `env` attr

**Files:**
- Modify: `agtbox/core.py`, `agtbox/cli.py`, `agtbox/install.py`, `agtbox/harnesses/base.py`, `claude.py`, `codex.py`, `pi.py` (comment)
- Test: `test/test_core.py`, `test/test_harnesses.py`, `test/test_opencode.py`, `test/test_install.py`, any CLI test asserting env

**Interfaces:**
- Consumes: `ConfigFile.env` (Task 1).
- Produces: `core.resolve_env(harness_env, files=()) -> list[tuple[str, str]]` — `harness_env` a sequence of entries, `files` `ConfigFile`s lowest first. `Harness.env = ()`.

- [ ] **Step 1: Write failing tests** in `test/test_core.py` `ResolveEnv` (`mock.patch.dict(os.environ, ...)`; `ConfigFile(path="h", env=[...])`):
  - `test_harness_pass_only_when_set` (existing test, `resolve_env(["ANTHROPIC_API_KEY", "X=1"])`).
  - `test_config_entries`: host `["X=1"]`, project `["Y"]` with `Y=v` → both present.
  - `test_higher_layer_wins`: host `["X=1"]` + project `["X=2"]` → `"2"`; host `["X=1"]` + project `["X"]` with X unset → absent.
  - `test_config_overrides_generic`: project `["LANG=C"]` with host `LANG=en_US.UTF-8` → `"C"`.
  - `test_empty_value_set`: `["X="]` → `pairs["X"] == ""`; value with `=` kept (`"X=a=b"` → `"a=b"`).
  - `test_agent_env_first_no_dupes`: first pairs equal `AGENT_ENV` in order; names unique.
  - `test_harnesses.py`: every harness `env == ()`; no `env_forward`/`env_literal` attrs.
  - `test_install.py`: with `ANTHROPIC_API_KEY` set on the host, `install_env` lacks it.
- [ ] **Step 2:** `python3 -m unittest discover -s test` — expect FAIL.
- [ ] **Step 3: Implement.** Rename everywhere (`grep -rn "env_forward\|env_literal\|ENV_FORWARD\|ENV_LITERAL" agtbox test`). `resolve_env`: a dict name → entry, filled from `ENV_PASS_GENERIC`, `harness_env`, then each file's `env` (later overwrites); emit `AGENT_ENV` pairs, then per entry: `NAME=V` → `(NAME, V)`, bare → only if `os.environ.get(NAME)`. `cli.main`: `core.resolve_env(harness.env, files)`. `install_env`: `resolve_env([])`. Delete claude's and codex's env lines; update pi's comment.
- [ ] **Step 4:** `python3 -m unittest discover -s test` and `ruff check .` — PASS.
- [ ] **Step 5:** Commit `feat: env from the config layers; one harness env list, none built in`.

### Task 3: Docs

**Files:**
- Modify: `README.md`, `CLAUDE.md`, `agtbox/harnesses/README.md`, `skills/agent-box/SKILL.md` (only if it mentions env forwarding)

- [ ] **Step 1:** README: document `env` in the config section (entry format, layering, protected names, install doesn't see it); "Moving from before": nothing harness-specific is passed any more, with a host-config snippet:
  ```json
  "env": ["ANTHROPIC_BASE_URL", "ANTHROPIC_AUTH_TOKEN", "ANTHROPIC_API_KEY",
          "ANTHROPIC_DEFAULT_SONNET_MODEL", "OPENAI_BASE_URL", "OPENAI_API_KEY",
          "CODEX_API_KEY", "CLAUDE_CODE_DISABLE_EXPERIMENTAL_BETAS=1"]
  ```
  Local-models section: add those names to `env`. Fix the line saying harness plugins supply their environment.
- [ ] **Step 2:** CLAUDE.md: rewrite **Env union** (generic pass list < harness `env` < config layers, highest wins; protected names; install uses `resolve_env([])`), the config shape line, "Adding a harness", "Pointing agents at local models".
- [ ] **Step 3:** `agtbox/harnesses/README.md`: one `env` row and the example; prefer config for user-specific vars.
- [ ] **Step 4:** `grep -rn "env_forward\|env_literal\|ENV_FORWARD\|ENV_LITERAL" README.md CLAUDE.md agtbox skills test` is empty; suite + `ruff check .` pass.
- [ ] **Step 5:** Commit `docs: env in the config layers`.
