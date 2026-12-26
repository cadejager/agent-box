# D — Validation, documentation and a real Linux smoke test

## Runtime and configuration

Require Python 3.11 or newer on the host. Run CI on 3.11 and 3.13. Check the
version at the common CLI entry before discovery, with an actionable message
for older interpreters. Cover the shim and module entry points. The guest
Python used by installer helpers is independent. Test the version decision
with injected tuples so no second interpreter is needed.

Use one stdlib JSON decoder helper for configuration reads, including
`resolve_change` when preserving the user's other fields. An
`object_pairs_hook` accumulates a dict and raises ValueError on the first
repeated key, including nested objects. Report the file and key without
values. Reject NUL in paths in the common expansion helper before filesystem
calls. Keep normal JSON syntax diagnostics and the existing schema. Test
duplicate block, mounts.rw, src and dst keys, invalid paths, repeated names
in separate objects, and refusal to rewrite a bad file.

Keep diagnostics small. For ordinary OS or subprocess failures report the
operation, relevant path and OS error or return code without dumping argv.
Name an invalid `env` entry by its variable name only, since the entry may
hold a secret.
Preserve signal and harness status handling and let programming errors
surface. Avoid a general exception framework.

## One standard Linux job

Pin the existing workflow to `ubuntu-26.04` (24.04 blocks unprivileged user
namespaces for bwrap) and use setup-python with a `3.11` and `3.13` matrix.
Run pinned Ruff once and the unittest suite on both. Add a final real
Bubblewrap step in the same job. Use the standard VM runner without
a job container, larger runner, secrets, or paid services. Public repos
get free standard runners. Private repos consume the plan's included
minutes, so keep the existing triggers and a short timeout.
See [GitHub billing](https://docs.github.com/en/billing/concepts/product-billing/github-actions)
and [runner images](https://docs.github.com/en/actions/reference/runners/github-hosted-runners).
Pinning avoids an automatic OS transition while testing namespace support.
[Runner image reports](https://github.com/actions/runner-images/issues/14748)
show why the actual bwrap invocation matters.

1. Use the system bwrap or install the Ubuntu bubblewrap package with apt.
   Only package installation needs sudo. Never run the test as root, change
   sysctls, unload AppArmor profiles or grant elevated privileges to PR code.
2. No probe and no skip: a sandbox that can't start fails the job, with
   bwrap's own error in the output. A skipped test would leave the job green
   while testing nothing.
3. Use a separate opt-in unittest module outside normal discovery. Invoke
   the trusted shim by absolute path with a disposable HOME and synthetic
   credentials only. Seed the arch-specific core stamp so `bash` launches
   require no Node, npm, external account or release downloads.
4. Run `config -s bwrap -y` then `bash -s bwrap -- -c ...` for a parent
   and then a child project using the same home. Assert cwd, persistent
   home writes, writable project, readable but unwritable extra ro mount,
   hidden dummy host SSH key, absent unlisted env, exact allowlisted
   dummy value (with a line break under bwrap), and propagation of a nonzero shell status. Check the
   corresponding host files after exit. Clean only test-owned paths,
   including the exact per-home tmp leaf. Set the umask, since the launcher
   refuses a group-writable home. Under Podman, use a one-line value, check
   that a line break is refused with a clear error, and require the image to
   exist already so the test never builds one without the user's certificates.
5. Document the same invocation locally. Keep real rootless Podman tests
   opt-in locally, including image build and remote path sharing. No
   routine live installer downloads in CI.

## Documentation and delivery

Land validation tests with their implementation, then switch the Python
baseline and trial the smoke test. Correct README and CLAUDE.md permissions
as the code changes. New base, arch and tmp levels start at 0700. Existing
levels must be user-owned real directories without group/world write bits.
Launch restores the arch root to 0700 after skel. Existing .ssh is checked
for type and links without resetting its mode. Describe the step B mountpoint
rules separately. Keep CLAUDE.md pruning for Claude Code. Defer the short
README introduction until stabilization and the proxy text to network item 2.
