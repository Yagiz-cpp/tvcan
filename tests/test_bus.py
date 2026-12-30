#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0
"""All tvcan interfaces must share one bus with arbitration."""
import random
import socket
import struct
import subprocess
import sys
import threading
import time

from common import (FRAME, check, counter, finish, frame_bits, load, must,
                    open_can, random_frame, received, run, send_wait)

NODES = ["tvcan0", "tvcan1", "tvcan2", "tvcan3"]
SO_RCVBUFFORCE = 33
SO_TIMESTAMPNS = 35


def setup(bitrate):
    load(f"bitrate={bitrate}")
    for node in NODES:
        must("ip", "link", "add", node, "type", "tvcan")
        must("ip", "link", "set", node, "up")


def listen(node):
    s = open_can(node)
    s.setsockopt(socket.SOL_SOCKET, SO_RCVBUFFORCE, 16 << 20)
    return s


def wire_order(can_id):
    """The arbitration bits as text: "0" sorts before "1", as on the wire."""
    remote = "1" if can_id & socket.CAN_RTR_FLAG else "0"
    if can_id & socket.CAN_EFF_FLAG:
        ident = f"{can_id & 0x1FFFFFFF:029b}"
        return ident[:11] + "11" + ident[11:] + remote
    return f"{can_id & 0x7FF:011b}" + remote + "0"


def test_arbitration():
    """Frames that wait together must leave in the order of their priority."""
    setup(50000)
    senders = [open_can(node) for node in NODES[:3]]
    listener = listen("tvcan3")
    rng = random.Random(2)
    blocker = FRAME.pack(0x7FF, 8, b"")
    wrong = interrupted = 0

    for _ in range(40):
        # While the first frame (over 2 ms) is on the wire, all others queue.
        senders[0].send(blocker)
        waiting = []
        for n in range(20):
            node = rng.randrange(3)
            can_id, length, _ = random_frame(rng)
            if n % 4 == 0:
                can_id = 0x100 + node  # the same ID again in one node
            data = FRAME.pack(can_id, length, bytes([n]) * 8)
            senders[node].send(data)
            waiting.append((wire_order(can_id), node, n, data))
        got = [listener.recv(16) for _ in range(21)]
        interrupted += got[0] != blocker
        wrong += got[1:] != [w[3] for w in sorted(waiting)]
    check("a frame on the wire is never interrupted", interrupted, 0)
    check("40 x 20 frames from 3 nodes leave by priority", wrong, 0)
    check("everybody else received them: rx_packets of tvcan3",
          counter("tvcan3", "rx_packets"), 40 * 21)
    sent = [counter(node, "tx_packets") for node in NODES]
    check("frames counted by their senders", sum(sent), 40 * 21)
    check("own frames are not counted as received",
          [counter(node, "rx_packets") + sent[i]
           for i, node in enumerate(NODES)], [40 * 21] * 4)
    must("rmmod", "tvcan")


def test_shared_time():
    """Two busy nodes must share the bus: their durations add up."""
    setup(500000)
    listener = listen("tvcan2")
    listener.setsockopt(socket.SOL_SOCKET, SO_TIMESTAMPNS, 1)

    def send_many(node, seed):
        rng, s = random.Random(seed), open_can(node)
        for _ in range(1500):
            send_wait(s, FRAME.pack(*random_frame(rng)))

    threads = [threading.Thread(target=send_many, args=(f"tvcan{i}", i))
               for i in (0, 1)]
    for t in threads:
        t.start()
    stamps, length = [], []
    for _ in range(3000):
        data, control, _, _ = listener.recvmsg(16, 64)
        sec, nsec = struct.unpack("=qq", control[0][2])
        stamps.append(sec * 10**9 + nsec)
        length.append(frame_bits(*FRAME.unpack(data)) * 2000)
    for t in threads:
        t.join()
    want = sum(length[1:])
    error = 100 * (stamps[-1] - stamps[0] - want) / want
    check("two nodes share the time of one bus", abs(error) < 0.5, True)
    print(f"     total time error {error:+.3f} %")
    must("rmmod", "tvcan")


