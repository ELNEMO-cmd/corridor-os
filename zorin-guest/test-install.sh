#!/usr/bin/env bash
set -euo pipefail

src=$(cd -- "$(dirname -- "$0")" && pwd)
root=$(mktemp -d)
trap 'rm -rf -- "$root"' EXIT
export DESTDIR=$root
export PATH="$root/stubs:$PATH"
mkdir -p "$root/etc" "$root/stubs"
cat > "$root/stubs/systemctl" <<'STUB'
#!/usr/bin/env bash
set -eu
printf '%s\n' "${0##*/}${*:+ $*}" >> "$DESTDIR/calls"
STUB
chmod +x "$root/stubs/systemctl"
for tool in update-grub update-initramfs udevadm; do
    ln -s systemctl "$root/stubs/$tool"
done

modprobe=$root/etc/modprobe.d/corridor-audio-nopowersave.conf
wireplumber=$root/etc/wireplumber/main.lua.d/51-corridor-nosuspend.lua
pipewire=$root/etc/pipewire/pipewire.conf.d/50-corridor-quantum.conf
pulse=$root/etc/pipewire/pipewire-pulse.conf.d/50-corridor-quantum.conf
audio_marker=$root/etc/corridor-guest/audio-installed

check_audio_files() {
    cmp "$src/corridor-audio-nopowersave.conf" "$modprobe"
    cmp "$src/51-corridor-nosuspend.lua" "$wireplumber"
    cmp "$src/pipewire/50-corridor-quantum.conf" "$pipewire"
    cmp "$src/pipewire-pulse/50-corridor-quantum.conf" "$pulse"
    for path in "$modprobe" "$wireplumber" "$pipewire" "$pulse" "$audio_marker"; do
        [[ $(stat -c '%a' "$path") == 644 ]]
    done
}

printf 'ID=debian\n' > "$root/etc/os-release"
if "$src/install.sh" > "$root/output" 2>&1; then
    echo 'Accepted an unsupported distro.' >&2
    exit 1
fi
grep -Fq 'supports Zorin and Ubuntu only' "$root/output"
[[ ! -e $root/calls ]]

printf 'ID="zorin"\n' > "$root/etc/os-release"
"$src/install.sh" > "$root/output"
check_audio_files
grep -Fxq 'GRUB_RECORDFAIL_TIMEOUT=3' "$root/etc/default/grub.d/99-corridor-recordfail.cfg"
grep -Fq 'memhp_default_state=online_movable' "$root/etc/default/grub.d/99-corridor-memhp.cfg"
cmp "$src/corridor-nvidia.conf" "$root/etc/modprobe.d/corridor-nvidia.conf"
cmp "$src/90-corridor-miner.rules" "$root/etc/udev/rules.d/90-corridor-miner.rules"
cmp "$src/60-corridor-gdm-wayland.rules" "$root/etc/udev/rules.d/60-corridor-gdm-wayland.rules"
for unit in corridor-guest-sleep.service corridor-miner-trigger.service; do
    cmp "$src/$unit" "$root/etc/systemd/system/$unit"
done
for executable in etc/initramfs-tools/hooks/corridor-nvidia usr/local/libexec/corridor-guest-sleep \
    usr/local/sbin/corridor-miner usr/local/sbin/corridor-guest-release usr/local/sbin/corridor-gpu-release; do
    [[ -x $root/$executable ]]
done
config=$root/etc/corridor-guest/miner.conf
grep -Fxq 'miner.service' "$config"
printf 'custom-miner.service\n' > "$config"
printf 'stale legacy helper\n' > "$root/usr/local/sbin/corridor-guest-release"
rm -- "$root/usr/local/sbin/corridor-gpu-release"
chmod 644 "$root/usr/local/sbin/corridor-miner"
rm -- "$wireplumber"
chmod 600 "$pulse"
"$src/install.sh" >> "$root/output"
check_audio_files
grep -Fxq 'custom-miner.service' "$config"
for command in corridor-miner corridor-guest-release corridor-gpu-release; do
    cmp "$src/miner-control" "$root/usr/local/sbin/$command"
    [[ -x $root/usr/local/sbin/$command ]]
done

printf 'ID=ubuntu\n' > "$root/etc/os-release"
"$src/install.sh" --uninstall >> "$root/output"
"$src/install.sh" --uninstall >> "$root/output"
remaining=$(find "$root/etc" "$root/usr" \( -type f -o -type l \) ! -name os-release -print)
[[ -z $remaining ]]
cat > "$root/expected" <<'CALLS'
systemctl daemon-reload
udevadm control --reload-rules
systemctl enable --now corridor-guest-sleep.service corridor-miner-trigger.service
update-initramfs -u -k all
update-grub
systemctl daemon-reload
udevadm control --reload-rules
systemctl enable --now corridor-guest-sleep.service corridor-miner-trigger.service
update-initramfs -u -k all
update-grub
systemctl stop corridor-guest-sleep.service corridor-miner-trigger.service
systemctl disable corridor-guest-sleep.service corridor-miner-trigger.service
systemctl daemon-reload
udevadm control --reload-rules
update-initramfs -u -k all
update-grub
CALLS
diff -u "$root/expected" "$root/calls"

# An upgrade checks for conflicts even when the previous installer left a marker.
install -D -m 644 /dev/null "$root/etc/corridor-guest/installed"
printf '# Local audio configuration\n' > "$modprobe"
rm -- "$root/calls"
if "$src/install.sh" > "$root/output" 2>&1; then
    echo 'Overwrote pre-existing audio configuration.' >&2
    exit 1
fi
grep -Fq 'Existing audio config differs:' "$root/output"
[[ ! -e $audio_marker && ! -e $root/calls ]]
"$src/install.sh" --uninstall >> "$root/output"
grep -Fxq '# Local audio configuration' "$modprobe"

# An identical manually installed file can be adopted on upgrade.
install -D -m 644 /dev/null "$root/etc/corridor-guest/installed"
install -m 600 "$src/corridor-audio-nopowersave.conf" "$modprobe"
"$src/install.sh" >> "$root/output"
check_audio_files
"$src/install.sh" --uninstall >> "$root/output"
remaining=$(find "$root/etc" "$root/usr" \( -type f -o -type l \) ! -name os-release -print)
[[ -z $remaining ]]
echo 'PASS: fake-root install, reinstall, uninstall, audio upgrade, distro guard, and command calls'
