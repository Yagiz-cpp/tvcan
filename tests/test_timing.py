#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0
"""tvcan frames must take as long as they would on a real bus."""
import random
import socket
import struct
import subprocess
import sys
import time

from common import (FRAME, check, counter, finish, load, must, open_can,
                    received, run, send_error, send_wait)

SO_RCVBUFFORCE = 33
SO_TIMESTAMPNS = 35
SO_MEMINFO = 55


def frame_bits(can_id, length, data):
    """Bits on the wire. Written separately from frame_bits.c on purpose."""
    remote = bool(can_id & socket.CAN_RTR_FLAG)
    if can_id & socket.CAN_EFF_FLAG:
        ident = f"{can_id & 0x1FFFFFFF:029b}"
        bits = "0" + ident[:11] + "11" + ident[11:] + str(int(remote)) + "00"
    else:
        bits = "0" + f"{can_id & 0x7FF:011b}" + str(int(remote)) + "00"
    bits += f"{length:04b}"
    if not remote:
        bits += "".join(f"{byte:08b}" for byte in data[:length])

    # CRC as the remainder of a polynomial division
    rest = int(bits + "0" * 15, 2)
    for shift in range(len(bits) - 1, -1, -1):
        if rest >> (shift + 15) & 1:
            rest ^= 0xC599 << shift
    bits += f"{rest:015b}"

    stuffed = ""
    for bit in bits:
        stuffed += bit
        if stuffed[-5:] in ("00000", "11111"):
            stuffed += "1" if bit == "0" else "0"
    return len(stuffed) + 13


def random_frame(rng):
    can_id = rng.choice((rng.getrandbits(11),
                         rng.getrandbits(29) | socket.CAN_EFF_FLAG))
    if rng.random() < 0.1:
        can_id |= socket.CAN_RTR_FLAG
    # a small number of different bytes gives many stuff bits
    data = bytes(rng.choice((0x00, 0xFF, rng.getrandbits(8)))
                 for _ in range(8))
    return can_id, rng.randrange(9), data


def recv_time(s):
    """Receive one frame. Returns it and the kernel's timestamp in ns."""
    data, control, _, _ = s.recvmsg(16, 64)
    sec, nsec = struct.unpack("=qq", control[0][2])
    return data, sec * 10**9 + nsec


def setup(bitrate):
    load(f"bitrate={bitrate}")
    must("ip", "link", "add", "tvcan0", "type", "tvcan")
    must("ip", "link", "set", "tvcan0", "up")
    listener = open_can("tvcan0")
    listener.setsockopt(socket.SOL_SOCKET, SO_RCVBUFFORCE, 16 << 20)
    listener.setsockopt(socket.SOL_SOCKET, SO_TIMESTAMPNS, 1)
    return open_can("tvcan0"), listener


def test_bitrate(bitrate, count):
    sender, listener = setup(bitrate)
    rng = random.Random(1)
    frames = [random_frame(rng) for _ in range(count)]
    length = [frame_bits(*f) * 10**9 / bitrate for f in frames]

    # One frame at a time: it must never arrive early.
    early = 0
    for f, ns in list(zip(frames, length))[:200]:
        before = time.time_ns()
        sender.send(FRAME.pack(*f))
        early += recv_time(listener)[1] - before < ns
    check(f"{bitrate} bit/s: no single frame is early", early, 0)

    # Without a pause between them: the whole series must take the exact sum.
    for f in frames:
        send_wait(sender, FRAME.pack(*f))
    got = [recv_time(listener) for _ in frames]
    check(f"{bitrate} bit/s: {count} frames in order",
          [g[0] for g in got] == [FRAME.pack(*f) for f in frames], True)

    want = sum(length[1:])
    error = 100 * (got[-1][1] - got[0][1] - want) / want
    check(f"{bitrate} bit/s: total time within 0.5 %", abs(error) < 0.5, True)

    # Lateness of each frame, compared with the most punctual one.
    offsets, end = [], 0
    for (_, stamp), ns in zip(got, length):
        end += ns
        offsets.append(stamp - end)
    late = sorted((o - min(offsets)) / 1000 for o in offsets)
    print(f"     total time error {error:+.3f} %, lateness in us: "
          f"median {late[count // 2]:.1f}, 99 % {late[count * 99 // 100]:.1f}, "
          f"max {late[-1]:.1f}")
    must("rmmod", "tvcan")


def test_stop():
    """Turn off and unload while frames are waiting (slow bus)."""
    sender, listener = setup(10000)
    frame = FRAME.pack(0x123, 8, b"")

    errors = [send_error(sender, frame) for _ in range(60)]
    check("full queue is reported", errors[-1], "ENOBUFS")
    must("ip", "link", "set", "tvcan0", "down")
    sent, dropped = (counter("tvcan0", c) for c in ("tx_packets", "tx_dropped"))
    check("turning off drops waiting frames", dropped > 0, True)
    time.sleep(0.1)
    check("nothing is sent after that", counter("tvcan0", "tx_packets"), sent)
    memory = struct.unpack("=9I", sender.getsockopt(socket.SOL_SOCKET,
                                                    SO_MEMINFO, 36))
    check("all memory of the sender is released", memory[2], 0)

    must("ip", "link", "set", "tvcan0", "up")
    sender, listener = open_can("tvcan0"), open_can("tvcan0")
    sender.send(frame)
    check("works again after turning on", received(listener), [frame])

    for _ in range(30):
        sender.send(frame)
    must("rmmod", "tvcan")


def test_stress(qdisc):
    """Turn the interface off and on, then unload, while others are sending."""
    setup(1000000)
    # "noqueue" lets senders reach the driver even while it is being stopped
    must("tc", "qdisc", "replace", "dev", "tvcan0", "root", qdisc)
    flood = ("import socket\n"
             "s = socket.socket(socket.AF_CAN, socket.SOCK_RAW, 1)\n"
             "s.bind(('tvcan0',))\n"
             "while True:\n"
             "    try: s.send(bytes(16))\n"
             "    except OSError: pass\n")
    senders = [subprocess.Popen([sys.executable, "-c", flood])
               for _ in range(3)]
    time.sleep(0.3)
    stuck = late = 0
    for _ in range(100):
        must("ip", "link", "set", "tvcan0", "down")
        before = counter("tvcan0", "tx_packets")
        time.sleep(0.002)
        late += counter("tvcan0", "tx_packets") != before
        must("ip", "link", "set", "tvcan0", "up")
        before = counter("tvcan0", "tx_packets")
        time.sleep(0.01)
        stuck += counter("tvcan0", "tx_packets") == before
    check(f"{qdisc}: 100 times off and on under load, never stuck", stuck, 0)
    check(f"{qdisc}: nothing is sent while off", late, 0)
    must("rmmod", "tvcan")
    for process in senders:
        process.kill()


def main():
    for bitrate, count in ((125000, 1000), (500000, 4000), (1000000, 4000)):
        test_bitrate(bitrate, count)
    test_stop()
    test_stress("pfifo_fast")
    test_stress("noqueue")
    check("bitrate 0 is refused",
          "Invalid" in run("insmod", "tvcan.ko", "bitrate=0").stderr, True)
    finish()


main()