def test_leaving():
    """Turn nodes off while their frames wait or are on the wire."""
    setup(10000)
    first, second = open_can("tvcan0"), open_can("tvcan1")
    listener = listen("tvcan2")
    frame, other = FRAME.pack(0x001, 8, b"a"), FRAME.pack(0x700, 8, b"b")

    for _ in range(5):
        first.send(frame)
    second.send(other)
    must("ip", "link", "set", "tvcan0", "down")
    got = received(listener)
    check("frames of a node that is off are lost, others go on",
          (got.count(frame) < 5, got[-1:], got.count(other)),
          (True, [other], 1))
    check("sent + dropped = 5", counter("tvcan0", "tx_packets") +
          counter("tvcan0", "tx_dropped"), 5)

    second.send(other)
    must("ip", "link", "del", "tvcan1")
    check("a frame is lost if its sender disappears", received(listener), [])
    last = open_can("tvcan3")
    last.send(frame)
    check("the bus still works", received(listener), [frame])

    last.send(frame)
    must("rmmod", "tvcan")


def test_namespaces():
    """Only the administrator may connect other network namespaces."""
    setup(500000)
    # "nobody" is allowed to do this for interfaces that need no privileges
    result = run("setpriv", "--reuid=65534", "--regid=65534", "--clear-groups",
                 "unshare", "-Urn", "sh", "-c",
                 "ip link add dummy0 type dummy && echo namespace works; "
                 "ip link add tvcan9 type tvcan && echo joined the bus")
    check("a normal user cannot join the bus", result.stdout.strip(),
          "namespace works")

    # A container: the administrator moves an interface into it.
    container = subprocess.Popen(["unshare", "-n", "sleep", "60"])
    time.sleep(0.2)
    inside = ("nsenter", "-t", str(container.pid), "-n")
    must("ip", "link", "set", "tvcan3", "netns", str(container.pid))
    must(*inside, "ip", "link", "set", "tvcan3", "up")
    open_can("tvcan0").send(FRAME.pack(0x123, 3, b"abc"))
    time.sleep(0.05)
    line = [x for x in run(*inside, "cat", "/proc/net/dev").stdout.splitlines()
            if "tvcan3" in x][0]
    check("a moved interface stays on the bus", line.split()[1:3], ["3", "1"])
    must("rmmod", "tvcan")
    container.kill()


def test_stress():
    """Nodes come and go while all of them are sending."""
    setup(1000000)
    flood = ("import socket, sys\n"
             "while True:\n"
             "    try:\n"
             "        s = socket.socket(socket.AF_CAN, socket.SOCK_RAW, 1)\n"
             "        s.bind((sys.argv[1],))\n"
             "        while True: s.send(bytes([int(sys.argv[2])] + [0] * 15))\n"
             "    except OSError: pass\n")
    senders = [subprocess.Popen([sys.executable, "-c", flood, node, str(i)])
               for i, node in enumerate(NODES)]
    time.sleep(0.3)
    rng, stuck = random.Random(3), 0
    for _ in range(150):
        node = rng.choice(NODES)
        must("ip", "link", "del", node)
        must("ip", "link", "add", node, "type", "tvcan")
        must("ip", "link", "set", node, "up")
        before = sum(counter(n, "tx_packets") for n in NODES)
        time.sleep(0.005)
        stuck += sum(counter(n, "tx_packets") for n in NODES) == before
    check("150 nodes replaced under load, bus never stuck", stuck, 0)
    must("rmmod", "tvcan")
    check("module unloaded under load",
          run("ip", "link", "show", "tvcan0").returncode != 0, True)
    for process in senders:
        process.kill()


def main():
    test_arbitration()
    test_shared_time()
    test_leaving()
    test_namespaces()
    test_stress()
    finish()


main()
