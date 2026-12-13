# Rename "agents" → "harnesses" Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Rename the launchable-CLI concept from "agent" to "harness" in code, tests and docs, with no behaviour change.

**Architecture:** Pure rename. `git mv` the package and test file, rename identifiers, then reword prose by the rule. The existing unittest suite is the safety net: tests are updated to the new names first (they fail on import), then the code follows.

**Tech Stack:** Python 3.9+ stdlib, `unittest`.

**Spec:** `docs/superpowers/specs/2026-12-12-rename-harnesses-design.md`

## Global Constraints

- Rule: "harness" = the program (install/launch/args/config binds/signals to its process); "agent" = the actor (reads/writes, prompt-injected, calls its API).
- Unchanged: Agent Box / `agtbox`, `agent-box` image + dirs + skill, `AGENT_TOOLS`/`AGENT_CONFIG`/`AGENT_STATE`/`AGENT_CACHE`/`AGENT_ENV`/`AGENT_CERTS_DIR`, `~/.agents/skills`, `~/.pi/agent`, `pi-coding-agent`, everything under `docs/superpowers/` except this plan + its spec.
- No behaviour change; no compatibility alias for `agtbox.agents`.

## Review Focus

- `bin/agtbox.py claude -- --resume` and `agtbox.py -h` still work (positional renamed, still `choices` from discovery) — covered by existing `test_cli.py`/shim tests.
- A bad harness name still exits 2 with argparse's message — existing `test_bad_agent_via_shim_exits_2` (renamed).
- Discovery still finds all six plugins from the new package path — `test_discovery.py`.
- omos subclasses Opencode via import from the new path without double-registration — existing discovery test.
- No stray `agtbox.agents` import left anywhere: `grep -rn 'agtbox\.agents\|discover_agents\|ctx\.agent\b' agtbox bin test` returns nothing.

---

### Task 1: Code + tests rename

**Files:**
- Move: `agtbox/agents/` → `agtbox/harnesses/` (all modules + `README.md`)
- Move: `test/test_agents.py` → `test/test_harnesses.py`
- Modify: `agtbox/discovery.py`, `agtbox/context.py`, `agtbox/cli.py`, `agtbox/install.py`, `agtbox/sandboxes/base.py`, `agtbox/harnesses/*.py`, `agtbox/core.py` (comments), `bin/agtbox.py` (docstring), all `test/*.py` referencing the old names.

**Interfaces (produces):**
- `agtbox.harnesses.base.Harness` (was `Agent`), same members.
- `agtbox.discovery.discover_harnesses() -> dict[str, type[Harness]]`.
- `RunContext.harness: Harness` (field was `agent`).
- `install.agt_env(harness, do_core)`, `install_env(harness, do_core)`, `ensure_tools(harness, sandbox, force)`.
- `SignalGuard._child_is_harness`.
- argparse dest/positional `harness`; `build_parser(sandbox_names, harness_names)`.

- [ ] **Step 1:** `git mv` test file and package; update tests to the new names/imports (`from agtbox.harnesses...`, `discover_harnesses`, `RunContext(harness=...)`, `ns.harness`); rename test methods whose "agent" means the program.
- [ ] **Step 2:** Run `python3 -m unittest discover -s test` — expect import errors/failures from code still using old names.
- [ ] **Step 3:** Rename identifiers in the code per Interfaces; help strings: positional help "the harness to run (or `bash` for an audit shell)", epilog "Pass harness args after `--`, …", `-u` help "…the harness's packages…"; install echo "installing the harness CLI…". Reword code comments by the rule.
- [ ] **Step 4:** Run `python3 -m unittest discover -s test` — all pass; run the Review Focus grep — empty.
- [ ] **Step 5:** Commit.

### Task 2: Docs

**Files:** `CLAUDE.md`, `README.md`, `agtbox/harnesses/README.md`, `TODO.md`.

- [ ] **Step 1:** Reword by the rule; update paths (`agtbox/harnesses/`, `test/test_harnesses.py`), `<agent>` placeholders → `<harness>`, usage line `[-- harness args…]`; README tagline "Run AI coding agents in their harnesses — …". Remove TODO item 1 (renumber the rest; fix "Item 4 depends on this" style cross-refs).
- [ ] **Step 2:** `grep -rnw -i 'agents\?' CLAUDE.md README.md agtbox/harnesses/README.md` and check each remaining hit is an actor use or an unchanged name.
- [ ] **Step 3:** Run tests once more; commit.
