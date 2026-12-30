# tvcan: timed virtual CAN

`tvcan` is a Linux kernel module for virtual CAN interfaces. Its goal is to
behave like a real CAN bus not only in *what* is delivered, but also in *when*.

The name stands for **timed virtual CAN**: `vcan`, the virtual CAN driver that
comes with Linux, plus a "t" for timed.

> **Status: early development.** Frame timing, arbitration on a shared
> bus and a bus load counter work, but nothing has been compared with a real bus
> yet. See
> [Roadmap](#roadmap).

## Why?

CAN is the network that the control units (ECUs) in a car use to talk to each
other. Linux can already create a virtual CAN interface with `vcan`, which is
great for testing software without hardware. But `vcan` delivers every frame
immediately, and a real bus does not:

- **Every frame takes time.** At 500 kbit/s, a frame with 8 data bytes occupies
  the wire for about 0.22 to 0.27 ms, depending on its content.
- **Only one frame fits on the wire at a time.** All others have to wait.
- **The lowest identifier goes first.** If several ECUs want to send, the frame
  with the lowest ID wins. This is called arbitration.

So a `vcan` interface has no bus speed that could be used up. Effects such as a
busy bus, delayed messages, or an attacker blocking everyone else by flooding
the bus with ID `000` do not show up realistically.

## How it works

Each virtual ECU gets its own interface, and all of them share one bus:

```
ECU A -- tvcan0 --\
ECU B -- tvcan1 ---+-- shared virtual bus
ECU C -- tvcan2 --/
```

1. ECUs hand their frames to their own interface.
2. When the bus is free, `tvcan` picks the waiting frame with the lowest ID.
3. It calculates how long that frame takes, from its actual bits.
4. After that time the other ECUs receive the frame, and the next one starts.

Programs do not need any changes: `tvcan` uses SocketCAN, the normal Linux
interface for CAN, so tools like `candump` and `cansend` work as usual.

## Roadmap

| Stage | Content | State |
|---|---|---|
| 1 | Virtual interfaces that echo frames, like `vcan` | done |
| 2 | Frames take as long as calculated for a real bus | done |
| 3 | Several interfaces on one bus, with arbitration | done |
| 4 | Bus load counter and flooding (DoS) experiments | done |
| 5 | Comparison with a real CAN bus | planned |
| 6 | Error frames and CAN FD | optional |

**What works today:** all `tvcan` interfaces share one bus. If one ECU has
several frames waiting, its lowest ID also goes first. Only classical CAN is
supported (up to 8 data bytes).

## Try it

**Load the module only in a virtual machine.** A bug in a kernel module can
crash the whole system.

You need QEMU, [virtme-ng](https://github.com/arighi/virtme-ng), Python 3,
can-utils, and a kernel in `/boot` that your user can read, with its headers.
Replace `<version>` with that kernel's version, for example the output of
`uname -r`.

Build the module and run the automatic tests in a temporary virtual machine:

```sh
make vmtest KVER=<version>
```

`make unittest` checks only the frame length calculation, without a virtual
machine.

To try it by hand, build it and open a shell in a virtual machine:

```sh
make KVER=<version>
vng -r /boot/vmlinuz-<version> --user root
```

Then, **inside the virtual machine**:

```sh
modprobe -a can-raw can-dev
insmod tvcan.ko
ip link add tvcan0 type tvcan
ip link add tvcan1 type tvcan
ip link set tvcan0 up
ip link set tvcan1 up

candump tvcan1 &
cansend tvcan0 123#112233
```

The bus speed is 500 kbit/s. To change it, load the module with, for example,
`insmod tvcan.ko bitrate=125000`.

`candump` prints the frame that `cansend` sent from the other interface. Type `exit` to leave; the
virtual machine and the loaded module are then gone.

Tested on Linux 6.18.7. It also compiles for 7.2.15 but has not been run there.

## Bus load

This file contains how long the bus has been busy since the module was loaded,
in nanoseconds:

```sh
cat /sys/module/tvcan/parameters/busy_ns
```

The load is the increase divided by the time that passed. For example, 500000000
more after one second means that the bus was busy half of the time, a load of
50 %. The 3-bit gap after each frame counts as busy, so a full bus reaches 100 %.

## What does a flooding attack do?

`make flood KVER=<version>` runs an experiment in a virtual machine. Three normal
nodes send the IDs `100`, `200` and `400` every 10, 20 and 50 ms, while another
node attacks. All frames have 8 data bytes, and the bus runs at 500 kbit/s. The
delay is the time from creating a frame until another node receives it.

Results of one run of 5 seconds per attack:

| Attack | Bus load | Average delay of `100` / `200` / `400` |
|---|---|---|
| none | 3.9 % | 0.31 / 0.41 / 0.51 ms |
| `000` every 1 ms | 29.3 % | 0.28 / 0.40 / 0.51 ms |
| `000` every 0.3 ms | 88.6 % | 0.50 / 1.32 / 2.20 ms |
| `000` nonstop | 100.0 % | no frame arrived |
| `7ff` nonstop | 100.0 % | 0.37 / 0.59 / 0.69 ms |

The last two rows have the same load but opposite results: `000` wins every
arbitration, and `7ff` loses every one. An attacker with a high ID can only make
others wait for the frame that is already on the wire. The bus load alone
therefore does not show whether an attack blocks the other nodes.

On a real bus, the result may differ: there are no acknowledgements or bus errors
here (see below).

## Limits

- The timing is not perfect, because Linux timers are slightly late. In one
  test run in a virtual machine with 4000 frames at 500 kbit/s, half of the
  frames were at most 1.3 us late, 99 % at most 22 us, and the worst 98 us.
  Other runs reached about 240 us. The delays do not add up: the total time was
  within 0.01 % of the calculated value. This was not compared with a real bus.
- A frame is delivered after the 3-bit gap that follows it, not before.
- There are no acknowledgements or bus errors. A node that is alone on the bus
  can send, and two nodes may use the same ID, unlike on a real bus.
- There is only one bus. All `tvcan` interfaces are connected to it, even if they
  are moved to another network namespace, for example into a container. New
  interfaces can only be created outside of such namespaces.
- An interface sorts up to 32 waiting frames by ID. Up to 10 further frames wait
  in front of it in the order they were sent.
- `tvcan` does not model voltages, cables or electrical noise.
- Limiting the rate of `vcan` with the `tc` tool is an existing, simpler
  alternative, but it does not provide arbitration between separate ECUs.

## Files

| Path | Content |
|---|---|
| `tvcan_main.c` | The interfaces and the shared bus |
| `frame_bits.c` | Frame length on the wire and priority |
| `tests/` | Tests, the flooding experiment (`test_flood.py`) and the script that runs them in a virtual machine |
| `docs/asama0.md` | Survey of similar projects (in Turkish) |

## License

GPL-2.0, see [LICENSE](LICENSE).
