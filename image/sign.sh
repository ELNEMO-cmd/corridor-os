#!/bin/bash
# Sign the corridor UKI with the owner's MOK key (kept outside the repo) and verify it.
# usage: image/sign.sh   -> mkosi.output/corridor.signed.efi  (unsigned corridor.efi is left as is)
set -euo pipefail
cd "$(dirname "$0")"
keys=${CORRIDOR_KEYS:-$HOME/.config/corridor/keys}
in=mkosi.output/corridor.efi
out=mkosi.output/corridor.signed.efi
# mkosi.output/ is root-owned (mkosi runs under sudo), so write the signed file with sudo too
sudo sbsign --key "$keys/mok.key" --cert "$keys/mok.crt" --output "$out" "$in"
sbverify --cert "$keys/mok.crt" "$out"
