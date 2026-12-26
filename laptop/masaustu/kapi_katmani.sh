#!/bin/bash
# root: put qemu-ada.sh between corridord and QEMU until the next reboot. "geri" removes it. Only while both doors are off.
set -eu
D=/run/systemd/system/corridord.service.d; Q=/run/corridor-ada/qemu-ada.sh
off(){ python3 -c "import json,sys;d=json.load(open('/run/corridor-display/status.json'));sys.exit(any(v['state'] not in ('stopped','failed') for v in d['doors'].values()) or bool(d['transaction']))"; }
for i in $(seq 1 60); do [ -s /run/corridor-display/status.json ] && break; sleep 1; done     # at boot
if [ "${1:-}" != geri ] && [ -f $D/50-ada.conf ] && cmp -s "$(dirname "$0")/qemu-ada.sh" $Q && [[ $(systemctl show -p ExecStart corridord) == *$Q* ]]; then echo "already in place"; exit 0; fi
off || { echo "a door is open; nothing changed"; exit 3; }
if [ "${1:-}" = geri ]; then rm -f $D/50-ada.conf
else
    install -D -o root -g root -m 755 "$(dirname "$0")/qemu-ada.sh" $Q
    mkdir -p $D; printf '[Service]\nExecStart=\nExecStart=/usr/bin/corridord /usr/share/corridor/examples/um5606.toml --qemu %s\n' $Q > $D/50-ada.conf
fi
systemctl daemon-reload; systemctl restart corridord; sleep 3; systemctl is-active corridord
