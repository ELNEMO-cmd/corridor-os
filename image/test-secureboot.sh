#!/bin/bash
# Secure Boot enforcing tests (OVMF secboot build, PK/KEK generated, db = the corridor MOK cert only):
# (1) the signed UKI boots green with Secure Boot on, (2) the unsigned UKI and (3) a UKI signed with a
# different key are refused by the firmware (the kernel never starts).
# Not covered: the laptop's real chain (Microsoft-signed shim + MokManager enrolment).
# usage: image/test-secureboot.sh
set -uo pipefail
cd "$(dirname "$0")"
keys=${CORRIDOR_KEYS:-$HOME/.config/corridor/keys}
out=mkosi.output
work=$(mktemp -d)
trap 'rm -rf "$work"' EXIT
fails=0
run() { SECURE_BOOT=1 TIMEOUT=${2:-180} ./test-boot.sh "$1" > "$work/run.log" 2>&1; }

run "$out/corridor.signed.efi"
if grep -q '^PASS' "$work/run.log" && grep -aq 'Secure boot enabled' boot.log; then
    echo "ok   signed: $(head -n1 "$work/run.log")"
else
    echo "FAIL signed: $(head -n1 "$work/run.log"); SB line: $(grep -ao 'secureboot: .*' boot.log | head -n1)"; fails=1
fi

openssl req -new -x509 -newkey rsa:2048 -nodes -days 1 -subj "/CN=not the corridor key/" \
    -keyout "$work/other.key" -out "$work/other.crt" 2> /dev/null
sbsign --key "$work/other.key" --cert "$work/other.crt" --output "$work/other.efi" "$out/corridor.efi" 2> /dev/null
for c in "unsigned:$out/corridor.efi" "wrong-key:$work/other.efi"; do
    run "${c#*:}" 60
    if grep -aq 'Linux version' boot.log; then
        echo "FAIL ${c%%:*}: the kernel started"; fails=1
    else
        echo "ok   ${c%%:*}: refused by the firmware (no kernel output in 60 s)"
    fi
done
exit $fails
