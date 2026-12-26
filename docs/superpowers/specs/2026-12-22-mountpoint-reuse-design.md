# B — Reuse a home as projects and mount types change

A user can stop a run, narrow a mount or switch from a parent project to
a child, and start again. Keep the existing configuration format. Agent Box
never changes or deletes a leftover mountpoint: it stops and says what to do.

## Source policy

Add an internal boolean to Mount, default false, indicating that preparation
supplies a missing source. Set it only on the arch home, private tmp and
bwrap passwd/group overlays. Replace the broad missing-source exemption
under own_roots. Preserve override selection before existence checks.
Missing user rw sources fail and missing ro sources warn and drop, even in
managed storage. A dropped winner never revives a lower mount.

## Destination policy

New directory mountpoints in Agent Box's own storage (the arch home and its
private tmp) are 0700, so a later mount can create its own mountpoint inside
one. New file mountpoints stay 0400. The tradeoff: writes to a leftover
directory while its mount is absent land in the Agent Box home. Say so in the
README and the bundled skill. bwrap's ephemeral parent dirs keep their mode.

Walk the host path under the nearest parent bind without following links, as
before. For an existing mountpoint:

| Existing object | Action |
| --- | --- |
| Directory for a directory, or any non-directory for a non-directory | Use it as it is (bwrap can bind a file or socket over any non-directory) |
| Directory where a file is needed, or the reverse | Stop, name the path and both types, and say to remove a leftover |
| Parent we can't create the mountpoint in, such as an old 0500 placeholder | Stop and give the exact `chmod 700` command |

There is no automatic repair. An earlier version replaced empty leftovers of
the wrong type. The host can't see that another running sandbox has something
mounted there, and removing a mountpoint detaches that mount: launching one
project took a directory away from another project's live session. An old 0500
placeholder needs one `chmod` by hand.

## Acceptance

Test source handling independently. Then launch repeatedly with one home:
parent then child, child then parent, an old 0500 parent one and two levels
up, sibling mounts, both type conflicts and a socket. Assert that a refusal
changes nothing on disk. Repeat the parent/child case through
a real bwrap launch in step D.
