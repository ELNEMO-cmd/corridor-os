#!/usr/bin/env bash
# End-to-end: composite Zorin disk via real dm-linear over a sparse copy of the laptop layout.
# Usage: sudo bash tests/zorin-disk-e2e.sh compiler-rs/target/debug/corridor examples/zorin-disk.toml
set -euo pipefail
BIN=$1; EX=$2
W=$(mktemp -d /var/tmp/zdtest.XXXX); cd $W
cleanup() { umount -q $W/m 2>/dev/null || true; kpartx -d /dev/mapper/zdtest 2>/dev/null || true; dmsetup remove zdtest 2>/dev/null || true
            for l in ${HL:-} ${TL:-} ${L:-}; do losetup -d $l 2>/dev/null || true; done; rm -rf --one-file-system "$W"; }
trap cleanup EXIT
truncate -s $((2000409264*512)) disk.img
sfdisk -q disk.img <<EOF
label: gpt
start=2048, size=532480, type=C12A7328-F81F-11D2-BA4B-00A0C93EC93B, uuid=00000002-0000-4000-8000-000000000002
start=1382389760, size=205275136, type=0FC63DAF-8483-4772-8E79-3D69D8477DE4, uuid=00000004-0000-4000-8000-000000000004, name=linux-data
start=1587664896, size=409600000, type=0FC63DAF-8483-4772-8E79-3D69D8477DE4, uuid=00000003-0000-4000-8000-000000000003
EOF
L=$(losetup -fP --show disk.img); udevadm settle
mkfs.vfat -n SYSTEM ${L}p1 >/dev/null; mkfs.ext4 -q -L data ${L}p2; mkfs.ext4 -q ${L}p3
mkdir m; mount ${L}p3 m; echo zorin-root-canary > m/canary; umount m
sed -e "s#/dev/nvme0n1p1#${L}p1#; s#/dev/nvme0n1p5#${L}p2#; s#/dev/nvme0n1p6#${L}p3#" $EX > zd.toml
$BIN zorin-disk plan zd.toml --out-dir out --head-device HEAD_LOOP --tail-device TAIL_LOOP
HL=$(losetup -f --show out/head.img); TL=$(losetup -f --show out/tail.img)
sed -e "s|linear HEAD_LOOP 0$|linear $HL 0|" -e "s|linear TAIL_LOOP 0$|linear $TL 0|" out/dm.table | dmsetup create zdtest
echo "== sgdisk -v"; sgdisk -v /dev/mapper/zdtest | grep -E "No problems|problem"
echo "== sfdisk -d"; sfdisk -d /dev/mapper/zdtest | grep -E "^/dev|label-id"
kpartx -a /dev/mapper/zdtest; udevadm settle; ls /dev/mapper/ | grep zdtest
mount -o ro /dev/mapper/zdtest3 m; echo "== canary through composite disk: $(cat m/canary)"; umount m
blkid /dev/mapper/zdtest2 | grep -o 'LABEL="data"' && echo "== p2 filesystem label OK"
echo "ZD-E2E PASS"
