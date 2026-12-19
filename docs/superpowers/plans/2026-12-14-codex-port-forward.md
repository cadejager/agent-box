# Codex login port forward through podman — Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [x]`) syntax for tracking.

**Goal:** `agtbox codex` under podman publishes codex's login-callback ports (`127.0.0.1:1455` and `:1457`) to the host's loopback so `codex login`'s browser flow works on a Mac; nothing changes under bwrap or for other harnesses.

**Architecture:** Harnesses optionally declare `ports` (tuple of ints). The podman sandbox renders one `-p 127.0.0.1:<port>:<port>` per declared port, only for the harness run (`cmd is None`), and probes each host port first — a busy port is skipped with a warning, never a launch failure. bwrap ignores the attribute.

**Tech Stack:** Python 3 stdlib only; `unittest`; podman `-p` publishing.

**Spec:** `docs/superpowers/specs/2026-12-14-codex-port-forward-design.md`

## Global Constraints

- Host bind address is always `127.0.0.1` — never `0.0.0.0`, never a LAN-reachable interface. (spec: Design)
- Publishing happens only when the sandbox builds the harness's default command (`cmd is None`) — never for setup/capture. (spec: Non-goals, Design)
- A busy host port degrades to a stderr warning (`Agent Box: warning: …`) and launch continues without that flag — never an error. (spec: Goals, Design)
- bwrap carries no publish flags and is otherwise untouched. (spec: Goals, Design)
- codex publishes exactly `(1455, 1457)`. (spec: Design)
- Stdlib only; no new dependencies. (project constraint)
- Warning wording follows the existing style: `print(f"Agent Box: warning: …", file=sys.stderr)`. (codebase)

## Review Focus

Most likely to bite a person using this software, in order:

