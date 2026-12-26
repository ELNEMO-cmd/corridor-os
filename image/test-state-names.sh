#!/bin/sh
set -eu
cd "$(dirname "$0")"
# shellcheck source=image/initrd/state-names.sh
. ./initrd/state-names.sh

work=$(mktemp -d)
trap 'rm -rf "$work"' EXIT

say() { printf '%s\n' "$*"; }

reject() {
    if read_state_name "$1" "$work/name" >/dev/null; then
        printf 'Accepted invalid %s\n' "$1" >&2
        exit 1
    fi
}

for name in 'owner-laptop' "$(printf '%063d' 0 | tr 0 a)"; do
    printf '%s\n' "$name" > "$work/name"
    [ "$(read_state_name hostname "$work/name")" = "$name" ]
done
for name in 'owner_01-test' "$(printf '%032d' 0 | tr 0 a)"; do
    printf '%s' "$name" > "$work/name"
    [ "$(read_state_name username "$work/name")" = "$name" ]
done
for name in '' ' leading' 'trailing ' 'OWNER' 'a/b' 'a.b' 'a%u' 'a:b'; do
    printf '%s\n' "$name" > "$work/name"
    reject hostname
    reject username
done
for name in '-owner' 'owner-' 'owner_name' "$(printf '%064d' 0 | tr 0 a)"; do
    printf '%s\n' "$name" > "$work/name"
    reject hostname
done
for name in '-owner' '1000' 'root' 'nobody' "$(printf '%033d' 0 | tr 0 a)"; do
    printf '%s\n' "$name" > "$work/name"
    reject username
done
for name in 'owner\n\n' 'owner\r\n' 'owner\000\n' 'owner\nother\n' 'o\377wner'; do
    printf '%b' "$name" > "$work/name"
    reject hostname
    reject username
done

root=$work/root
runtime=$work/run
state=$work/state
mkdir -p "$root/etc" "$root/usr/lib/sysusers.d" "$runtime" "$state"
printf 'reserved:x:950:\n' > "$root/etc/group"
printf 'service:x:951:951::/nonexistent:/bin/false\n' > "$root/etc/passwd"
printf 'u provisioned -\n' > "$root/usr/lib/sysusers.d/vendor.conf"
install_state_names "$root" "$runtime" "$state"
[ "$(cat "$root/etc/hostname")" = corridor ]
[ "$(cat "$runtime/username")" = corridor ]

printf 'unsafe\nextra\n' > "$work/name"
ln -s "$work/name" "$state/hostname"
for name in reserved service provisioned; do
    printf '%s\n' "$name" > "$state/username"
    install_state_names "$root" "$runtime" "$state" > "$work/log"
    [ "$(cat "$root/etc/hostname")" = corridor ]
    [ "$(cat "$runtime/username")" = corridor ]
    [ ! -e "$root/etc/sysusers.d/corridor.conf" ]
    [ "$(cat "$work/log")" = "$(printf '%s\n' \
        'corridor-state: invalid hostname, using corridor' \
        'corridor-state: invalid or reserved username, using corridor')" ]
done

rm "$state/hostname"
printf 'owner-laptop\n' > "$state/hostname"
printf 'owner_01\n' > "$state/username"
install_state_names "$root" "$runtime" "$state"
[ "$(cat "$root/etc/hostname")" = owner-laptop ]
[ "$(cat "$runtime/username")" = owner_01 ]
grep -qFx 'u owner_01 -:corridor "Corridor kiosk" /home/owner_01 /bin/bash' \
    "$root/etc/sysusers.d/corridor.conf"
grep -qFx 'd /home/owner_01 0700 owner_01 corridor -' "$root/etc/tmpfiles.d/corridor.conf"
for service in corridor-sway corridor-eco-session; do
    grep -qFx 'User=owner_01' "$root/etc/systemd/system/$service.service.d/10-username.conf"
done
printf 'PASS: state hostname and username validation and installation\n'
