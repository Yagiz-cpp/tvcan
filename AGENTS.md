# Working in this repository

Orientation for engineers and AI coding agents. The [README](README.md) is the
user guide and explains the concepts (shared bus, arbitration, bus load);
[`docs/architecture.md`](docs/architecture.md) explains the kernel code itself.
Read that before changing behaviour.

## Safety

- `tvcan` is a **Linux kernel module**. A bug in it can crash or corrupt the
  whole system. **Load it (`insmod`/`modprobe`) only inside a throwaway virtual
  machine, never on your own computer.** The `make` targets below load it in a VM
  for you; do not `insmod tvcan.ko` on the host.
- Classical CAN only (up to 8 data bytes, `CAN_MTU`). CAN FD and error frames are
  out of scope for now (roadmap stage 6).

## Build, test, lint

```sh
make KVER=<version>                 # build tvcan.ko for /lib/modules/<version>/build
make unittest                       # frame_bits only, as a normal program (ASan/UBSan), no VM
make vmtest KVER=<version>          # build, then run all tests in a throwaway VM
make vmtest KVER=<version> TESTS="echo bus"   # only some test groups
make flood KVER=<version>           # the flooding experiment, in a VM
```

`<version>` is a kernel whose build tree and `/boot/vmlinuz-<version>` your user
can read, e.g. `uname -r`. The VM targets need QEMU,
[virtme-ng](https://github.com/arighi/virtme-ng), Python 3 and can-utils. Run
`make unittest` and `make vmtest` before proposing a change; `make flood` when
you touch timing or arbitration. The code follows the Linux kernel coding style
(tabs, in-tree conventions); it is modelled on the in-tree `vcan` and `vxcan`
drivers.

## Source map

| Path | Content |
|---|---|
| `tvcan_main.c` | The driver: the net_device ops, the one shared bus, the hrtimer that times frames, arbitration, and the `busy_ns` counter |
| `frame_bits.c` / `frame_bits.h` | How many bit times a frame occupies the wire (bit stuffing + CRC-15) and its `arbitration_key` |
| `Makefile` | Kbuild wrapper and the `unittest`/`vmtest`/`flood` targets |
| `tests/` | Python tests run in the VM, plus `run_vm.sh` and the C unit test |
| `docs/asama0.md` | Survey of similar projects (Turkish) |

Tests: `tests/common.py` has the shared helpers; `test_echo`, `test_timing`,
`test_bus`, `test_load` are the VM groups; `test_flood.py` is the experiment;
`test_frame_bits.c` unit-tests `frame_bits` on the host. `tests/run_vm.sh` boots
the VM and runs the chosen groups.

## How it fits together

One `struct tvcan_node` per interface; all running nodes are on one global
`tvcan_bus`, protected by a single spinlock. A frame's life: `tvcan_xmit` queues
it on its node → `tvcan_start_next` picks the lowest-key frame that was already
waiting → the `hrtimer` fires at the frame's end → `tvcan_finish` delivers it to
every other node and starts the next one. See
[`docs/architecture.md`](docs/architecture.md) for the details and the locking.

## Conventions

- Comments and identifiers in **English**; every file starts with
  `// SPDX-License-Identifier: GPL-2.0`.
- Everything that touches the bus or a node's `waiting` queue must hold
  `tvcan_bus.lock`. The timer runs in soft context (`*_SOFT`) so it takes the
  same `spin_lock_bh`.
- A frame is delivered only after its full duration **and** the 3-bit gap; the
  duration comes from `frame_bits`, never a fixed guess.
- Keep the README (especially *Limits* and the roadmap table), the C unit test
  and the VM tests in step with any change.
- Do not claim timing precision that was not measured; state the measured jitter,
  as the README does.

## What must not enter git

Excluded on purpose (`.gitignore`); do not commit them:

- Build output: `*.ko`, `*.o`, `*.mod*`, `.*.cmd`, `Module.symvers`,
  `modules.order`, `tests/test_frame_bits`.
- `/prototip/` — local user-space experiments; `/linux/` and VM images.
- The private `CLAUDE.md`.
