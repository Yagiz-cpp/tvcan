# tvcan: timed virtual CAN

`tvcan` is a Linux kernel module for virtual CAN interfaces. Its goal is to
behave like a real CAN bus not only in *what* is delivered, but also in *when*.

The name stands for **timed virtual CAN**: `vcan`, the virtual CAN driver that
comes with Linux, plus a "t" for timed.

> **Status: early development.** The interfaces work, but the timing is not
> implemented yet. See [Roadmap](#roadmap).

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

## How it will work

Each virtual ECU gets its own interface, and all of them share one bus:

```
ECU A -- tvcan0 --\
ECU B -- tvcan1 ---+-- shared virtual bus
ECU C -- tvcan2 --/
```

1. ECUs hand their frames to their own interface.
2. When the bus is free, `tvcan` picks the waiting frame with the lowest ID.
3. It works out how long that frame takes, from its actual bits.
4. After that time the other ECUs receive the frame, and the next one starts.

Programs will not need any changes: `tvcan` uses SocketCAN, the normal Linux
interface for CAN, so tools like `candump` and `cansend` work as usual.

## Roadmap

| Stage | Content | State |
|---|---|---|
| 1 | Virtual interfaces that echo frames, like `vcan` | done |
| 2 | Frames take as long as on a real bus | planned |
| 3 | Several interfaces on one bus, with arbitration | planned |
| 4 | Bus load counter and flooding (DoS) experiments | planned |
| 5 | Comparison with a real CAN bus | planned |
| 6 | Error frames and CAN FD | optional |

**What works today:** a frame sent on `tvcan0` immediately reaches the other
programs listening on `tvcan0`. Interfaces are not connected to each other yet.
Only classical CAN is supported (up to 8 data bytes).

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
ip link set tvcan0 up

candump tvcan0 &
cansend tvcan0 123#112233
```

`candump` prints the frame that `cansend` sent. Type `exit` to leave; the
virtual machine and the loaded module are then gone.

Tested on Linux 6.18.7. It also compiles for 7.2.15 but has not been run there.

## Limits

- The timing will not be perfect. Linux timers are slightly late, and this
  delay will be measured and documented.
- `tvcan` does not model voltages, cables or electrical noise.
- Limiting the rate of `vcan` with the `tc` tool is an existing, simpler
  alternative, but it does not provide arbitration between separate ECUs.

## Files

| Path | Content |
|---|---|
| `tvcan.c` | The kernel module |
| `tests/` | Tests and the script that runs them in a virtual machine |
| `docs/asama0.md` | Survey of similar projects (in Turkish) |

## License

GPL-2.0, see [LICENSE](LICENSE).
