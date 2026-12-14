# Env vars in the config layers — Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Let the host and project config files choose which env vars reach the sandbox (`"env": {"pass": [...], "set": {...}}`), and stop hard-coding harness-specific vars.

**Architecture:** `config.parse` reads and validates an `env` section into `ConfigFile.env_pass`/`env_set`. `core.resolve_env` merges, by name, generic pass list < harness `env_pass`/`env_set` < built-in < host < project (highest entry wins), then resolves `pass` against the host env. `cli.main` passes the loaded files in; the install keeps calling `resolve_env([], [])` and never sees config env.

**Tech Stack:** Python 3.9+ stdlib, `unittest`, ruff (CI).

**Spec:** `docs/superpowers/specs/2026-12-13-env-config-design.md`

## Global Constraints

- Terms: config keys `pass` / `set`; harness attrs `env_pass` (tuple of names) / `env_set` (tuple of `"KEY=VALUE"`); generic constant `ENV_PASS_GENERIC`. No `forward`/`literal` left in code or docs (outside `docs/superpowers/`).
- Names match `[A-Za-z_][A-Za-z0-9_]*`; `set` values are strings.
- Protected (config error): `HOME`, `PATH`, `PIP_BREAK_SYSTEM_PACKAGES`, `OPENCODE_DB`, `TZ`.
- Config errors are `SystemExit("Error: <file>: ...")`, like the rest of `config.parse`.
- Claude's and codex's env lists end up empty; built-in `config.json` gets `"env": {"pass": [], "set": {}}`.
- Python 3.9 compatible; run `ruff check .` clean.

## Review Focus

- A host `pass` of a var that is unset on the host while a lower layer `set`s it: the higher entry wins, so the var is absent. Pinned in Task 2.
- `set` with an empty-string value: passed as `NAME=` (set wins even when empty). Pinned in Task 2.
- An existing host/project file without an `env` key keeps working (parses to empty). Pinned in Task 1.
- A `set` value that isn't a string (`{"X": 1}`) or a name with `=` / leading digit: error naming the file. Pinned in Task 1.
- The install env never includes config env (no API keys in the install). Pinned in Task 2.

---

### Task 1: Parse and validate the `env` section

**Files:**
- Modify: `agtbox/config.py`, `agtbox/core.py` (add `ENV_PROTECTED`), `config.json`
- Test: `test/test_config.py`

**Interfaces:**
- Produces: `ConfigFile.env_pass: list[str]` (default `[]`), `ConfigFile.env_set: dict[str, str]` (default `{}`); `SKELETON["env"] == {"pass": [], "set": {}}`; `core.ENV_PROTECTED` frozenset.

- [ ] **Step 1: Write failing tests** in `test/test_config.py`:
  - `test_skeleton_shape`: expect `{"home": "", "block": [], "mounts": {...}, "env": {"pass": [], "set": {}}}`.
  - `test_skeleton_round_trips_to_empty`: also `(c.env_pass, c.env_set) == ([], {})`.
  - `test_env_parsed`: `parse('{"env":{"pass":["A_1"],"set":{"B":"x","C":""}}}', "f", "/h")` → `env_pass == ["A_1"]`, `env_set == {"B": "x", "C": ""}`.
  - `test_no_env_key_is_empty`: `parse('{}', ...)` → `([], {})`.
  - Extend `test_errors_name_the_file` with: `'{"env":[]}'`, `'{"env":{"unset":[]}}'`, `'{"env":{"pass":"A"}}'`, `'{"env":{"pass":[1]}}'`, `'{"env":{"set":[]}}'`, `'{"env":{"set":{"A":1}}}'`, `'{"env":{"pass":["A=B"]}}'`, `'{"env":{"pass":["1A"]}}'`, `'{"env":{"set":{"":"x"}}}'`, `'{"env":{"pass":["HOME"]}}'`, `'{"env":{"set":{"PATH":"/x"}}}'`, `'{"env":{"pass":["A"],"set":{"A":"1"}}}'`.
  - `test_builtin_config_env_empty`: `load(BUILTIN_PATH, "/h", create=False)` → `([], {})`.
- [ ] **Step 2:** `python3 -m unittest test.test_config` — expect FAIL.
- [ ] **Step 3: Implement.** `TOP_KEYS` gains `"env"`; `ENV_KEYS = ("pass", "set")`; a helper `_env(data, path)` validates shape, names (`re.fullmatch`), protected names (message names the var and says Agent Box sets it), and pass/set overlap; `config.json` gets the empty `env` section.
- [ ] **Step 4:** `python3 -m unittest test.test_config` — PASS.
- [ ] **Step 5:** Commit `feat(config): env section with pass and set`.

### Task 2: Merge config env into the sandbox env; rename to pass/set; empty the harness lists

