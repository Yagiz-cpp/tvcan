#!/bin/sh
# SPDX-License-Identifier: GPL-2.0
# Boot a throwaway virtual machine and run the tests there.
# Usage: run_vm.sh <kernel version> [echo] [timing] [bus] [load]
# The machine sees this computer's files read-only.
set -eu

kernel=/boot/vmlinuz-$1
cd "$(dirname "$0")/.."

if [ ! -r "$kernel" ]; then
	echo "Cannot read $kernel. Choose another kernel with KVER=<version>." >&2
	exit 1
fi

shift
[ $# -gt 0 ] || set -- echo timing bus load

# vng's exit code is not relied upon: the last line must be printed.
log=$(mktemp)
trap 'rm -f "$log"' EXIT
timeout 120 vng -r "$kernel" --cpus 2 --memory 1G --user root --exec \
	"for t in $*; do python3 -B tests/test_\$t.py || exit 1; done; echo VM tests passed" \
	2>&1 | tee "$log"
grep -q '^VM tests passed' "$log"