1. **Port 1455 free, 1457 busy (or vice versa).** Only the free one is published; both must not be dropped, and the launch must not fail. → Task 2 tests "one probe fails → other flag still present, warning printed".
2. **Both ports busy.** Launch proceeds with no `-p` flags, warning printed; bwrap unaffected. → Task 2 tests "both probes fail → no flags, launch continues".
3. **macOS podman machine cannot reach a container-loopback listener.** Plain publish may silently fail the callback; unit tests can't see it. → Task 4's manual acceptance step on the Mac; if it fails, this plan is superseded by the relay follow-up in the spec — say so, don't patch around it.
4. **`capture`/`setup` accidentally publishing.** Setup or `--print-mounts`-adjacent paths must not gain `-p`. → Task 2 tests "`cmd` given → no `-p`"; Task 3 re-checks argv.
5. **TOCTOU between probe and podman bind.** Accepted (probe is a hint, podman's own bind remains authoritative and fails the container with a clear error). Not fixed; noted for the reviewer.

---

### Task 1: Harnesses gain `ports`; codex declares `(1455, 1457)`

**Files:**
- Modify: `agtbox/harnesses/base.py` (add class attr)
- Modify: `agtbox/harnesses/codex.py`
- Modify: `agtbox/harnesses/README.md` (table row)
- Test: `test/test_harnesses.py` (assert codex `ports`)

**Interfaces:**
- Produces: `Harness.ports: tuple[int, ...]`, default `()`; `Codex.ports == (1455, 1457)`. Task 2 reads this attribute via `getattr(ctx.harness, "ports", ())`.

- [x] **Step 1: Write the failing test**

In `test/test_harnesses.py`, find the codex test class (search `Codex`) and add:

```python
def test_codex_declares_login_ports(self):
    from agtbox.harnesses.codex import Codex
    self.assertEqual(Codex.ports, (1455, 1457))

def test_harnesses_default_to_no_ports(self):
    from agtbox.harnesses.bash import Bash
    from agtbox.harnesses.claude import Claude
    self.assertEqual(Bash.ports, ())
    self.assertEqual(Claude.ports, ())
```

(Match the file's existing import style; if it imports harnesses at module level, use those names instead of local imports.)

- [x] **Step 2: Run test to verify it fails**

Run: `python3 -m unittest test.test_harnesses -v`
Expected: FAIL — `Codex` has no `ports` (AttributeError).

- [x] **Step 3: Add the attribute**

In `agtbox/harnesses/base.py`, after the `skills_dir` line:

```python
    ports = ()       # ints: ports inside the sandbox the host should reach (podman publishes them; bwrap shares the network)
```

In `agtbox/harnesses/codex.py`, add to `Codex`:

```python
    ports = (1455, 1457)   # login callback server (default, 1457 fallback)
```

- [x] **Step 4: Run test to verify it passes**

Run: `python3 -m unittest test.test_harnesses -v`
Expected: PASS

- [x] **Step 5: Document the field**

In `agtbox/harnesses/README.md`, add a row to the fields table after the `skills_dir` row:

```markdown
| `ports` | class attr `tuple[int]` | `()` | Ports inside the sandbox the host should reach for this harness (codex: `(1455, 1457)`, its login callback server). The podman sandbox publishes each as `127.0.0.1:<port>:<port>`, loopback-only, on the harness run only; bwrap ignores it (the network is shared). `()` for harnesses that open no ports. |
```

- [x] **Step 6: Commit**

```bash
git add agtbox/harnesses/base.py agtbox/harnesses/codex.py agtbox/harnesses/README.md test/test_harnesses.py
git commit -m "feat(harnesses): optional ports declaration; codex declares 1455, 1457"
```

### Task 2: podman publishes declared ports, loopback-only, probe-and-warn

**Files:**
- Modify: `agtbox/sandboxes/podman.py`
- Test: `test/test_sandboxes.py` (new test class `PodmanPortForward`)

**Interfaces:**
- Consumes: `Harness.ports` (Task 1).
- Produces: `Podman.publish_args(ctx) -> list[str]` — `["-p", "127.0.0.1:<port>:<port>", ...]` or omits busy ports with a warning. Module-level `_can_bind(port: int) -> bool`, which tests patch.

- [x] **Step 1: Write the failing tests**

Add to `test/test_sandboxes.py` (module level `import socket` already present? it is not — add `import socket` if needed; tests patch `agtbox.sandboxes.podman._can_bind` so socket is not needed in the test file):

```python
class PodmanPortForward(unittest.TestCase):
    def _ctx(self, harness):
        return unit_ctx(harness, volumes=[], ro_volumes=[], extra_args=[])

    def _codex_ctx(self):
        from agtbox.harnesses.codex import Codex
        return unit_ctx(Codex(), extra_args=["--login"])

    def test_codex_ports_published_loopback_only(self):
        from agtbox.sandboxes import podman as podman_mod
        with mock.patch.object(podman_mod, "_can_bind", return_value=True), \
             mock.patch("agtbox.sandboxes.podman.sys.stdin.isatty", return_value=False), \
             mock.patch("agtbox.sandboxes.podman.sys.stdout.isatty", return_value=False):
            argv = podman_mod.Podman().build_run_argv(self._codex_ctx())
        triples = [(argv[i], argv[i + 1]) for i, w in enumerate(argv) if w == "-p"]
        self.assertIn(("-p", "127.0.0.1:1455:1455"), triples)
        self.assertIn(("-p", "127.0.0.1:1457:1457"), triples)
        # option flags must come before the image separator
        self.assertLess(argv.index("-p"), argv.index("--"))

    def test_portless_harness_publishes_nothing(self):
        from agtbox.harnesses.bash import Bash
        from agtbox.sandboxes import podman as podman_mod
        with mock.patch("agtbox.sandboxes.podman.sys.stdin.isatty", return_value=False), \
             mock.patch("agtbox.sandboxes.podman.sys.stdout.isatty", return_value=False):
            argv = podman_mod.Podman().build_run_argv(unit_ctx(Bash()))
        self.assertNotIn("-p", argv)

    def test_one_busy_port_skips_only_that_port(self):
        import io
        from agtbox.sandboxes import podman as podman_mod
        def can_bind(port):
            return port != 1455
        stderr = io.StringIO()
        with mock.patch.object(podman_mod, "_can_bind", side_effect=can_bind), \
             mock.patch("agtbox.sandboxes.podman.sys.stdin.isatty", return_value=False), \
             mock.patch("agtbox.sandboxes.podman.sys.stdout.isatty", return_value=False), \
             mock.patch("agtbox.sandboxes.podman.sys.stderr", stderr):
            argv = podman_mod.Podman().build_run_argv(self._codex_ctx())
        self.assertNotIn("127.0.0.1:1455:1455", argv)
        self.assertIn("127.0.0.1:1457:1457", argv)
        self.assertIn("warning", stderr.getvalue())
        self.assertIn("1455", stderr.getvalue())

    def test_both_busy_ports_launch_without_publish_flags(self):
        import io
        from agtbox.sandboxes import podman as podman_mod
        stderr = io.StringIO()
        with mock.patch.object(podman_mod, "_can_bind", return_value=False), \
             mock.patch("agtbox.sandboxes.podman.sys.stdin.isatty", return_value=False), \
             mock.patch("agtbox.sandboxes.podman.sys.stdout.isatty", return_value=False), \
             mock.patch("agtbox.sandboxes.podman.sys.stderr", stderr):
            argv = podman_mod.Podman().build_run_argv(self._codex_ctx())
        self.assertNotIn("-p", argv)
        self.assertIn("1455", stderr.getvalue())
        self.assertIn("1457", stderr.getvalue())

    def test_cmd_override_publishes_nothing(self):
        from agtbox.sandboxes import podman as podman_mod
        with mock.patch.object(podman_mod, "_can_bind", return_value=True), \
             mock.patch("agtbox.sandboxes.podman.sys.stdin.isatty", return_value=False), \
             mock.patch("agtbox.sandboxes.podman.sys.stdout.isatty", return_value=False):
            argv = podman_mod.Podman().build_run_argv(self._codex_ctx(), ["X", "y"])
        self.assertNotIn("-p", argv)

    def test_bwrap_codex_publishes_nothing(self):
        from agtbox.harnesses.codex import Codex
        from agtbox.sandboxes.bwrap import Bwrap
        ctx = unit_ctx(Codex(), sandbox_entries=Bwrap().mount_entries(), extra_args=["--login"])
        argv = Bwrap().build_run_argv(ctx)
        self.assertNotIn("-p", argv)
```

Note: `unit_ctx` builds a codex ctx with a skill mount already; `_bind` probe patched in all argv-building tests so no real host ports are bound.

- [x] **Step 2: Run tests to verify they fail**

Run: `python3 -m unittest test.test_sandboxes.PodmanPortForward -v`
Expected: FAIL — `agtbox.sandboxes.podman` has no `_can_bind`.

- [x] **Step 3: Implement in `agtbox/sandboxes/podman.py`**

Add `import socket` at the top. Add module-level:

```python
def _can_bind(port):
    """True if a host port is free to bind on 127.0.0.1 (a hint; podman's bind is authoritative)."""
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            s.bind(("127.0.0.1", port))
        return True
    except OSError:
        return False
```

Add a method to `Podman`:

```python
def publish_args(self, ctx):
    """-p flags for the harness's declared ports, loopback-only; busy ports warn and are skipped."""
    args = []
    for port in getattr(ctx.harness, "ports", ()):
        if _can_bind(port):
            args += ["-p", f"127.0.0.1:{port}:{port}"]
        else:
            print(f"Agent Box: warning: 127.0.0.1:{port} is in use; "
                  "not publishing it (browser login may fail).", file=sys.stderr)
    return args
```

Change `build_run_argv` so the flags are added only for the default command (after the `--security-opt` line, before env):

```python
        pd = ["run", "-i", *(["-t"] if tty else []), "--rm", "--security-opt", "label=disable"]
        if cmd is None:
            pd += self.publish_args(ctx)
```

- [x] **Step 4: Run tests to verify they pass**

Run: `python3 -m unittest test.test_sandboxes -v`
Expected: PASS (whole module, including pre-existing tests).

- [x] **Step 5: Run the full suite**

Run: `python3 -m unittest discover -s test`
Expected: PASS

- [x] **Step 6: Commit**

```bash
git add agtbox/sandboxes/podman.py test/test_sandboxes.py
git commit -m "feat(podman): publish harness-declared login ports, loopback-only, probe-and-warn"
```

### Task 3: Docs (CLAUDE.md, README.md)

**Files:**
- Modify: `CLAUDE.md` (podman section)
- Modify: `README.md` (podman bullet, ~line 160)

- [x] **Step 1: CLAUDE.md**

In the `**The podman sandbox (\`agtbox/sandboxes/podman.py\`).**` paragraph, after the sentence about `derive_tz`, add:

```markdown
The codex harness declares `ports = (1455, 1457)` (its login callback server, which binds the container's loopback); on `cmd is None` `build_run_argv` appends `-p 127.0.0.1:<port>:<port>` per declared port, loopback-only, only when the host port probes free (otherwise warn and skip — never fail the launch). bwrap shares the network and ignores `ports`; setup/capture argv carries no publish flags. Whether a published port reaches a loopback-bound server over the macOS podman machine is unverified — if the Mac trial fails, the fallback is an in-container TCP relay fed by the same `ports` declaration (see the spec).
```

- [x] **Step 2: README.md**

After the `**Container sandbox (podman).**` bullet (the one starting "Container sandbox (podman)."), add a short paragraph:

```markdown
Under podman on macOS, `codex login`'s browser callback needs the login server published on the Mac's loopback, so `agtbox codex` publishes `127.0.0.1:1455` and `127.0.0.1:1457` to the container, loopback-only, whenever they are free on the host (a busy port prints a warning and launches without it). Under bwrap nothing is published — the network is shared, so the callback already reaches your browser. If the browser still cannot reach the callback under podman (published ports may not reach a loopback-bound server inside the container on the macOS VM), use `codex login --device-auth` instead, or report it — the fallback is an in-container relay.
```

- [x] **Step 3: Commit**

```bash
git add CLAUDE.md README.md
git commit -m "docs: codex login port publishing under podman"
```

### Task 4: Mac verification (user)

- [x] **Step 1:** On the Mac, on this branch: `git pull` (or copy the branch), then `./bin/agtbox.py codex -- login`. Copy the printed URL into the Mac browser and complete sign-in.
- [x] **Step 2:** Expected: the browser finishes at `http://127.0.0.1:1455/auth/callback` and the terminal prints `Successfully logged in`. If the browser shows `ERR_CONNECTION_REFUSED` (or the port is reassigned to 1457 — then also check `1457`), the plain publish cannot reach a loopback-bound server on your podman machine: stop here, report it, and we implement the in-container relay from the spec instead.
- [x] **Step 3:** If it works, say so; the branch is done (or open a PR, at your call).

## Self-review notes

- Spec coverage: goals (publish loopback-only codex ports ✓ Task 2, bwrap untouched ✓ Tasks 2/4, busy port never blocks launch ✓ Task 2), non-goals (no network layer ✓, run-only publishing ✓, relay deferred ✓ Task 4), docs ✓ Task 3, tests ✓ Tasks 1–2.
- `publish_args` is called only when `cmd is None` — setup/capture get no flags (Review Focus 4).
- TOCTOU accepted, documented in Review Focus 5 (not fixed by design).

## Amendment (2026-12-14): relay, not plain publish

The Mac trial failed (callback unreachable), so the implemented design is the spec's relay fallback: `publish_plan()` maps host 127.0.0.1:<port> → container port <port+10000>; `container/port-relay.py` is bind-mounted read-only (no image rebuild) and pre-launched via a `/bin/bash -c 'python3 … & exec "$@"'` wrapper. There is no same-port `-p` anymore; Task 2's test expectations for `publish_args` were superseded by `publish_plan`. 1457 was dropped after review: the callback URL is fixed to 127.0.0.1:1455 (a fresh container netns always takes 1455), so publishing 1457 bridged to nothing — Review I1. The plan's Review Focus #3 remains the gate: the Mac re-trial decides whether this ships.
