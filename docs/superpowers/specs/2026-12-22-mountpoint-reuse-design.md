# B — Reuse a home as projects and mount types change

A user can stop a run, narrow a mount or switch from a parent project to
a child, and start again. Keep the existing configuration format. No
placeholder database or migration command is required.

## Source policy

Add an internal boolean to Mount, default false, indicating that preparation
supplies a missing source. Set it only on the arch home, private tmp and
bwrap passwd/group overlays. Replace the broad missing-source exemption
under own_roots. Preserve override selection before existence checks.
Missing user rw sources fail and missing ro sources warn and drop, even in
managed storage. A dropped winner never revives a lower mount.

## Destination policy

Plan from the nearest parent bind and the effective source type. Walk the
host path without following links. Only the active arch home and its private
tmp are eligible for automatic repair. Exclude the host control directory,
external mappings and shared project sources. Check the actual backing
location, not just the sandbox destination. Missing skill directories may
still be created as today. The skill itself remains a read-only bind.

| Existing object | Requested state | Action inside managed storage |
| --- | --- | --- |
| Missing | Directory or file | Create at 0700 or 0400 respectively |
| Correct type | Same type | Keep it and its contents |
| Owner's old 0500 directory | Needed as parent for creation | Change just that parent to 0700 |
| Empty regular file | Directory | Replace with a 0700 directory |
| Empty directory | Regular file | Replace with a 0400 file |
| Nonempty object of wrong type, link or special file | Any replacement | Stop and name both paths |

Apply the empty-file rule to an intermediate component that must become a
directory too. Never clear a tree to make it empty. Outside managed storage
report type conflicts and leave existing objects untouched. Keep bwrap's
ephemeral parent modes unchanged.

No provenance record means an empty user-created file or directory in the
managed home can be replaced too. New writable placeholders may collect
writes while a mount is absent. Explain both tradeoffs in the README and
update the bundled skill. Never silently discard accumulated data.

## Planning and execution

Extend the plan's creation records with the operation and expected object
type. Preview creates, permission changes and replacements in parent-first
order, deduplicating shared parents. A planned replacement of a file by a
directory gives the planner an empty subtree for subsequent checks. Keep
config read-only until confirmation and defer all filesystem repair until
launch. Harness-specific skills remain launch-only.

Rewalk parents and recheck type, ownership and emptiness immediately before
each operation. Use no-follow operations, exclusive creation and rmdir for
empty directories. Refuse unexpected changes and report the conflicting
path. Avoid chmod on links or replacing multiply linked files. A check and
unlink of a file cannot be atomic against another writer. Restrict repairs
to private storage and document that active writers must be stopped during
type changes. Never run recursive chmod or deletion.

## Acceptance

First test source handling independently. Then run consecutive preparations
with one disposable home as an ordinary user. Cover parent then child, child
then parent, a legacy 0500 parent, sibling mounts, both type changes, an
intermediate file, preview without mutations, and a conflict introduced
after planning. Assert nonempty files, populated directories, links, FIFOs
and external project objects survive. Repeat the parent/child case through
a real bwrap launch in step D.
