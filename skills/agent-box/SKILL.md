---
name: agent-box
description: Read this before saying a tool, CLI, library or language version is missing, and whenever you hit "command not found", "No module named", pip "externally-managed" or read-only errors, or need a newer Python/Node, a linter/formatter/build tool (cmake, ruff, prettier, tsc, shellcheck…), or GitHub/GitLab access. You are in an Agent Box sandbox (PATH starts with ~/.local/bin) — no root, but uv/uvx/npm/npx can install almost anything without asking the user.
---

# Agent Box sandbox

You are in an unprivileged sandbox. Changes to the system (`/usr`, `/etc`, …) are **not possible** (read-only or discarded), and there is no root, `sudo` or `apt` to rely on. Only the project directory and your Agent Box home (`$HOME`, which holds the toolchain below) persist. You can still get nearly any tool with the per-user toolchain below, so don't tell the user something is unavailable until you've tried it.

## Before saying a tool is missing, try in this order
1. `command -v X`
2. Run it once, no install: `uvx X` / `uvx --from PKG X`, or `npx -y X` / `npx -y -p PKG X`
3. Install it only if you'll reuse it: `uv tool install PKG` / `npm i -g PKG`
4. Only then report failure — with the exact error and the host that failed.

Examples that work: `uvx ruff check .`, `uvx cmake --version`, `uvx --from shellcheck-py shellcheck f.sh`, `npx -y prettier@3 --check .`, `npx -y -p typescript tsc --noEmit`, `npx -y node@20 script.js` (a different Node version).

## What's on PATH
| Tool | Notes |
|------|-------|
| `node`, `npm`, `npx` | Current LTS Node. Need another version? `npx -y node@20 …` |
| `uv`, `uvx` | Python packages, venvs and **Python versions** |
| `gh`, `glab` | GitHub / GitLab CLIs |
| `git`, `python3`, `curl`, compilers, `jq`, … | Come from the host (bwrap) or a Debian image (podman), so they **vary** — `command -v X` first. Host `python3` can be old (3.6 on some hosts) and may lack pip/venv; use uv. If `rg` is missing, use `git grep` / `grep -rn` |

Network is available. Proxy settings and other env vars (API keys, endpoints, models) reach you only if the user listed them in their Agent Box config's `env`; you can't change that config from inside — ask the user.

## Python: prefer uv
- Project: `uv sync` (uv project), or `uv venv && uv pip install -r requirements.txt`
- One script: `uv run --with requests script.py`, or store deps in the script: `uv add --script script.py requests && uv run script.py`
- Other Python versions: `uv python install 3.12`, then `uv run --python 3.12 …`, `uv venv --python 3.12`, or just `python3.12` (it lands on PATH). `uv python list` shows what's available.
- `python -m venv` + `pip` works where the host's Python has pip/venv, but it may not (esp. podman) — uv always works. Bare `pip install` may fail (read-only system Python) or be discarded; if you use pip, use a venv or `pip install --user`, and prefer `uv` / `uv tool`.
- Node projects: plain `npm install` (`node_modules` stays in the project).

## What persists
- **Persists:** the project directory (and any extra dirs the user mounted), and your whole `$HOME` — it is a persistent Agent Box home shared by every project and harness that uses it: config and logins, global installs (`npm i -g`, `uv tool install`, `uv python install`, `pip install --user`) and download caches. The whole home is **per CPU arch**: a machine of another arch sharing this filesystem has its own separate home (toolchain, config and logins).
- `/tmp` is a per-home dir that survives between runs, but the host may clear it; neither it nor `$HOME` is the user's workspace, and they won't look there for your output. Put anything they should see in the project dir. Other system paths don't persist.
- An empty, read-only directory (or empty file) in your home may be a mountpoint for something not mounted this run, not deleted files — if you need its contents, ask the user to mount it. Mounts are configured outside the sandbox, on the host, with `agtbox.py config -r PATH` (read-only) or `-w PATH` (read-write); you can't add one from inside. `agtbox.py config` with no flags (also on the host) lists what this project gets.
- A path that says "Permission denied", or is empty and read-only, inside a mounted tree is probably **hidden** by the user (`agtbox.py config -x`, or a default hide of credentials such as `~/.ssh`, `~/.config/gh`, browser profiles). Don't try to work around it; if you need it, ask the user.
- Background processes (dev servers, watchers) die when the session ends.
- If a `.venv` breaks (`bad interpreter`, `Exec format error`): run `uv sync` in a uv project, otherwise `uv venv --clear` and reinstall. (Typical cause: it was built on the host or another CPU arch.)
- Global installs are **shared by every project and agent** that uses this home. Pin versions (`uvx ruff@0.6.9`, `prettier@3`), prefer `uvx`/`npx` or a project venv for anything version-sensitive, and never upgrade or uninstall `npm`, `node`, `uv` or the agent CLIs themselves. `npx -y` runs whatever it downloads, so stick to well-known packages.

## Git, GitHub, GitLab
- `gh` / `glab` use config saved in the Agent Box home (not the user's host config; host `GH_TOKEN`/`GITLAB_TOKEN` are not passed unless the user lists them in their config's `env`). Git over SSH uses `~/.ssh` in the home. Check with `gh auth status` / `glab auth status`.
- If a token is invalid or expired you can't fix it. Ask the user to run `gh auth login` / `glab auth login` in an Agent Box shell (`agtbox.py bash`).
- Prefer `gh` / `glab` (`gh pr create`, `gh api`, `glab mr create`, `glab api`) over scraping web pages.

## OpenCode: logins and API keys
Only for OpenCode. If `$OPENCODE_DB` is set (e.g. `projects/<name>-<hash>.db`), the home is on a network filesystem and each project has its own OpenCode database, because several nodes writing one SQLite file can corrupt it. Browser logins are stored in that database, so the user has to log in again in each project. API keys in `~/.config/opencode/opencode.json` work in every project. If `$OPENCODE_DB` is not set, the database is shared, and a login that doesn't persist is a different problem.

If the user asks why OpenCode keeps asking them to log in, explain this and offer to move API-key providers into `opencode.json`:
- If `opencode.json` exists (it may come from the user's config repo), edit it in place; never replace or overwrite it. If it doesn't exist, create it.
- Point each key to its own file. Never put a key in `opencode.json`, and never ask for it in the chat:
  ```jsonc
  "provider": {
    "litellm": {
      "npm": "@ai-sdk/openai-compatible",
      "name": "LiteLLM",
      "options": {
        "baseURL": "https://litellm.example.com/v1",
        "apiKey": "{file:~/.config/opencode/litellm.key}"
      },
      "models": { "model-name": { "name": "Model name" } }
    }
  }
  ```
- Tell the user to create the key file themselves, in a separate Agent Box shell (`agtbox.py bash`), not with OpenCode's `!` shell, whose commands go into the conversation: run `(umask 077; read -rs k && printf '%s' "$k" > ~/.config/opencode/litellm.key)`, then paste the key and press Enter (it isn't shown, and no newline is stored).
- Browser-only logins (e.g. a subscription account) can't be shared this way and stay per project.

## Gotchas
- "could not resolve host" or TLS errors usually mean the network or proxy blocks that host — report the host rather than retrying repeatedly.
- Behind a TLS-intercepting proxy `curl`/git may work while tools with their own CA bundles fail: uv → `UV_SYSTEM_CERTS=1` (older uv: `UV_NATIVE_TLS=1`); node/npm → `NODE_OPTIONS=--use-openssl-ca`.
- Servers you start on `127.0.0.1:PORT` are reachable from the host under bwrap, but not under podman (no published ports).
