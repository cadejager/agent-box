# Codex login port forward through podman — design

Date: 2026-12-14
Branch: `codex-port-forward` (based on `simplify-codebase`)

## Intent

The codex browser login (`codex login`) runs a callback server inside the
Agent Box sandbox. On a Mac, Agent Box runs under podman in a VM, so the Mac's
browser cannot reach a port the container listens on without publishing it.
bwrap (Linux) shares the host network and needs nothing. This change publishes
codex's login callback ports to the Mac's loopback so the browser flow works.

## Goals

- `agtbox codex [...]` under podman publishes codex's login callback ports,
  bound to the Mac's `127.0.0.1` only.
- No effect for any other harness, and no effect under bwrap.
- A busy host port never prevents codex from launching (warn and skip).

## Non-goals

- No general network layer (see TODO.md §2), no hostname/port filtering.
- No port publishing for setup/capture commands, only the harness run.
- No fix yet for the failure mode where a published port still cannot reach a
  loopback-only server in the container (see "Open risk" below).

## Open risk (why this is a trial)

codex binds its login server to the *container's* loopback only (confirmed in
the openai/codex source: `bind_server` → `127.0.0.1:1455`, fallback `1457`).
Published ports on podman normally reach the container's *interface* address,
not its loopback. On Linux rootless pasta there are reports loopback-only
listeners are reached; on macOS podman machine (forwarding over the VM) they
typically are not. We cannot test this from the Linux dev box, so the Mac
verification is part of the work: run `agtbox codex -- login` on the Mac and
check the callback arrives. If it does not, the fallback is an in-container
TCP relay (a small python3-stdlib relay on `0.0.0.0:<port>` →
`127.0.0.1:1455`, published instead), which the same `ports` declaration can
feed. That is a follow-up, designed only if the trial fails.

(An earlier "nc version" idea floats around; the relay, if needed, will be a
python3 relay — python3 is already in the image and needs no new dependency.)

## Design

- Harnesses gain an optional `ports = ()` class attribute: a tuple of ints,
  ports inside the sandbox that the harness expects the host to reach.
- `Codex` sets `ports = (1455, 1457)` (codex's default callback port and its
  fallback when 1455 is busy). All other harnesses keep the empty default.
- The podman sandbox, when building the argv for the harness's default command
  (`cmd is None`), appends `-p 127.0.0.1:<port>:<port>` for each declared
  port. The host bind address is always `127.0.0.1` — never the LAN.
- Before adding each flag, the sandbox probes that host port (bind to
  `127.0.0.1:<port>`). If the probe fails (port in use on the host), it warns
  on stderr once for that port and launches without it instead of failing.
- bwrap ignores `ports` entirely (network is shared; the callback reaches the
  browser already).
- Install (`install()`) and setup/capture argv (`cmd` given) are unchanged.

## Docs and tests

- `agtbox/harnesses/README.md`: document the `ports` attribute.
- `CLAUDE.md`: one line in the podman section (codex ports published on the
  Mac loopback; bwrap unaffected).
- `README.md`: short note in the codex/login area that browser login on
  macOS podman needs this, and that a busy port degrades to a warning.
- Unit tests: podman argv for codex carries both `-p` flags; argv for a
  port-less harness carries none; a probe failure drops the flag and warns;
  bwrap argv unchanged; `cmd`-given argv carries no publish flags.

## Approaches considered

1. Plain publish via a harness `ports` declaration (chosen): smallest change,
   opt-in per harness, trivially extensible to future port-needing harnesses.
2. In-container TCP relay first (not chosen yet): the robust path if the
   plain publish fails the Mac trial; more moving parts, keep in reserve.
3. `codex login --device-auth` (not chosen): needs no ports at all and no
   code, but requires device-code sign-in enabled in ChatGPT security settings
   and changes the login flow the user wants to keep.

## Outcome (2026-12-14)

The plain publish was implemented, then tried on the Mac: the browser could not
reach the callback (published ports target the container's interface, not the
container's loopback — as the Open risk section anticipated). The relay
fallback specified here is implemented instead: host port maps to container
relay port (`port + 10000` → 11455/11457), `container/port-relay.py`
(stdlib-only) is bind-mounted read-only into the container and pre-launched in
a `/bin/bash -c 'python3 … & exec "$@"'` wrapper around the harness command;
the publish probe and warning semantics are unchanged. Tests were updated for
the relay mapping but not executed in this environment (see plan ledger —
running the suite blocked the user's podman engine); end-to-end verification
on the Mac passed 2026-12-14 (`agtbox codex -- login`, browser completed sign-in).

## Review outcome (2026-12-14)

A read-only review found the 1457 publish/relay was dead machinery — the callback URL is fixed to 127.0.0.1:1455 (a fresh container netns always takes 1455), so nothing could ever reach 1457 — and that the host-1455-busy case silently dead-ended the browser login. 1457 was dropped; `ports = (1455,)`; the busy-host-port warning now says plainly that browser login will not work. The relay keeps multi-pair support (unused by codex today).
