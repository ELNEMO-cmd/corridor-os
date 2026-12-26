#!/bin/bash
# NEST_SCALE=1.5 NEST_TAIL=60 dbus-run-session -- bash night/nest.sh OUT 60 bash ada/test_super.sh   (isolated hidden desktop)
# Super alone opens Apps and closes it; Super with another key, or held for a drag, does not.
A=~/.local/share/corridor-local/ada; H=~/.local/share/corridor-local/asistan/home; O=${O:-$(mktemp -d /tmp/corridor-ov.XXXXXXXX)}; echo "Output: $O"; export PYTHONDONTWRITEBYTECODE=1
L=$XDG_RUNTIME_DIR/lib; mkdir -p $L; cp ~/.local/share/corridor/freefall/home-lib/*.py $L/; cp $H/*.py $H/home-panel $H/home-panel.css $L/
export XDG_CONFIG_HOME=$XDG_RUNTIME_DIR/config XDG_STATE_HOME=$XDG_RUNTIME_DIR/state ASISTAN_EV=$XDG_RUNTIME_DIR/ev ASISTAN_GUNLUK=$XDG_RUNTIME_DIR/g; mkdir -p $XDG_CONFIG_HOME/corridor $ASISTAN_EV; cp ~/.config/corridor/{apps.json,ekran-olcegi} $XDG_CONFIG_HOME/corridor/; echo false > $XDG_CONFIG_HOME/corridor/agent-wake
s(){ sleep 1.1; grim -s .5 $O/$1.png; }; n(){ echo "$1: $(swaymsg -rt get_tree | jq '[..|objects|select(.app_id?=="Alacritty")]|length') terminal"; }
swaymsg -q workspace number 1
LD_PRELOAD=libgtk4-layer-shell.so.0 python3 -B -c "import sys,runpy; sys.path[:0]=['$L','/usr/lib/corridor']; runpy.run_path('$L/home-panel',run_name='__main__')" >$O/home.log 2>&1 & sleep 3
bash $A/apply.sh >$O/wm.log 2>&1 & sleep 3; alacritty & sleep 1.5; s 0-bos
wtype -s 200 -k Super_L; s 1-super; wtype -s 200 alac; s 2-yazinca; wtype -s 200 -k Return; sleep 1.2; n "yaz + Enter"
wtype -s 200 -k Super_L; s 3-acik; wtype -s 200 -k Super_L; s 4-ikinci-basista-kapali
wtype -s 200 -M logo -k Left -m logo; s 5-super-sol-ok-apps-yok
wtype -s 200 -P Super_L -s 900 -p Super_L; s 6-uzun-basma-apps-yok
echo DONE
