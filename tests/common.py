# SPDX-License-Identifier: GPL-2.0
"""Helpers shared by the tests that run in the virtual machine."""
import errno
import socket
import struct
import subprocess
import sys
import time

FRAME = struct.Struct("=IB3x8s")
failures = 0


def run(*cmd):
    return subprocess.run(cmd, capture_output=True, text=True)


def must(*cmd):
    result = run(*cmd)
    if result.returncode:
        sys.exit(f"FAIL {' '.join(cmd)}: {result.stderr.strip()}")


def check(name, got, want):
    global failures
    ok = got == want
    failures += not ok
    print(f"{'ok' if ok else 'FAIL':4} {name}" +
          ("" if ok else f": got {got!r}, want {want!r}"))


def open_can(ifname, loopback=1, own=0):
    s = socket.socket(socket.AF_CAN, socket.SOCK_RAW, socket.CAN_RAW)
    s.setsockopt(socket.SOL_CAN_RAW, socket.CAN_RAW_LOOPBACK, loopback)
    s.setsockopt(socket.SOL_CAN_RAW, socket.CAN_RAW_RECV_OWN_MSGS, own)
    s.settimeout(0.3)
    s.bind((ifname,))
    return s


def received(s):
    """All frames waiting in the socket, as raw bytes."""
    frames = []
    try:
        while True:
            frames.append(s.recv(72))
    except TimeoutError:
        return frames


def send_error(s, data):
    """The name of the error that send() gives, or None."""
    try:
        s.send(data)
    except TimeoutError:
        return "TIMEOUT"
    except OSError as e:
        return errno.errorcode[e.errno]
    return None


def counter(ifname, name):
    with open(f"/sys/class/net/{ifname}/statistics/{name}") as f:
        return int(f.read())


def busy_ns():
    """How long the bus has been busy since the module was loaded."""
    with open("/sys/module/tvcan/parameters/busy_ns") as f:
        return int(f.read())


def send_wait(s, data):
    """Send; if the queue is full, try again a little later."""
    while (error := send_error(s, data)) == "ENOBUFS":
        time.sleep(0.0005)
    return error


def load(*options):
    must("insmod", "tvcan.ko", *options)


def finish():
    """Look for kernel warnings, print the result and exit."""
    log = run("dmesg").stdout
    bad = [line for line in log.splitlines()
           if any(w in line for w in ("BUG", "WARNING", "Oops", "Call Trace",
                                      "refcount", "waiting for"))]
    check("no kernel warnings", bad, [])
    print("all passed" if not failures else f"{failures} FAILED")
    sys.exit(bool(failures))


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


# Safety: this runs on import, before a test can load the module.
if run("systemd-detect-virt", "--vm").returncode:
    sys.exit("Refusing to run outside a virtual machine")
must("modprobe", "-a", "can-raw", "can-dev")
must("dmesg", "--clear")
