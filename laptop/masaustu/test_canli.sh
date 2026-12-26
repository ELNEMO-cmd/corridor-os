#!/bin/bash
# NEST: env NEST_TAIL=80 night/nest.sh OUT 90 dbus-run-session -- bash ada/test_canli.sh   (isolated hidden desktop)
A=~/.local/share/corridor-local/ada; M=~/.local/share/corridor-local/masaustu; O=${O:-$(mktemp -d /tmp/corridor-ov.XXXXXXXX)} || exit 1; mkdir -p -- "$O" || exit 1; echo "Output: $O"; export PYTHONDONTWRITEBYTECODE=1
L=$XDG_RUNTIME_DIR/lib; mkdir -p $L; cp ~/.local/share/corridor/freefall/home-lib/*.py $L/; cp $A/home-panel $A/home-panel.css $L/
P(){ python3 -B $M/ptr.py "$@"; }
K(){ wtype -s 150 "$@"; sleep ${W:-.7}; }
o(){ echo "$1: $(swaymsg -r -t get_tree | jq -c '[..|objects|select(.type=="workspace")|.name as $w|(..|objects|select(.pid? and (.type=="con" or .type=="floating_con"))|[$w,(.name|.[0:8]),.type[0:3],.rect.x,.rect.y,.rect.width,.rect.height,"d\(.deco_rect.height)",(if .focused then "*" else "" end)]|map(tostring)|join(" "))]')"; }
s(){ grim -s 0.7 $O/$1.png; }
swaymsg -q workspace ultra
LD_PRELOAD=libgtk4-layer-shell.so.0 python3 -B -c "import sys,runpy; sys.path[:0]=['$L','/usr/lib/corridor']; runpy.run_path('$L/home-panel',run_name='__main__')" >$O/home.log 2>&1 & sleep 3
bash $A/ust.sh >$O/ust.log 2>&1 & (cd $A && LD_PRELOAD=libgtk4-layer-shell.so.0 python3 -B dock2.py >$O/dock.log 2>&1) & bash $A/apply.sh >$O/wm.log 2>&1 &
(cd $M && LD_PRELOAD=libgtk4-layer-shell.so.0 python3 -B overview.py >$O/ov.log 2>&1) & sleep 4; s 01-home
swaymsg -q workspace number 1; sleep 1.5; s 02-bos
alacritty -T Rapor -o window.dynamic_title=false & sleep 1.5; s 03-pencere; K -M logo -k Up -m logo; s 04-buyuk
(P hover 700 0 3 &); sleep 2.4; s 05-ust; sleep 1.2; P hover 700 75 .3; P hover 700 400 1; s 05b-cikis; (P hover 700 899 3 &); sleep 2.4; s 06-alt; sleep 2.5
K -M logo -k h -m logo; o kucult; s 07-kucuk; P click 670 805; sleep 1; o "dock ile geri"; s 08-geri
swaymsg -q workspace ultra; sleep 1; s 09-home
for f in home ust dock wm ov; do echo "-- $f"; grep -vE 'portal|a11y|Deprecat|GLib.unix|if isinst|^$|dbus|\[info\]' $O/$f.log | head -6 | cut -c1-250; done
echo DONE
