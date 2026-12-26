#!/bin/bash
# title bar: double click, pull out of maximized, drop at the edges, resize by the frame
A=~/.local/share/corridor-local/ada; M=~/.local/share/corridor-local/masaustu; O=$(mktemp -d /tmp/corridor-ov.XXXXXXXX) || exit 1; echo "Output: $O"; P(){ python3 -B $M/ptr.py "$@"; }
g(){ echo "$1: $(swaymsg -r -t get_tree | jq -c '[..|objects|select(.type=="floating_con" and .pid?)|[(.name|.[0:5]),.rect.x,.rect.y,.rect.width,.rect.height,.border,.current_border_width,(.marks|join(","))]]')"; }
swaymsg -q workspace number 1; bash $A/apply.sh >$O/wm.log 2>&1 & sleep 2; alacritty -T R -o window.dynamic_title=false & sleep 2; g acilis; grim -s .7 $O/1.png
P double 500 81; sleep 1; g "cift tik"; P double 500 9; sleep 1; g "cift tik geri"
P double 500 81; sleep 1; P drag 1200 9 900 300; sleep 1; g "buyukken cek"; grim -s .7 $O/2.png
Y=$(swaymsg -r -t get_tree | jq '[..|objects|select(.type=="floating_con" and .pid?)][0].rect.y'); P drag 700 $((Y-9)) 1439 400; sleep 1; g "sag"; P drag 1000 9 700 200; sleep 1; g "sagdan cek"
Y=$(swaymsg -r -t get_tree | jq '[..|objects|select(.type=="floating_con" and .pid?)][0].rect.y'); P drag 700 $((Y-9)) 0 300; sleep 1; g sol; P double 300 9; sleep 1; g "solda cift tik"; P double 300 9; sleep 1; g "geri"
read X Y W H < <(swaymsg -r -t get_tree | jq -r '[..|objects|select(.type=="floating_con" and .pid?)][0].rect|"\(.x) \(.y) \(.width) \(.height)"'); P drag $((X+W-1)) $((Y+300)) $((X+W-201)) $((Y+300)); sleep 1; g "kenardan boyutla"
P click $((X+W-201-14)) $((Y-9)); sleep 1; g "carpi"; grep -vE 'portal|a11y|dbus|^$|WARN' $O/wm.log | head; echo DONE
