#!/bin/bash
# dm-verity boot tests: (1) normal boot is green, (2) a root.erofs with one flipped byte never reaches
# corridor-ready and reports the verity failure, (3) a missing hash file reports missing verity data,
# (4) two partitions with the corridor PARTUUID are refused.
# usage: image/test-verity.sh [uki]   (default: mkosi.output/corridor.efi)
set -uo pipefail
cd "$(dirname "$0")"
efi=${1:-mkosi.output/corridor.efi}
out=mkosi.output
work=$(mktemp -d)
trap 'rm -rf "$work"' EXIT
fails=0
expect() {  # expect <name> <regex that must appear> -- test-boot.sh args...
    local name=$1 want=$2; shift 3
    local log="$work/$name.log"
    TIMEOUT=${TIMEOUT:-180} ./test-boot.sh "$@" > "$log" 2>&1
    local verdict
    verdict=$(grep -m1 -E '^(PASS|FAIL)' "$log")
    if grep -qE "$want" "$log" && { [ "$name" = normal ] || ! grep -q 'corridor-ready kernel=' "$log"; }; then
        echo "ok   $name: $verdict"
        grep -oE 'corridor-(boot|selfcheck)-FAILED.*' "$log" | head -n1 | sed 's/^/       /'
    else
        echo "FAIL $name: $verdict"; grep -E 'FAILED|ready' "$log" | head -n5 | sed 's/^/       /'; fails=1
    fi
}

expect normal '^PASS after' -- "$efi"

# flip one byte in the middle of a copy of the root image
cp "$out/root.erofs" "$work/tampered.erofs"
off=$(( $(stat -c %s "$work/tampered.erofs") / 2 ))
b=$(od -An -tu1 -j "$off" -N1 "$work/tampered.erofs" | tr -d ' ')
printf "$(printf '\\%03o' $(( b ^ 0xff )))" | dd of="$work/tampered.erofs" bs=1 seek="$off" conv=notrunc status=none
cmp -s "$out/root.erofs" "$work/tampered.erofs" && { echo "FAIL tamper: copy not modified"; exit 1; }
expect tampered 'corridor-boot-FAILED: root.erofs verity check failed' -- "$efi" "$work/tampered.erofs" "$out/root.erofs.verity"

expect missing-hash 'corridor-boot-FAILED: .*missing verity data' -- "$efi" "$out/root.erofs" none

DATA_DISKS=2 expect two-data 'corridor-boot-FAILED: multiple partitions with PARTUUID .*refusing to guess' -- "$efi"

exit $fails
