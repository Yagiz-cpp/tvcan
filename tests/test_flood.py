#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0
"""How long do the frames of normal nodes wait while one node floods the bus?

This is an experiment that prints a table, not a pass/fail test.
"""
import multiprocessing
import socket
import struct
import time

from common import (FRAME, busy_ns, counter, finish, load, must,
                    open_can)

SECONDS = 5
NORMAL = {0x100: 0.010, 0x200: 0.020, 0x400: 0.050}  # ID: period in seconds
ATTACKS = [  # name, ID, period (0: always has frames waiting)
    ("No attack", None, None),
    ("000 every 1000 us", 0x000, 0.001),
    ("000 every 300 us", 0x000, 0.0003),
    ("000 nonstop", 0x000, 0),
    ("7ff nonstop", 0x7FF, 0),
]
SO_RCVBUFFORCE = 33
SO_TIMESTAMPNS = 35


def send_periodically(node, can_id, period, start, count, result):
    """One ECU. Each frame carries the time at which it was created."""
    s = open_can(node)
    refused = 0
    for n in range(count):
        time.sleep(max(0, start + n * period - time.monotonic()))
        try:
            s.send(FRAME.pack(can_id, 8, struct.pack("=q", time.time_ns())))
        except OSError:  # queue full
            refused += 1
    result.value = refused


def attack(node, can_id, period):
    s = open_can(node)
    frame = FRAME.pack(can_id, 8, bytes(8))
    due = time.monotonic()
    while True:
        due += period
        time.sleep(max(0, due - time.monotonic()))
        try:
            s.send(frame)
        except OSError:
            time.sleep(0.0005)


def spawn(function, *args):
    # "fork": a new Python would import common.py again and clear the log
    process = multiprocessing.get_context("fork").Process(
        target=function, args=args, daemon=True)
    process.start()
    return process


def experiment(name, attack_id, attack_period):
    load()
    nodes = [f"tvcan{i}" for i in range(len(NORMAL) + 2)]
    for node in nodes:
        must("ip", "link", "add", node, "type", "tvcan")
        must("ip", "link", "set", node, "up")

    # The listener asks the kernel for the normal IDs only.
    listener = open_can(nodes[-1])
    listener.setsockopt(socket.SOL_CAN_RAW, socket.CAN_RAW_FILTER, b"".join(
        struct.pack("=II", can_id, 0x7FF) for can_id in NORMAL))
    listener.setsockopt(socket.SOL_SOCKET, SO_RCVBUFFORCE, 16 << 20)
    listener.setsockopt(socket.SOL_SOCKET, SO_TIMESTAMPNS, 1)

    attacker = None
    if attack_id is not None:
        attacker = spawn(attack, nodes[-2], attack_id, attack_period)
    start = time.monotonic() + 1
    created = {i: round(SECONDS / p) for i, p in NORMAL.items()}
    refused = [multiprocessing.Value("i") for _ in NORMAL]
    senders = [spawn(send_periodically, node, i, p, start, created[i], result)
               for node, (i, p), result in zip(nodes, NORMAL.items(), refused)]

    time.sleep(start - time.monotonic())
    t1, b1 = time.monotonic_ns(), busy_ns()
    time.sleep(SECONDS)
    t2, b2 = time.monotonic_ns(), busy_ns()

    # Only what arrived until now counts, not what is sent after the attack.
    delays = {i: [] for i in NORMAL}
    listener.setblocking(False)
    try:
        while True:
            data, control, _, _ = listener.recvmsg(16, 64)
            sec, nsec = struct.unpack("=qq", control[0][2])
            can_id, _, payload = FRAME.unpack(data)
            sent = struct.unpack("=q", payload)[0]
            delays[can_id].append((sec * 10**9 + nsec - sent) / 1e6)
    except BlockingIOError:
        pass
    attack_frames = counter(nodes[-2], "tx_packets")
    if attacker:
        attacker.kill()
        attacker.join()
    for process in senders:
        process.join()

    print(f"\n{name}: bus load {100 * (b2 - b1) / (t2 - t1):.1f} %, "
          f"{attack_frames} attack frames in total")
    print("   ID  created  arrived  refused   avg delay   max delay")
    for (can_id, values), lost in zip(delays.items(), refused):
        times = ("      never       never" if not values else
                 f"{sum(values) / len(values):8.2f} ms {max(values):8.2f} ms")
        print(f"  {can_id:03x} {created[can_id]:8} {len(values):8} "
              f"{lost.value:8} {times}")
    must("rmmod", "tvcan")


def main():
    print(f"500000 bit/s, 8-byte frames, {SECONDS} seconds each")
    for args in ATTACKS:
        experiment(*args)
    finish()


main()
