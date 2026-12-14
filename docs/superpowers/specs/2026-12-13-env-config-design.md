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

- Config shape (all three files): `"env": ["NAME", "NAME=VALUE", …]` — the
  Docker Compose `environment:` list / `podman run -e` convention. A bare
  `NAME` passes the host's value when set (non-empty); `NAME=VALUE` always sets
  it (`NAME=` sets it empty). The name is everything before the first `=`; it
  must match `[A-Za-z_][A-Za-z0-9_]*`. A name listed twice in one file is an
  error. Bad shape → exit 1 naming the file, like the rest of the config.
  (A JSON object with `null` for pass was rejected: `json.loads` silently keeps
  the last of duplicate keys. Separate `pass`/`set` lists were rejected: more
  shape to validate, two attrs per harness, no gain.)
- The harness attributes `env_forward`/`env_literal` become one `env` tuple of
  the same strings; the generic constant becomes `ENV_PASS_GENERIC`.
- Layering: harness `env` < built-in < host < project; for one name the highest
  layer's entry wins (a project `NAME=1` beats a host `NAME` and vice versa). The
  generic list sits below the harness.
- Built-in `config.json` gets `"env": []`. Claude's and codex's lists are
  emptied; nothing harness-specific is built in.
- Protected names: `HOME`, `PATH`, `PIP_BREAK_SYSTEM_PACKAGES` (`AGENT_ENV`),
  `npm_config_prefix`/`NPM_CONFIG_PREFIX` (would move the harness off
  `Harness.bin`), and the `AGT_` prefix (the install's inputs) — naming one in
  config is an error. Plugin-owned vars aren't protected by the
  core: a configured `TZ` wins under podman (it derives the host zone only when
  none is set); OpenCode's per-project path replaces a configured `OPENCODE_DB`.
- No env list in code: the built-in `config.json` `env` passes terminal/locale
  (`TERM`, `COLORTERM`, `LANG`, `LANGUAGE`, `LC_ALL`, `LC_CTYPE`); proxies are
  the user's to add. (Revised after review: the generic list and proxies first
  stayed in code.)
- The toolchain install uses the run's own env plus its `AGT_*` inputs — one
  rule, less code; configured proxies reach the downloads. Config API keys reach
  the install too, which runs the same npm package that later runs with them.
- Config entries with a null byte are refused.
- Docs: README "Moving from before" note with a host-config snippet restoring the
  old `ANTHROPIC_*`/`OPENAI_*`/`CODEX_API_KEY` forwards; local-models section,
  CLAUDE.md and skeleton updated.

## Non-goals

No `unset`, no per-harness config sections, no `-e` flag, no env in
`--print-mounts`. Each can be added later if needed.

## Left to the builder

Where the merge lives (config.py vs core.py), error wording, test layout.
