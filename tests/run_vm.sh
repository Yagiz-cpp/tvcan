#!/bin/sh
# SPDX-License-Identifier: GPL-2.0
# Boot a throwaway virtual machine and run the tests there.
# The machine sees this computer's files read-only.
set -eu

kernel=/boot/vmlinuz-$1
cd "$(dirname "$0")/.."

if [ ! -r "$kernel" ]; then
	echo "Cannot read $kernel. Choose another kernel with KVER=<version>." >&2
	exit 1
fi

# vng's exit code is not relied upon: the last line must be printed.
log=$(mktemp)
trap 'rm -f "$log"' EXIT
timeout 90 vng -r "$kernel" --cpus 2 --memory 1G --user root --exec \
	"python3 -B tests/test_echo.py && python3 -B tests/test_timing.py && echo VM tests passed" \
	2>&1 | tee "$log"
grep -q '^VM tests passed' "$log"
