#!/bin/bash
# Boot a corridor UKI under QEMU + OVMF (no Secure Boot keys enrolled), with a second disk that holds
# corridor/root.erofs on a GPT ext4 partition, and wait for the verdict on the serial console.
# Exit 0 only on "corridor-ready".
# usage: image/test-boot.sh [uki] [root.erofs|none] [verity-hash-file|none]
#   defaults: mkosi.output/corridor.efi mkosi.output/root.erofs <root.erofs>.verity; "none" leaves the data disk
#   (or the hash file on it) out, and the initrd must then report corridor-boot-FAILED. DATA_DISKS=2 attaches
#   a second copy of the disk (duplicate PARTUUID). PART_UUID overrides the partition UUID for a negative test.
#   STATE=1 adds a dummy authorized_keys and requires "corridor-state: 1 files" in the log.
#   SECURE_BOOT=1 boots the OVMF secboot
#   build with Secure Boot enforcing and only the corridor MOK cert in db. Serial log -> image/boot.log
set -euo pipefail
cd "$(dirname "$0")"
efi=$(realpath "${1:-mkosi.output/corridor.efi}")
erofs=${2:-mkosi.output/root.erofs}
verity=${3:-$erofs.verity}
log=$PWD/boot.log
timeout=${TIMEOUT:-180}
fw=/usr/share/OVMF

work=$(mktemp -d)
qpid() { sudo cat "$work/qemu.pid"; }  # qemu runs as root (user is not in group kvm)
cleanup() {
    [ -f "$work/qemu.pid" ] && sudo kill "$(qpid)" 2>/dev/null
    # KEEP_DATA=<file>: keep the data disk for inspection (e.g. the boot log written after corridor-ready)
    [ -n "${KEEP_DATA:-}" ] && [ -f "$work/data.img" ] && sleep 1 && cp "$work/data.img" "$KEEP_DATA"
    rm -rf "$work"
}
trap cleanup EXIT

# FAT ESP image with the UKI as the removable-media default loader
truncate -s $(( $(stat -c %s "$efi") / 1048576 + 16 ))M "$work/esp.img"
mformat -i "$work/esp.img" -F ::
mmd -i "$work/esp.img" ::EFI ::EFI/BOOT
mcopy -i "$work/esp.img" "$efi" ::EFI/BOOT/BOOTX64.EFI
code=$fw/OVMF_CODE_4M.fd
machine=(-machine q35)
if [ "${SECURE_BOOT:-0}" = 1 ]; then
    # enforcing Secure Boot: generated PK/KEK, db = the corridor MOK cert only (no Microsoft keys)
    code=$fw/OVMF_CODE_4M.secboot.fd
    machine=(-machine q35,smm=on -global driver=cfi.pflash01,property=secure,value=on)
    virt-fw-vars -i "$fw/OVMF_VARS_4M.fd" -o "$work/vars.fd" --enroll-generate "Corridor test PK" --no-microsoft \
        --add-db 3b0a0a1e-0000-4c00-8000-c0dd1d0c0de5 "${CORRIDOR_KEYS:-$HOME/.config/corridor/keys}/mok.crt" \
        --sb > /dev/null 2>&1
else
    cp "$fw/OVMF_VARS_4M.fd" "$work/vars.fd"
fi

data=()
if [ "$erofs" != none ]; then
    # The partition and image name this UKI was signed for.
    cmdline=$(objcopy -O binary --only-section=.cmdline "$efi" /dev/stdout | tr -d '\0')
    part_uuid=${PART_UUID:-$(sed -n 's/.*corridor\.part=\([0-9a-fA-F-]*\).*/\1/p' <<< "$cmdline")}
    image=$(sed -n 's/.*corridor\.image=\([^ ]*\).*/\1/p' <<< "$cmdline"); image=${image:-root.erofs}
    mkdir -p "$work/data/corridor"
    cp "$erofs" "$work/data/corridor/$image"
    [ "$verity" = none ] || cp "$verity" "$work/data/corridor/$image.verity"
    if [ "${STATE:-0}" = 1 ]; then
        mkdir -p "$work/data/state"
        echo '# Dummy authorized_keys for the host state test' > "$work/data/state/authorized_keys"
    fi
    fs_mib=$(( $(du -sm "$work/data" | cut -f1) + 512 ))
    truncate -s "${fs_mib}M" "$work/ext4.img"
    /usr/sbin/mkfs.ext4 -q -L corridor -d "$work/data" "$work/ext4.img"
    # Leave 1 MiB on either side of the partition for GPT metadata.
    truncate -s "$((fs_mib + 2))M" "$work/data.img"
    printf 'label: gpt\nstart=2048, size=%s, uuid=%s\n' "$((fs_mib * 2048))" "$part_uuid" \
        | /usr/sbin/sfdisk "$work/data.img" > /dev/null
    dd if="$work/ext4.img" of="$work/data.img" bs=1M seek=1 conv=notrunc,sparse status=none
    rm -rf "$work/data" "$work/ext4.img"
    data=(-drive "if=virtio,format=raw,file=$work/data.img")
    if [ "${DATA_DISKS:-1}" = 2 ]; then  # a duplicate PARTUUID: the initrd must refuse
        cp "$work/data.img" "$work/data2.img"
        data+=(-drive "if=virtio,format=raw,file=$work/data2.img")
    fi
fi
: > "$log"  # pre-created so it stays readable by the invoking user

start=$(date +%s)
sudo qemu-system-x86_64 -enable-kvm "${machine[@]}" -cpu host -smp 4 -m 3G \
    -drive if=pflash,format=raw,readonly=on,file="$code" \
    -drive if=pflash,format=raw,file="$work/vars.fd" \
    -drive if=virtio,format=raw,file="$work/esp.img" "${data[@]}" \
    -nic user,model=virtio-net-pci \
    -display none -monitor none -serial file:"$log" \
    -daemonize -pidfile "$work/qemu.pid"

while :; do
    elapsed=$(( $(date +%s) - start ))
    if grep -aq 'corridor-ready kernel=' "$log" 2>/dev/null; then
        if [ "${STATE:-0}" = 1 ] && ! grep -aqE '^corridor-state: 1 files[[:space:]]*$' "$log"; then
            echo "FAIL: missing 'corridor-state: 1 files' in $log"
            break
        fi
        if [ "${STATE:-0}" = 1 ] && ! grep -aq 'corridor-selfcheck-info: persistent kiosk home' "$log"; then
            echo "FAIL: missing persistent kiosk home in $log"
            break
        fi
        echo "PASS after ${elapsed}s: $(grep -ao 'corridor-ready kernel=.*' "$log" | tr -d '\r' | head -n1)"
        sleep "${HOLD:-0}"  # let services after corridor-ready finish (with KEEP_DATA)
        exit 0
    fi
    if grep -aqE 'corridor-(selfcheck|boot)-FAILED' "$log" 2>/dev/null; then
        sleep 2  # let the remaining failure lines arrive
        echo "FAIL after ${elapsed}s:"
        grep -aoE 'corridor-(selfcheck-(FAILED|info)|boot-FAILED).*' "$log" | tr -d '\r'
        break
    fi
    if [ "$elapsed" -ge "$timeout" ]; then echo "FAIL: no verdict within ${timeout}s"; break; fi
    if ! sudo kill -0 "$(qpid)" 2>/dev/null; then echo "FAIL: qemu exited"; break; fi
    sleep 1
done
echo "--- last 40 lines of $log"
tail -n 40 "$log" | tr -d '\r'
exit 1
