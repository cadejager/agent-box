# A — Keep secrets out of process arguments and locate OpenCode data

An unattended launch should expose only the credentials selected for that
home and run. Projects can have other writers. The launcher and its temporary
files must stay independent of the working directory. Continue supporting
credentials stored directly in the private Agent Box home.

## One temporary file per sandbox invocation

Use one context manager in `sandboxes/base.py` for the lifetime of a private
temporary file. Each backend renders its own native input, just as each
renders mounts. There is no platform detection or fallback transport.

Create a fresh mode 0700 directory under host-only `~/.agent-box` after
preparation. Use an exclusive 0600 file, flush and rewind before spawning,
and clean up in a finally block. Never use the project, guest home or guest
tmp for this file. Use the same mechanism for the skeleton, setup, run,
locked wait and install. Build the final pairs immediately before each
invocation so OpenCode's changes and install-only AGT_ variables are included.
Leave host PATH, loader settings, HOME and the Podman connection environment
alone. Never print file contents, resolved pairs or the full failed command.

- [Bubblewrap](https://manpages.debian.org/testing/bubblewrap/bwrap.1.en.html)
  reads a file through `--args FD`. Put NUL-separated `--setenv`, name,
  value triples in the file with a final NUL. Retain `--clearenv` before
  `--args`. Pass only the open file's descriptor via `pass_fds`. This is
  how bwrap reads a temporary file, with no separate pipe implementation.
- [Podman](https://docs.podman.io/en/latest/markdown/podman-run.1.html#env-file-file)
  reads a local filename via `--env-file`, including with a remote engine.
  Its format is line based. Preserve empty, multiline and whitespace-sensitive
  values by writing a single internal AGT_ variable containing base64 of
  JSON pairs. In the Debian image use a fixed `/usr/bin/python3 -I -S -c`
  snippet to pop and decode it, update the environment and exec the original
  absolute command with its original arguments. Use this for every Podman
  invocation with pairs. The snippet contains no values. Check the extra
  interpreter startup cost and test image PATH, HOME and working directory.
  A mapping that hides the image's Python can prevent startup. Keep this
  dependency explicit. Encoding handles framing only. Podman inspection
  and processes in the guest remain within the user's trust boundary.

A successful host `exec` skips Python cleanup. Use the existing supervised
wait path for ordinary launches too, returning the same exit status. Keep
capture's stdin closed, preserve interactive TTY behavior and forward signals
as in the locked path. Close and unlink on failed spawn, setup failure,
normal exit and handled signals. A hard kill can leave a private file behind.
Check this tradeoff against the current exec behavior in a real terminal
before merging. Keep proxy inheritance in network backlog item 2.

Test literal and inherited dummy tokens, spaces, quotes, equals signs, empty
strings, Unicode and newlines. Inspect actual argv, failure output, file
modes, exact guest values, unrelated host variables and cleanup across all
launch paths. Verify no values reach the outer process via new host env
settings. Check Ctrl-C, TERM, HUP, child failures and locked cleanup.

## Podman trust store

Use a fresh temporary build context containing only the trusted Containerfile
and a certs directory. Do this on first build and rebuild. Leave the checkout
untouched. Accept one PEM X.509 CA certificate per visible regular `.crt`
from `~/.local/share/certs`. An absent directory is fine. Skip links, devices,
directories and other extensions. Open without following links and check
the opened file. Require one complete CERTIFICATE block, strict base64 and
only whitespace outside it. Validate with the stdlib SSL certificate loader
and stage only the certificate. Fail on a malformed or unreadable candidate
with its name, never its contents. Never stage a key or a cert/key bundle.

The suffix is our input convention. The guest chooses installation paths.
No distribution detection on the host is needed.

| Guest family | Trust store |
| --- | --- |
| [Debian trixie](https://manpages.debian.org/trixie/ca-certificates/update-ca-certificates.8.en.html) and [Ubuntu](https://ubuntu.com/server/docs/how-to/security/install-a-root-ca-certificate-in-the-trust-store/) | PEM `.crt` under `/usr/local/share/ca-certificates`, then `update-ca-certificates` |
| [Alpine](https://github.com/alpinelinux/ca-certificates/blob/master/update-ca.c) | Local certificates as `.crt` with the ca-certificates package |
| [Red Hat family](https://docs.redhat.com/en/documentation/red_hat_enterprise_linux/7/html/security_guide/sec-shared-system-certificates) | PEM accepted under `/etc/pki/ca-trust/source/anchors`, then `update-ca-trust` |
| [SUSE](https://documentation.suse.com/cloudnative/os-manager/1.8/en/installation/custom-certificate.html) | PEM under `/etc/pki/trust/anchors`, rename to `.pem` where required, then `update-ca-certificates` |
| [Arch](https://man.archlinux.org/man/update-ca-trust.8) | PEM under `/etc/ca-certificates/trust-source/anchors`, then `update-ca-trust` |

Implement only Debian today. Test an empty build, mixed files, a key inside
a .crt, and removing a certificate between builds. Verify Debian trusts the
test CA after building. bwrap continues to use the host trust store.

## OpenCode directory mappings

Keep the existing layout choice. Resolve the sandbox data directory
`$HOME/.local/share/opencode` through the deepest matching destination in
the final run mounts. Reuse the planner's component-aware lookup. Append
the relative suffix to the bind source and walk it without following links.
Only create missing directories below writable mappings. Reject an unusable
or read-only storage location before setup. Resolve `projects` independently
when using the per-project layout. Never place a lock in the shadowed home.

- Local or unknown filesystem at the data directory keeps the shared DB.
  A nested projects mount alone does not move that DB.
- Network data uses the existing project ID and relative database name.
  Place the lock, path record and reported host DB path in the resolved
  projects directory. Hold the lock through setup and child exit. Reject
  individual DB, sidecar or lock mounts that split this storage.
- Preserve existing OPENCODE_DB behavior for unmapped homes. For redirected
  data, refuse explicit DB or XDG data overrides that would make the chosen
  path ambiguous. Do not add routing for arbitrary env paths. Explain how
  to map the directory instead. Leave other harnesses unaffected.
- Sharing only `~/.config/opencode` needs no database changes. A writable
  config bind exposes settings to edits, including service-disable setup.
  An independently launched host OpenCode does not participate in our lock.

Test ordinary homes, config-only mappings, both local/network directions,
nested projects, two homes contending on the same project, read-only and
symlink failures, env conflicts and the existing signal tests. Confirm the
installed CLI writes its database where the launcher reports it. Deliver
the environment transport, cert staging and locking as independent changes.
