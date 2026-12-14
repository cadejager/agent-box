# Environment variables in the config layers — design

## Why

Which env vars reach the sandbox is hard-coded today (`env_forward`/`env_literal`
on each harness plus `ENV_FORWARD_GENERIC`). Work and home need different sets:
work disables Claude's experimental betas and sets endpoint/model vars (e.g. a
default Opus model); home just logs in to a Claude account and wants none of
them. The config layers already separate host from project, so env goes there.

## Approaches

- **A — `env` section in the config layers; harness attributes kept as an empty
  floor.** Chosen: gives the per-host/per-project split; the code path costs a
  few lines and leaves room for a var a harness might need to work in the sandbox.
- B — like A with per-harness config sections (`"env": {"*": …, "claude": …}`).
  Rejected: no var found that two harnesses read differently; more schema.
- C — like A but delete the harness attributes. Rejected: saves ~5 lines, loses
  the place for a harness-required var.
- (Adding more hard-coded vars per harness was rejected first: endless guessing,
  and it can't express "on at work, off at home".)

## Design

- Config shape (all three files): `"env": {"pass": ["NAME", …], "set": {"NAME": "value", …}}`.
  `pass` = forward the host's value when set (non-empty); `set` = always this
  value. Exact names only (no wildcards); names must be valid env names
  (`[A-Za-z_][A-Za-z0-9_]*`), `set` values strings. Bad shape → exit 1 naming the
  file, like the rest of the config.
- Terms `pass`/`set` (tox `pass_env`/`set_env`, systemd `PassEnvironment`); the
  harness attributes are renamed to match: `env_pass` / `env_set` (and the
  generic constants `ENV_PASS_GENERIC`).
- Layering: built-in < host < project; for one name the highest layer's entry
  wins (a project `set` beats a host `pass` and vice versa). The same name in
  `pass` and `set` of one file → error. Harness `env_pass`/`env_set` sit below
  the built-in layer.
- Built-in `config.json` gets an empty `env` section. Claude's and codex's lists
  are emptied; nothing harness-specific is built in.
- Protected names: `HOME`, `PATH`, `PIP_BREAK_SYSTEM_PACKAGES`, `OPENCODE_DB`,
  `TZ` — naming one in config is an error (they're set by Agent Box itself).
- The generic terminal/locale/proxy pass list stays in code and still feeds the
  toolchain install. The install never sees config `env` (so API keys can't
  reach it); a proxy set only via config therefore won't reach the install.
- Docs: README "Moving from before" note with a host-config snippet restoring the
  old `ANTHROPIC_*`/`OPENAI_*`/`CODEX_API_KEY` forwards; local-models section,
  CLAUDE.md and skeleton updated.

## Non-goals

No `unset`, no per-harness config sections, no `-e` flag, no env in
`--print-mounts`. Each can be added later if needed.

## Left to the builder

Where the merge lives (config.py vs core.py), error wording, test layout.
