#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0
"""tvcan must echo frames like a normal CAN interface."""
import socket
import struct
import time

from common import (FRAME, check, counter, finish, load, must, open_can,
                    received, run, send_error, send_wait)


def main():
    load()
    for ifname in ("tvcan0", "tvcan1"):
        must("ip", "link", "add", ifname, "type", "tvcan")

    frame = FRAME.pack(0x123, 3, b"\x11\x22\x33")
    longest = FRAME.pack(0x1ABCDEF0 | socket.CAN_EFF_FLAG, 8, b"ABCDEFGH")
    remote = FRAME.pack(0x321 | socket.CAN_RTR_FLAG, 8, b"")

    check("send while the interface is down",
          send_error(open_can("tvcan0"), frame), "ENETDOWN")

    for ifname in ("tvcan0", "tvcan1"):
        must("ip", "link", "set", ifname, "up")
    sender, listener = open_can("tvcan0"), open_can("tvcan0")
    other = open_can("tvcan1")

    # in the order of their priority, so that none overtakes another
    for data in (frame, remote, longest):
        sender.send(data)
    check("listener gets each frame once, unchanged, in order",
          received(listener), [frame, remote, longest])
    check("sender does not get its own frames", received(sender), [])
    check("tvcan1 receives the frames too", received(other),
          [frame, remote, longest])
    check("tx_packets", counter("tvcan0", "tx_packets"), 3)
    check("tx_bytes (a remote frame has no data)",
          counter("tvcan0", "tx_bytes"), 11)

    own = open_can("tvcan0", own=1)
    own.send(frame)
    check("sender gets its own frame if it asks", received(own), [frame])
    received(listener)

    open_can("tvcan0", loopback=0).send(frame)
    check("no echo if the sender turns it off", received(listener), [])

    sender.setsockopt(socket.SOL_CAN_RAW, socket.CAN_RAW_FD_FRAMES, 1)
    check("CAN FD frame is refused",
          send_error(sender, struct.pack("=IB3x64s", 0x123, 64, b"")) is None,
          False)
    check("CAN FD MTU is refused",
          run("ip", "link", "set", "tvcan1", "mtu", "72").returncode != 0, True)

    other.close()
    for i in range(20000):
        sender.send(FRAME.pack(0x100, 4, struct.pack("=I", i)))
        if listener.recv(16) != FRAME.pack(0x100, 4, struct.pack("=I", i)):
            check(f"frame {i} of 20000", "wrong", "right")
            break
    else:
        check("20000 frames, none lost or changed", True, True)

    # A packet socket reaches the driver without the checks of CAN sockets.
    ETH_P_CAN, ETH_P_CANXL = 0x000C, 0x000E
    raw = socket.socket(socket.AF_PACKET, socket.SOCK_RAW, 0)
    xl_frame = struct.pack("=IBBHI1s", 0x123, 0x80, 0, 1, 0, b"x")
    for name, proto, data, sent in (
            ("normal frame is accepted", ETH_P_CAN, frame, 1),
            ("frame with length 9 is dropped", ETH_P_CAN,
             FRAME.pack(0x123, 9, b""), 0),
            ("CAN XL frame is dropped", ETH_P_CANXL, xl_frame, 0)):
        before = [counter("tvcan0", c) for c in ("tx_packets", "tx_dropped")]
        raw.sendto(data, ("tvcan0", proto))
        time.sleep(0.01)
        after = [counter("tvcan0", c) for c in ("tx_packets", "tx_dropped")]
        check(f"packet socket: {name}",
              [a - b for a, b in zip(after, before)], [sent, 1 - sent])

    # A frame that is never freed keeps using up the sender's buffer, so
    # with a leak send() soon gets stuck.
    silent, error = open_can("tvcan0", loopback=0), None
    for i in range(20000):
        error = error or send_wait(silent, frame)
    check("20000 frames without echo, no leak", error, None)

    must("ip", "link", "del", "tvcan1")
    must("rmmod", "tvcan")
    check("unloading removes the interface",
          run("ip", "link", "show", "tvcan0").returncode != 0, True)

    finish()


main()
