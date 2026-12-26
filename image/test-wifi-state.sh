#!/bin/sh
set -eu
cd "$(dirname "$0")"
# shellcheck source=image/mkosi.extra/usr/lib/corridor/wifi-state
. ./mkosi.extra/usr/lib/corridor/wifi-state

work=$(mktemp -d)
trap 'rm -rf "$work"' EXIT
mkdir "$work/overlay" "$work/state"
umask 077

profile() {
    printf '[connection]\nid=Synthetic Wi-Fi\nuuid=00000000-0000-4000-8000-000000000001\ntype=%s\n[wifi]\nmode=infrastructure\nssid=test\n' "$1"
}

profile wifi > "$work/overlay/Test network.nmconnection"
profile 802-11-wireless > "$work/overlay/Wireless.nmconnection"
profile ethernet > "$work/overlay/Ethernet.nmconnection"
profile wifi > "$work/overlay/.hidden.nmconnection"
profile wifi > "$work/overlay/backup.ini"
ln -s "Wireless.nmconnection" "$work/overlay/Link.nmconnection"
printf '[connection]\ntype=wifi\ntype=ethernet\n' > "$work/overlay/Duplicate.nmconnection"
printf '[connection]\ntype=wifi\n[wifi]\nmode=ap\nssid=test\n' > "$work/overlay/Hotspot.nmconnection"
printf '[connection]\ntype=wifi\n[wifi]\n' > "$work/overlay/No SSID.nmconnection"
printf '[connection]\ntype=wifi\n[wifi]\nssid=test\n#\000\n' > "$work/overlay/NUL.nmconnection"
profile wifi > "$work/overlay/Large.nmconnection"
dd if=/dev/zero bs=1024 count=65 >> "$work/overlay/Large.nmconnection" 2>/dev/null

for good in "Test network" Wireless; do
    valid_wifi_profile "$work/overlay/$good.nmconnection"
done
for bad in Ethernet .hidden Link Hotspot Duplicate "No SSID" NUL Large; do
    if valid_wifi_profile "$work/overlay/$bad.nmconnection"; then
        printf 'Accepted invalid profile %s\n' "$bad" >&2
        exit 1
    fi
done
if valid_wifi_profile "$work/overlay/backup.ini"; then exit 1; fi

# Keep unrelated state, persist changed keyfiles, and propagate Forget.
printf 'unmanaged\n' > "$work/state/unmanaged"
profile ethernet > "$work/state/Ethernet.nmconnection"
ln -s unmanaged "$work/state/Test network.nmconnection"
sync_wifi_profiles "$work/overlay" "$work/state"
[ ! -L "$work/state/Test network.nmconnection" ]
[ "$(stat -c '%a' "$work/state/Test network.nmconnection")" = 600 ]
cmp -s "$work/overlay/Test network.nmconnection" "$work/state/Test network.nmconnection"
[ "$(cat "$work/state/unmanaged")" = unmanaged ]
[ -f "$work/state/Wireless.nmconnection" ]
rm "$work/overlay/Wireless.nmconnection"
printf '\n[ipv4]\nmethod=auto\n' >> "$work/overlay/Test network.nmconnection"
sync_wifi_profiles "$work/overlay" "$work/state"
cmp -s "$work/overlay/Test network.nmconnection" "$work/state/Test network.nmconnection"
[ ! -e "$work/state/Wireless.nmconnection" ]
[ -f "$work/state/Ethernet.nmconnection" ]
printf 'PASS: Wi-Fi keyfile validation, persistence and forget\n'
