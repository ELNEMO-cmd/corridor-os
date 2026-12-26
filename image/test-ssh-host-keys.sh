#!/bin/sh
# Run with fakeroot: the test installs files as root:root.
set -eu
cd "$(dirname "$0")"
# shellcheck source=image/initrd/state-names.sh
. ./initrd/state-names.sh

work=$(mktemp -d)
trap 'rm -rf "$work"' EXIT
root=$work/root
state=$work/state

fail() { printf '%s\n' "$*" >&2; exit 1; }
mkkey() { ssh-keygen -q -t "$1" -N '' -f "$state/ssh-host-keys/ssh_host_$1_key"; }
mode() { stat -c %a "$1"; }

# No state or no key directory: nothing installed, success.
install_ssh_host_keys "$root" "$state"
mkdir -p "$state/ssh-host-keys"
install_ssh_host_keys "$root" "$state"
[ ! -e "$root/etc/ssh" ] || fail "installed keys from an empty directory"

# Saved pairs are restored byte for byte with the right modes.
mkkey ed25519
mkkey rsa
install_ssh_host_keys "$root" "$state"
for t in ed25519 rsa; do
    cmp "$state/ssh-host-keys/ssh_host_${t}_key" "$root/etc/ssh/ssh_host_${t}_key"
    cmp "$state/ssh-host-keys/ssh_host_${t}_key.pub" "$root/etc/ssh/ssh_host_${t}_key.pub"
    [ "$(mode "$root/etc/ssh/ssh_host_${t}_key")" = 600 ] || fail "private key mode"
    [ "$(mode "$root/etc/ssh/ssh_host_${t}_key.pub")" = 644 ] || fail "public key mode"
done
[ ! -e "$root/etc/ssh/ssh_host_ecdsa_key" ] || fail "invented a missing type"

# Incomplete pair, garbage key and symlinks are ignored.
rm -rf "$root"
mkkey ecdsa
rm "$state/ssh-host-keys/ssh_host_ecdsa_key.pub"
rm "$state/ssh-host-keys/ssh_host_rsa_key"
printf 'not a key\n' > "$state/ssh-host-keys/ssh_host_rsa_key"
rm "$state/ssh-host-keys/ssh_host_ed25519_key"
ln -s /etc/passwd "$state/ssh-host-keys/ssh_host_ed25519_key"
install_ssh_host_keys "$root" "$state"
[ -z "$(ls "$root/etc/ssh" 2>/dev/null)" ] || fail "installed an unusable key"

# A symlinked directory is refused.
rm -rf "$root" "$work/real"
mv "$state/ssh-host-keys" "$work/real"
ln -s "$work/real" "$state/ssh-host-keys"
install_ssh_host_keys "$root" "$state"
[ ! -e "$root/etc/ssh" ] || fail "followed a symlinked key directory"
echo "ssh host key tests passed"
