# A — Keep secrets out of process arguments and locate OpenCode data

An unattended launch should expose only the credentials selected for that
home and run. Projects can have other writers. The launcher and its temporary
files must stay independent of the working directory. Continue supporting
credentials stored directly in the private Agent Box home.

## One deleted temporary file per sandbox invocation

`Sandbox.with_env` in `sandboxes/base.py` writes the settings to a
`tempfile.TemporaryFile()`: already deleted, mode 0600, in the default temp
dir. The sandbox process inherits only its descriptor. There is nothing to
clean up, so nothing is left after a hangup or a hard kill, and an ordinary
launch still ends in `exec`. Don't put the file under `~/.agent-box`: on NFS,
deleting an open file leaves a `.nfsXXXX` file with the secrets on the server.

Use a new file for each invocation (skeleton, setup, run, locked wait and
install), built just before it so OpenCode's changes and the install's AGT_
variables are included. Never print the pairs. Leave the host PATH, loader
settings, HOME and Podman's connection environment alone.

Each sandbox supplies two small pieces, the file's content and the options
that read it. The options go just before the `--` that ends its own options.

| | Content | Options |
| --- | --- | --- |
| [Bubblewrap](https://manpages.debian.org/testing/bubblewrap/bwrap.1.en.html) | NUL-terminated `--setenv`, name, value | `--args FD` (after `--clearenv`) |
| [Podman](https://docs.podman.io/en/latest/markdown/podman-run.1.html#env-file-file) | `NAME=value` lines | `--env-file /dev/fd/FD` |

Podman's format is line based. A value with a line break would define a second
variable, and a trailing CR is dropped, so Podman refuses any value containing
a line break, with an error naming the variable and never its value. bwrap
passes them. Podman also rejects a single value over about 64 KB. An earlier
version decoded base64 JSON with the image's Python instead. It was dropped:
it left SIGPIPE ignored in the guest, capped the whole environment at about
48 KB and needed the image's Python on every start.

Python ignores SIGPIPE and SIGXFSZ, and exec passes that on, which breaks
pipelines in the sandbox. Reset both to their defaults before exec.
`subprocess` already does so on the other paths.

Test literal and inherited dummy tokens, spaces, quotes, equals signs, empty
strings, Unicode and newlines. Inspect the argv and failure output of every
launch path, the exact guest values, the exit status of an ordinary launch,
and the guest's ignored signals. Keep proxy inheritance in network backlog
item 2. macOS (`/dev/fd/N` with a remote engine) is still to be confirmed.

## Podman trust store

Use a fresh temporary build context containing only the trusted Containerfile
and a certs directory. Do this on first build and rebuild. Leave the checkout
untouched. Read every `.crt` in `~/.local/share/certs`, following symlinks (the
directory may be one too). An absent directory is fine.

A file may hold several certificates. Take only its CERTIFICATE blocks, so a
private key or other text beside them never reaches the image. Check each
block with the stdlib SSL loader: a single malformed one makes the image's
whole trust store unusable while the build still reports success. Write each
valid CA certificate as canonical PEM to its own file, named by its SHA-256.

Warn, by name and never with contents, about everything skipped: other
extensions, dangling links, non-regular or unreadable files, files without a
certificate, and blocks that aren't valid CA certificates. Skip dotfiles
silently. Import `ssl` only here, so a Python built without it still launches.

The suffix is our input convention. The guest chooses installation paths.
No distribution detection on the host is needed.

| Guest family | Trust store |
| --- | --- |
| [Debian trixie](https://manpages.debian.org/trixie/ca-certificates/update-ca-certificates.8.en.html) and [Ubuntu](https://ubuntu.com/server/docs/how-to/security/install-a-root-ca-certificate-in-the-trust-store/) | PEM `.crt` under `/usr/local/share/ca-certificates`, then `update-ca-certificates` |
| [Alpine](https://github.com/alpinelinux/ca-certificates/blob/master/update-ca.c) | Local certificates as `.crt` with the ca-certificates package |
| [Red Hat family](https://docs.redhat.com/en/documentation/red_hat_enterprise_linux/7/html/security_guide/sec-shared-system-certificates) | PEM accepted under `/etc/pki/ca-trust/source/anchors`, then `update-ca-trust` |
| [SUSE](https://documentation.suse.com/cloudnative/os-manager/1.8/en/installation/custom-certificate.html) | PEM under `/etc/pki/trust/anchors`, rename to `.pem` where required, then `update-ca-certificates` |
| [Arch](https://man.archlinux.org/man/update-ca-trust.8) | PEM under `/etc/ca-certificates/trust-source/anchors`, then `update-ca-trust` |

Implement only Debian today. Test an empty build, mixed files, links, bundles,
a key inside a .crt, a malformed block, and removing a certificate between builds. Verify Debian trusts the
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
  individual DB, sidecar or lock mounts that split this storage. Refuse links at
  managed database and sidecar paths before setup so the database stays
  on the filesystem selected for locking.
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
