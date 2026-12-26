#!/bin/bash
# second rehearsal: hidden desktop at start, side snapping, restore by dragging, one title row in Brave, bar animations
export PYTHONDONTWRITEBYTECODE=1; A=~/.local/share/corridor-local/ada; M=~/.local/share/corridor-local/masaustu; O=$(mktemp -d /tmp/corridor-ov.XXXXXXXX) || exit 1; echo "Output: $O"
P(){ python3 -B $M/ptr.py "$@"; }; K(){ wtype -s 150 "$@"; sleep .7; }; s(){ grim -s .7 $O/$1.png; }
g(){ echo "$1: $(swaymsg -r -t get_tree | jq -c '[..|objects|select(.type=="workspace")|.name as $w|(..|objects|select(.pid? and (.type=="con" or .type=="floating_con")))|[$w,(.name|.[0:6]),.type[0:3],.rect.x,.rect.y,.rect.width,.rect.height,"d\(.deco_rect.height)",(.marks|join(","))]|map(tostring)|join(" ")]')"; }
swaymsg -q default_border normal 0; swaymsg -q workspace number 2; for t in X Y; do alacritty -T $t -o window.dynamic_title=false & sleep .5; done; swaymsg -q workspace number 1; alacritty -T Rapor -o window.dynamic_title=false & sleep 1; g once
bash $A/ust.sh >$O/ust.log 2>&1 & (cd $A; LD_PRELOAD=libgtk4-layer-shell.so.0 python3 -B dock2.py >$O/dock.log 2>&1) & bash $A/apply.sh >$O/wm.log 2>&1 & sleep 3; g "baslayinca"; swaymsg -q workspace number 2; sleep 1.2; g "2ye gecince"; swaymsg -q workspace number 1; sleep .5
P drag 500 82 1 400; sleep .9; g "sol kenara"; s 1; P drag 300 10 700 200; sleep 1.2; g "cekince eski boy"
P drag 640 210 1438 400; sleep .9; g "sag kenara"; P drag 900 10 500 200; sleep 1.2; g "geri"
P drag 500 200 300 230; sleep 1; g "biraz tasi (yapismamali)"
K -M logo -k Up -m logo; s 2; (P hover 720 899 2.5 &); sleep 1.25; for i in 1 2 3 4 5 6; do grim -g '0,760 1440x140' -s .5 $O/a$i.png; sleep .02; done; sleep .5; s 3; sleep 3; s 4
(P hover 300 0 2 &); sleep 2; s 5; sleep 2; K -M logo -k Down -m logo; g "geri al"
brave-browser --new-window https://example.com >/dev/null 2>&1 & sleep 5; g brave; s 6; K -M logo -k Up -m logo; sleep 1; g "brave buyuk"; K -M logo -k Down -m logo; sleep 1; g "brave geri"
grep -hE 'Error|Trace|rror:|success' $O/{ust,dock,wm}.log | grep -vE 'AT-SPI|atk' | head; echo DONE
