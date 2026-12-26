#!/bin/sh
# shellcheck disable=SC2016 # the crypt(5) hashes contain literal $
set -eu
cd "$(dirname "$0")"
# shellcheck source=image/initrd/state-names.sh
. ./initrd/state-names.sh

work=$(mktemp -d)
trap 'rm -rf "$work"' EXIT

say() { printf '%s\n' "$*"; }

# Synthetic hashes, not real passwords.
yescrypt='$y$j9T$abcdefghijklmnopqrstuv$'$(printf '%043d' 0 | tr 0 A)
sha512='$6$saltsalt$'$(printf '%086d' 0 | tr 0 B)
rounds='$6$rounds=5000$salt/./$'$(printf '%086d' 0 | tr 0 c)

for hash in "$yescrypt" "$sha512" "$rounds"; do
    printf '%s\n' "$hash" > "$work/hash"
    [ "$(read_password_hash "$work/hash")" = "$hash" ]
    printf '%s' "$hash" > "$work/hash"
    [ "$(read_password_hash "$work/hash")" = "$hash" ]
done

for hash in '' '!' '*' '!*' 'plaintext' '$1$salt$abcdefghijklmnopqrstuv' \
    '$5$salt$'"$(printf '%043d' 0 | tr 0 A)" '$2b$10$'"$(printf '%053d' 0 | tr 0 A)" \
    "$sha512"A "${yescrypt%A}" '$6$saltsalt$'"$(printf '%085d' 0 | tr 0 B)" \
    '$6$rounds=5000$$'"$(printf '%086d' 0 | tr 0 B)" '$6$12345678901234567$'"$(printf '%086d' 0 | tr 0 B)"; do
    printf '%s\n' "$hash" > "$work/hash"
    if read_password_hash "$work/hash" > /dev/null; then
        printf 'Accepted invalid hash %s\n' "$hash" >&2
        exit 1
    fi
done
for suffix in '\n\n' '\r\n' '\000\n' '\nroot\n' ' \n' ':\n'; do
    printf "%s$suffix" "$sha512" > "$work/hash"
    if read_password_hash "$work/hash" > /dev/null; then
        printf 'Accepted hash with suffix %s\n' "$suffix" >&2
        exit 1
    fi
done
printf '%s\n' "$sha512" > "$work/target"
ln -sf "$work/target" "$work/hash"
if read_password_hash "$work/hash" > /dev/null; then
    printf 'Accepted a symlinked hash\n' >&2
    exit 1
fi

root=$work/root
state=$work/state
mkdir -p "$root/etc" "$state"
dropin=$root/etc/ssh/sshd_config.d/10-corridor-password.conf
install_ssh_password "$root" "$state"
[ ! -e "$dropin" ] && [ ! -e "$root/etc/corridor/ssh-password-hash" ]

printf 'not a hash\n' > "$state/ssh-password-hash"
[ "$(install_ssh_password "$root" "$state")" = \
    'corridor-state: invalid ssh-password-hash, SSH stays key-only' ]
[ ! -e "$dropin" ] && [ ! -e "$root/etc/corridor/ssh-password-hash" ]

printf '%s\n' "$yescrypt" > "$state/ssh-password-hash"
install_ssh_password "$root" "$state"
[ "$(cat "$root/etc/corridor/ssh-password-hash")" = "$yescrypt" ]
[ "$(stat -c %a "$root/etc/corridor/ssh-password-hash")" = 600 ]
[ "$(cat "$dropin")" = "$(printf 'PasswordAuthentication yes\nPermitRootLogin prohibit-password')" ]
printf 'PASS: state SSH password hash validation and installation\n'
