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


# Safety: this runs on import, before a test can load the module.
if run("systemd-detect-virt", "--vm").returncode:
    sys.exit("Refusing to run outside a virtual machine")
must("modprobe", "-a", "can-raw", "can-dev")
must("dmesg", "--clear")
