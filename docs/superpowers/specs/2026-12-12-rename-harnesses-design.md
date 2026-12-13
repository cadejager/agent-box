# Rename "agents" → "harnesses" — design

Branch: `rename-harnesses`. TODO.md item 1. Approved with Chris 2026-12-12.

## Why

The tools Agent Box launches (Claude Code, opencode, codex, pi, omos, bash) are
*harnesses*; the *agent* is the model-driven thing running inside one. The code
called the tools "agents". Fix the vocabulary now, before TODO items 2–5 are
written on top of it, so nothing later rebases across a repo-wide rename.

## Goals / non-goals

- Goal: every identifier, file, help string and doc sentence that means *the
  program we install, launch, bind config for or signal* says "harness".
- Goal: zero breakage for existing installs and users' command lines.
- Non-goal: any behaviour change. Anti-goal: renaming on-disk paths or env vars
  (would break every install for no gain).

## The rule

**"harness"** when the sentence means the program (install it, launch it, pass
it args, bind its config, forward signals to its process). **"agent"** when it
means the actor (it reads/writes files, gets prompt-injected, calls its API).

## What stays "agent" (decided)

- Product name **Agent Box** / `agtbox`; image name `agent-box`.
- On-disk dirs `~/.config/agent-box`, `~/.local/share/agent-box/<arch>`,
  `~/.local/state/agent-box`, `~/.cache/agent-box`.
- `core.AGENT_TOOLS`/`AGENT_CONFIG`/`AGENT_STATE`/`AGENT_CACHE`/`AGENT_ENV` —
  they name the Agent Box dirs, not the harness. User-facing `AGENT_CERTS_DIR`.
- The bundled skill `skills/agent-box/SKILL.md` — it addresses the agent.
- Upstream-owned names: `~/.agents/skills`, `~/.pi/agent`, `pi-coding-agent`.
- Historical specs/plans in `docs/superpowers/` — records, left as written.

## What changes

- `agtbox/agents/` → `agtbox/harnesses/` (incl. its README); `Agent` →
  `Harness`; `discover_agents` → `discover_harnesses`; `RunContext.agent` →
  `RunContext.harness`; `ensure_tools(agent, …)`/`agt_env`/`install_env` params;
  `SignalGuard._child_is_agent` → `_child_is_harness`; local names in `cli.py`.
- argparse positional `agent` → `harness`; epilog "Pass harness args after `--`";
  install message "installing the harness CLI…". Description keeps "Run an AI
  coding agent…" style wording per the rule.
- Tests: `test/test_agents.py` → `test/test_harnesses.py`; references updated.
- `CLAUDE.md`, `README.md` reworded per the rule; `<agent>` path placeholders →
  `<harness>`. TODO.md item 1 removed.

## Approaches

1. **Full rename of identifiers + prose by the rule (chosen).** Clean vocabulary
   for later work; only `--help` text is user-visible.
2. Rename identifiers only, leave prose. Cheaper, but docs would contradict code.
3. Keep `agtbox.agents` as a compatibility alias. Rejected: nothing outside the
   repo imports it.

## Left to the builder

Sentence-by-sentence application of the rule in prose; test-name wording.
