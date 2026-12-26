#!/bin/bash
# light check without Home and Brave: window manager + dock + top bar
A=~/.local/share/corridor-local/ada; M=~/.local/share/corridor-local/masaustu; O=$(mktemp -d /tmp/corridor-ov.XXXXXXXX) || exit 1; echo "Output: $O"; export PYTHONDONTWRITEBYTECODE=1
P(){ python3 -B $M/ptr.py "$@"; }; K(){ wtype -s 150 "$@"; sleep .6; }; s(){ grim -s 0.7 $O/$1.png; }
g(){ echo "$1: $(swaymsg -r -t get_tree | jq -c '[..|objects|select(.pid? and (.type=="con" or .type=="floating_con"))|[.name,.type[0:3],.rect.x,.rect.y,.rect.width,.rect.height,.border]|map(tostring)|join(" ")]')"; }
swaymsg -q workspace number 1; bash $A/ust.sh >$O/ust.log 2>&1 & (cd $A; LD_PRELOAD=libgtk4-layer-shell.so.0 python3 -B dock2.py >$O/dock.log 2>&1) & bash $A/apply.sh >$O/wm.log 2>&1 & sleep 3
swaymsg -q workspace number 1; alacritty -T Rapor -o window.dynamic_title=false & sleep 1.2; alacritty -T Notlar -o window.dynamic_title=false & sleep 1.5; g "iki pencere"; s 1
K -M logo -k Up -m logo; g buyut; s 2; (P hover 300 899 1.6 &) ; sleep 1.1; s 3; sleep 1.6; s 4; (P hover 300 0 1.6 &); sleep 1.1; s 5; sleep 1.5
K -M logo -k Down -m logo; g "geri al"; K -M logo -k Up -m logo; K -M logo -k Down -m logo; g "tekrar geri al"
P drag 500 108 500 1; sleep .9; g "uste surukle"; K -M logo -k Down -m logo
P drag 500 108 1100 300; sleep .9; g "saga tasir"; s 6; K -M logo -k Down -m logo; g "geri al"
K -M logo -k h -m logo; g kucult; s 7
(cd $M; LD_PRELOAD=libgtk4-layer-shell.so.0 python3 -B overview.py >$O/ov.log 2>&1) & swaymsg -q workspace number 2; alacritty -T Kod -o window.dynamic_title=false & sleep 2.5
K -M logo -k Tab -m logo; sleep 1; s 8; cat $O/ov.log | grep -E 'Error|Trace' ; K -k Escape
for f in ust dock wm; do echo "-- $f"; grep -vE 'portal|a11y|AT-SPI|atk|Deprecat|GLib.unix|if isinst|^$|dbus|\[info\]' $O/$f.log | head -5 | cut -c1-250; done; echo DONE
