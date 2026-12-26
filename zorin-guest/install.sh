#!/usr/bin/env bash
set -euo pipefail

fail() { printf '%s\n' "$*" >&2; exit 1; }
case "${*}" in
    "") uninstall=false ;;
    --uninstall) uninstall=true ;;
    *) fail 'Usage: install.sh [--uninstall]' ;;
esac
source_dir=$(cd -- "$(dirname -- "$0")" && pwd)
root=${DESTDIR:-}
if [[ -n $root ]]; then
    root=$(realpath -e -- "$root")
    [[ $root != / ]] || fail 'DESTDIR must be a separate fake root.'
    # Require explicit test tools before allowing commands that affect a live system.
    for tool in systemctl update-grub update-initramfs udevadm; do
        resolved=$(command -v "$tool")
        [[ $(realpath -e -- "$resolved") == "$root/"* ]] ||
            fail "DESTDIR requires a $tool stub under $root in PATH."
    done
else
    (( EUID == 0 )) || fail 'Run install.sh with sudo.'
fi

os_release=$root/etc/os-release
[[ -r $os_release ]] || fail "Cannot read $os_release."
os_id=$(sed -nE 's/^ID="?([a-z0-9_-]+)"?$/\1/p' "$os_release")
case "$os_id" in
    zorin|ubuntu) ;;
    *) fail 'This installer supports Zorin and Ubuntu only.' ;;
esac

files=(
    '99-corridor-recordfail.cfg:/etc/default/grub.d/99-corridor-recordfail.cfg:644'
    '99-corridor-memhp.cfg:/etc/default/grub.d/99-corridor-memhp.cfg:644'
    'corridor-nvidia.conf:/etc/modprobe.d/corridor-nvidia.conf:644'
    'initramfs-hook:/etc/initramfs-tools/hooks/corridor-nvidia:755'
    '90-corridor-miner.rules:/etc/udev/rules.d/90-corridor-miner.rules:644'
    '60-corridor-gdm-wayland.rules:/etc/udev/rules.d/60-corridor-gdm-wayland.rules:644'
    'corridor-guest-sleep.service:/etc/systemd/system/corridor-guest-sleep.service:644'
    'corridor-miner-trigger.service:/etc/systemd/system/corridor-miner-trigger.service:644'
    'corridor-guest-sleep:/usr/local/libexec/corridor-guest-sleep:755'
    'miner-control:/usr/local/sbin/corridor-miner:755'
    'miner-control:/usr/local/sbin/corridor-guest-release:755'
    'miner-control:/usr/local/sbin/corridor-gpu-release:755'
    'corridor-miner.conf:/etc/corridor-guest/miner.conf:644'
)
audio_files=(
    'corridor-audio-nopowersave.conf:/etc/modprobe.d/corridor-audio-nopowersave.conf:644'
    '51-corridor-nosuspend.lua:/etc/wireplumber/main.lua.d/51-corridor-nosuspend.lua:644'
    'pipewire/50-corridor-quantum.conf:/etc/pipewire/pipewire.conf.d/50-corridor-quantum.conf:644'
    'pipewire-pulse/50-corridor-quantum.conf:/etc/pipewire/pipewire-pulse.conf.d/50-corridor-quantum.conf:644'
)
units=(corridor-guest-sleep.service corridor-miner-trigger.service)
marker=$root/etc/corridor-guest/installed
audio_marker=$root/etc/corridor-guest/audio-installed
run() {
    printf '+ %s\n' "$*"
    "$@"
}
for tool in systemctl update-grub update-initramfs udevadm; do
    command -v "$tool" >/dev/null || fail "Required command missing: $tool."
done
# corridor-computer-use needs AT-SPI from Python for semantic targets, verification and
# Unicode text (Mutter keysym typing drops letters missing from the layout, e.g. İıŞşĞğ).
if ! $uninstall && [[ -z $root ]] && ! python3 -c 'import pyatspi' 2>/dev/null; then
    run apt-get install -y --no-install-recommends python3-pyatspi
fi

if $uninstall; then
    [[ -f $marker ]] || exit 0
    if [[ -f $audio_marker ]]; then
        files+=("${audio_files[@]}")
    fi
    run systemctl stop "${units[@]}"
    run systemctl disable "${units[@]}"
else
    if [[ ! -f $marker ]]; then
        for entry in "${files[@]}"; do
            IFS=: read -r _ path _ <<< "$entry"
            [[ ! -e $root$path && ! -L $root$path ]] || fail "Already exists: $root$path."
        done
    fi
    # Older installs may have hand-written tuning files. Adopt identical files.
    if [[ ! -f $audio_marker ]]; then
        for entry in "${audio_files[@]}"; do
            IFS=: read -r source path _ <<< "$entry"
            if [[ -e $root$path || -L $root$path ]]; then
                [[ ! -L $root$path && -f $root$path ]] && cmp -s -- "$source_dir/$source" "$root$path" ||
                    fail "Existing audio config differs: $root$path. Back it up outside its configuration directory before installing."
            fi
        done
    fi
    if [[ ! -f $marker ]]; then
        run install -D -m 644 /dev/null "$marker"
    fi
    if [[ ! -f $audio_marker ]]; then
        run install -D -m 644 /dev/null "$audio_marker"
    fi
    files+=("${audio_files[@]}")
fi

for entry in "${files[@]}"; do
    IFS=: read -r source path mode <<< "$entry"
    if $uninstall; then
        [[ ! -e $root$path && ! -L $root$path ]] || run rm -- "$root$path"
    elif [[ $source != corridor-miner.conf || ! -e $root$path ]]; then
        if [[ -L $root$path ]] || ! cmp -s -- "$source_dir/$source" "$root$path" ||
            [[ $(stat -c '%a' -- "$root$path") != "$mode" ]]; then
            run install -D -m "$mode" -- "$source_dir/$source" "$root$path"
        fi
    fi
done

run systemctl daemon-reload
run udevadm control --reload-rules
if ! $uninstall; then
    run systemctl enable --now "${units[@]}"
fi
run update-initramfs -u -k all
run update-grub

if $uninstall; then
    if [[ -f $audio_marker ]]; then
        run rm -- "$audio_marker"
    fi
    run rm -- "$marker"
    rmdir -- "$root/etc/corridor-guest" 2>/dev/null || true
fi