**Files:**
- Modify: `agtbox/core.py`, `agtbox/cli.py`, `agtbox/install.py` (docstring only), `agtbox/harnesses/base.py`, `claude.py`, `codex.py`, `pi.py` (comment)
- Test: `test/test_core.py`, `test/test_harnesses.py`, `test/test_opencode.py`, `test/test_install.py`, and the CLI integration test that asserts env (grep `ANTHROPIC`/`CLAUDE_CODE` in `test/`)

**Interfaces:**
- Consumes: `ConfigFile.env_pass` / `env_set` (Task 1).
- Produces: `core.resolve_env(env_pass, env_set, files=()) -> list[tuple[str, str]]` — `env_pass` names, `env_set` `"K=V"` strings, `files` an iterable of `ConfigFile` lowest first. `Harness.env_pass = ()`, `Harness.env_set = ()`. `ENV_FORWARD_GENERIC`/`ENV_LITERAL_GENERIC` replaced by `ENV_PASS_GENERIC` (same names; the empty literal list is dropped).

- [ ] **Step 1: Write failing tests** in `test/test_core.py` `ResolveEnv` (use `mock.patch.dict(os.environ, ...)`; build `ConfigFile(path="h", env_pass=[...], env_set={...})`):
  - `test_harness_pass_only_when_set` (existing test, renamed args).
  - `test_config_set_and_pass`: host `set {"X": "1"}`, project `pass ["Y"]` with `Y=v` in env → both present.
  - `test_higher_layer_wins`: host `set {"X": "1"}`, project `set {"X": "2"}` → `"2"`; host `set {"X": "1"}`, project `pass ["X"]` with X unset → `X` absent.
  - `test_config_overrides_generic`: project `set {"LANG": "C"}` with host `LANG=en_US.UTF-8` → `"C"`.
  - `test_empty_set_value_passed`: `set {"X": ""}` → `pairs["X"] == ""`.
  - `test_agent_env_first`: first pairs are `AGENT_ENV` in order; no name appears twice.
  - `test_harnesses.py`: claude/codex/pi/bash `env_pass + env_set == ()`; `Harness` has no `env_forward`/`env_literal`.
  - `test_install.py`: `install_env` has no config env (patch `config.load_layers` is unnecessary — assert `install_env` takes no files and `resolve_env([], [])` is what it uses; with `ANTHROPIC_API_KEY` in os.environ it is absent).
- [ ] **Step 2:** `python3 -m unittest discover -s test` — expect FAIL.
- [ ] **Step 3: Implement.** Rename everywhere (`grep -rn "env_forward\|env_literal\|ENV_FORWARD\|ENV_LITERAL" agtbox test`). `resolve_env`: build an ordered dict name → `None` (pass) or value (set) over the layers in order (a later layer overwrites an earlier entry), then emit `AGENT_ENV` pairs followed by each entry (pass → only if `os.environ.get(name)`). `cli.main`: `core.resolve_env(harness.env_pass, harness.env_set, files)`. Empty claude's and codex's lists (delete the lines; inherit `()`); update pi's comment.
- [ ] **Step 4:** `python3 -m unittest discover -s test` and `ruff check .` — PASS.
- [ ] **Step 5:** Commit `feat: env from the config layers; rename to pass/set; no built-in harness env`.

### Task 3: Docs

**Files:**
- Modify: `README.md`, `CLAUDE.md`, `agtbox/harnesses/README.md`, `skills/agent-box/SKILL.md` (only if it mentions env forwarding)

- [ ] **Step 1:** README: in the config section document `env` (`pass`/`set`, layering, protected names, install doesn't see it); add to "Moving from before": nothing harness-specific is forwarded any more, with a host-config snippet restoring the old set:
  ```json
  "env": {"pass": ["ANTHROPIC_BASE_URL", "ANTHROPIC_AUTH_TOKEN", "ANTHROPIC_API_KEY",
                   "ANTHROPIC_DEFAULT_SONNET_MODEL", "OPENAI_BASE_URL", "OPENAI_API_KEY",
                   "CODEX_API_KEY"],
          "set": {"CLAUDE_CODE_DISABLE_EXPERIMENTAL_BETAS": "1"}}
  ```
  Local-models section: say to add those names to `env.pass` (or `env.set`). Update the line saying harness plugins supply their environment.
- [ ] **Step 2:** CLAUDE.md: rewrite the **Env union** paragraph (generic pass list + harness `env_pass`/`env_set` + config layers, highest wins; protected names; install uses `resolve_env([], [])`), the config-layer shape line, the "Adding a harness" attr names, and "Pointing agents at local models".
- [ ] **Step 3:** `agtbox/harnesses/README.md`: rename the two table rows and the example; say prefer config for user-specific vars, use the attrs only for vars the harness needs to work in the sandbox.
- [ ] **Step 4:** `grep -rn "forward\|literal" README.md CLAUDE.md agtbox skills` shows no stale env terms; full test suite + `ruff check .` pass.
- [ ] **Step 5:** Commit `docs: env in the config layers`.
