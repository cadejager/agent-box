# Device forwarding

Status: proposed, waiting for Chris's approval.

## Why

An agent in the sandbox should be able to start, stop and reconfigure its own
LLM server on the GPU, instead of depending on one outside the sandbox that
Chris has to restart. TODO.md item 3 has the earlier notes.

## Goals

- A config list of devices, handed to the sandbox's own device option.
- The same config for bubblewrap and podman on Linux.
- Nothing forwarded unless the config lists it.

Not goals: macOS and Apple Container; GPU drivers in the podman image;
installing or running an LLM server for the agent; checking that a device works.

## Decisions (Chris)

- Linux only. Only bubblewrap gets a real GPU test for now, because the podman
  image has no drivers.
- `/sys` is not mounted automatically: we can't know what every device needs, so
  it goes in the project config as an ordinary read-only mount.
- Devices are passed on as written, whether or not they work.

## Approaches

1. **A `devices` list (proposed).** Agent Box writes each entry as bubblewrap's
   `--dev-bind` or podman's `--device`. One config works in both sandboxes.
2. **Raw sandbox arguments in the config.** The most flexible, but each sandbox
   needs its own list, and any option could be passed, including ones that turn
   the isolation off.
3. **A checked device mount kind** (only under `/dev`, with the matching `/sys`
   parts added). Rejected: more rules than wanted, and it can't cover every device.

## Design

A new top-level key in the host and project config files:

    "devices": ["/dev/dri/renderD128"],
    "mounts": {"rw": [], "ro": [{"dst": "/sys", "src": "/sys"}]}

- `agtbox.py config -d DEVICE` adds one (repeatable), with the usual preview and
  confirmation. The report gets a `devices:` line.
- Host and project lists are combined; a repeated entry is passed once.
- Entries are non-empty strings without a null byte. No `~`, no symlink
  resolving, no existence check: a missing device stops the launch with the
  sandbox's own error.
- bubblewrap: `--dev-bind X X`, after all the mounts so it lands inside the new
  `/dev`.
- podman: `--device X`, plus `--group-add keep-groups` when any device is listed.
  Without it, a device opened through a group (`render`, `video`) is refused.
  Values only podman understands (`nvidia.com/gpu=all`, `/dev/a:/dev/b`) work
  there and fail under bubblewrap.
- The toolchain install gets no devices.

**One check stays:** the block list applies to entries that are paths.
Under bubblewrap, `--dev-bind` on an ordinary folder is a writable mount, so
without this a `devices` entry of `~` would expose the whole real home.

## Security

Off by default. GPU drivers are a large kernel attack surface, so a listed
device weakens the sandbox for that project. Mounting `/sys` shows the agent
hardware details; it is read-only. README says both.

## Tested on the Raspberry Pi (bubblewrap 0.12.0, podman 5.4.2)

- Vulkan under bubblewrap finds the GPU with `--dev-bind` and `/sys`. Without
  `/sys` it silently uses the CPU.
- `config -r /sys` is already accepted, and the same mount works under podman,
  which shows its own read-only `/sys` anyway.
- podman opens the GPU device; a device needing a group opens only with
  `keep-groups`.
- Not tested: running a model, and any AMD or NVIDIA GPU.

## Tests

- Unit: config parsing, combining the lists, the block check, `-d`, the report,
  and the arguments of both sandboxes.
- By hand: `vulkaninfo` under bubblewrap on the Pi, opening the device under
  podman, then `llama-server` on Chris's Ryzen 7840U.

README gets a short GPU example, and TODO.md item 3 is removed.
