#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0
"""The bus load counter must match the frames that were on the wire."""
import random
import subprocess
import sys
import time

from common import (FRAME, busy_ns, check, finish, frame_bits, load, must,
                    open_can, random_frame, run)


def setup(bitrate):
    load(f"bitrate={bitrate}")
    for node in ("tvcan0", "tvcan1"):
        must("ip", "link", "add", node, "type", "tvcan")
        must("ip", "link", "set", node, "up")


def test_exact():
    """After the last frame, the counter is the sum of all durations."""
    setup(500000)
    check("0 before the first frame", busy_ns(), 0)
    sender, listener = open_can("tvcan0"), open_can("tvcan1")
    rng, want = random.Random(4), 0
    for _ in range(500):
        frame = random_frame(rng)
        sender.send(FRAME.pack(*frame))
        listener.recv(16)
        want += frame_bits(*frame) * 2000
    check("500 frames: exactly the sum of their durations", busy_ns(), want)
    time.sleep(0.1)
    check("an idle bus adds nothing", busy_ns(), want)
    must("rmmod", "tvcan")


def test_during_frame():
    """The counter grows with the time while a (slow) frame is sent."""
    setup(10000)
    sender = open_can("tvcan0")
    frame = (0x123, 8, bytes(8))
    duration = frame_bits(*frame) * 10**5  # over 10 ms
    before = time.monotonic_ns()
    sender.send(FRAME.pack(*frame))
    after = time.monotonic_ns()
    wrong = middle = last = 0
    while last < duration and time.monotonic_ns() < after + 10**9:
        t1 = time.monotonic_ns()
        value = busy_ns()
        t2 = time.monotonic_ns()
        # the frame started between `before` and `after`
        low, high = min(t1 - after, duration), min(t2 - before, duration)
        wrong += not max(low, last) <= value <= high
        middle += 0 < value < duration
        last = value
    check("follows the time during a frame", (wrong, middle > 10), (0, True))
    check("ends at the duration of the frame", last, duration)

    # The bus stays busy with a broken frame until its planned end.
    sender.send(FRAME.pack(*frame))
    must("ip", "link", "set", "tvcan0", "down")
    time.sleep(0.05)
    check("a broken frame counts as well", busy_ns(), 2 * duration)
    must("rmmod", "tvcan")


def test_full_bus():
    """Two nodes that always have frames waiting keep the bus at 100 %."""
    setup(500000)
    flood = ("import socket, sys, time\n"
             "s = socket.socket(socket.AF_CAN, socket.SOCK_RAW, 1)\n"
             "s.bind((sys.argv[1],))\n"
             "while True:\n"
             "    try: s.send(bytes([1, 0, 0, 0, 8]) + bytes(11))\n"
             "    except OSError: time.sleep(0.001)\n")
    senders = [subprocess.Popen([sys.executable, "-c", flood, node])
               for node in ("tvcan0", "tvcan1")]
    time.sleep(0.5)
    t1, b1, t2 = time.monotonic_ns(), busy_ns(), time.monotonic_ns()
    time.sleep(2)
    t3, b2, t4 = time.monotonic_ns(), busy_ns(), time.monotonic_ns()
    for process in senders:
        process.kill()
        process.wait()
    load_percent = 100 * (b2 - b1) / (t3 - t2)
    check("a full bus has 100 % load", load_percent > 99.5, True)
    check("the bus is never busy longer than the time that passed",
          b2 - b1 <= t4 - t1, True)
    print(f"     load {load_percent:.2f} %")
    must("rmmod", "tvcan")


def test_read_only():
    check("the counter cannot be set when loading",
          run("insmod", "tvcan.ko", "busy_ns=1").returncode != 0, True)
    load()
    try:
        with open("/sys/module/tvcan/parameters/busy_ns", "w") as f:
            f.write("1")
        written = True
    except OSError:
        written = False
    check("the counter cannot be written", (written, busy_ns()), (False, 0))
    must("rmmod", "tvcan")


def test_read_while_loading():
    """The file appears before the module is ready: reading must be safe."""
    reader = subprocess.Popen(
        ["sh", "-c", "while :; do "
         "read x < /sys/module/tvcan/parameters/busy_ns; done"],
        stderr=subprocess.DEVNULL)
    for _ in range(50):
        load()
        while run("rmmod", "tvcan").returncode:  # the reader has it open
            pass
    reader.kill()
    reader.wait()
    check("loaded 50 times while being read", busy_after_load(), 0)


def busy_after_load():
    load()
    value = busy_ns()
    must("rmmod", "tvcan")
    return value


def main():
    test_exact()
    test_during_frame()
    test_full_bus()
    test_read_only()
    test_read_while_loading()
    finish()


main()
