#!/usr/bin/env bash
# Run as root under Zorin after a clean stop of the Windows door.
set -euo pipefail
umask 077

die() { printf '%s\n' "$*" >&2; exit 1; }
[[ $# == 1 && $EUID == 0 ]] || die "Usage (as root): $0 CORRIDOR_MOUNT"
dest=$(realpath -e -- "$1")
mountpoint -q -- "$dest" || die "Mount the Corridor ext4 partition at $dest first"
[[ -s $dest/corridor/root.erofs ]] || die "Missing Corridor image at $dest/corridor/root.erofs"
[[ ! -L $dest/state ]] || die "The destination state directory must not be a symlink"
install -d -m 0700 -o root -g root -- "$dest/state"
[[ ! -e $dest/state/windows && ! -L $dest/state/windows ]] || die "Windows state already exists"
base=/data/corridor-door
source=$base/state
container=corridor-zorin-door
for directory in "$base" "$source" "$source/tpm"; do
    [[ -d $directory && ! -L $directory ]] || die "Invalid source directory: $directory"
done

# Serialize with install/run/stop in the original launcher.
[[ -f $base/.lock && ! -L $base/.lock ]] || die "Missing original launcher lock"
exec 9<>"$base/.lock"
flock -n 9 || die "Another Windows door operation is running"
[[ $(docker --host unix:///var/run/docker.sock inspect --type container \
    --format '{{.State.Status}} {{.State.ExitCode}}' "$container") == 'exited 0' ]] ||
    die "Stop the source VM cleanly before importing its state"

for file in "$source"/{smbios.uuid,windows.vars.fd,tpm/tpm2-00.permall}; do
    [[ -f $file && -s $file && ! -L $file ]] || die "Missing or invalid identity file: $file"
done
uuid=$(cat "$source/smbios.uuid")
[[ $uuid =~ ^[0-9a-f]{8}(-[0-9a-f]{4}){3}-[0-9a-f]{12}$ ]] || die "Invalid source SMBIOS UUID"
disk_list=$(lsblk -nrpo PATH,TYPE,PARTLABEL | awk '$2 == "part" && $3 == "corridor-windows" {print $1}')
mapfile -t disks <<< "$disk_list"
[[ ${#disks[@]} == 1 && -b ${disks[0]} ]] || die "Expected one corridor-windows partition"
container_disk=$(docker --host unix:///var/run/docker.sock inspect --type container \
    --format '{{range .HostConfig.Devices}}{{if eq .PathInContainer "/dev/door-disk"}}{{println .PathOnHost}}{{end}}{{end}}' \
    "$container")
[[ $container_disk == "${disks[0]}" ]] || die "The source container used a different disk device"
disk_uuid=$(lsblk -dnro PARTUUID -- "${disks[0]}")
[[ $disk_uuid =~ ^[0-9a-f]{8}(-[0-9a-f]{4}){3}-[0-9a-f]{12}$ ]] || die "Invalid disk PARTUUID"

stage=$(mktemp -d -- "$dest/state/.windows.XXXXXXXX")
trap 'rm -rf -- "$stage"' EXIT
printf '%s\n' "$uuid" > "$stage/smbios.uuid"
printf '%s\n' "$disk_uuid" > "$stage/disk.partuuid"
install -m 0600 -- "$source/windows.vars.fd" "$stage/windows.vars.fd"
install -d -m 0700 -- "$stage/tpm"
# Copy regular TPM state only. The backend creates its own lock on the next start.
for file in "$source"/tpm/*; do
    [[ -f $file && ! -L $file ]] || die "Invalid TPM state entry: $file"
    install -m 0600 -- "$file" "$stage/tpm/${file##*/}"
done
docker --host unix:///var/run/docker.sock cp -L \
    "$container:/usr/share/edk2/ovmf/OVMF_CODE.secboot.fd" "$stage/OVMF_CODE.secboot.fd"
[[ -s $stage/OVMF_CODE.secboot.fd ]] || die "Could not copy the installed OVMF code"
chown root:root -- "$stage/OVMF_CODE.secboot.fd"
chmod 0600 -- "$stage/OVMF_CODE.secboot.fd"
# Publish only the complete identity, refusing to overwrite a concurrent import.
mv -nT -- "$stage" "$dest/state/windows"
[[ ! -e $stage ]] || die "Windows state already exists"
sync -f -- "$dest/state"
printf 'Imported Windows door state into %s/state/windows\n' "$dest"
