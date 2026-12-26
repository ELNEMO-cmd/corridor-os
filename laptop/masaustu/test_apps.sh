#!/bin/bash
# NEST: NEST_SCALE=1.5 NEST_TAIL=80 dbus-run-session -- bash night/nest.sh OUT 90 bash ada/test_apps.sh   (isolated hidden desktop)
# dbus-run-session goes OUTSIDE: keys run their command from the hidden sway, which would otherwise reach the real Home.
# One Apps page everywhere: above windows, on an empty desktop and in Home. Only a terminal is opened, never Brave or ChatGPT.
A=~/.local/share/corridor-local/ada; H=~/.local/share/corridor-local/asistan/home; M=~/.local/share/corridor-local/masaustu
O=${O:-$(mktemp -d /tmp/corridor-ov.XXXXXXXX)} || exit 1; mkdir -p -- "$O"; echo "Output: $O"; export PYTHONDONTWRITEBYTECODE=1
L=$XDG_RUNTIME_DIR/lib; mkdir -p $L; cp ~/.local/share/corridor/freefall/home-lib/*.py $L/; cp $H/*.py $H/home-panel $H/home-panel.css $L/
export CORRIDOR_HOME_LIB=$L XDG_CONFIG_HOME=$XDG_RUNTIME_DIR/config; mkdir -p $XDG_CONFIG_HOME/corridor; cp ~/.config/corridor/{apps.json,ekran-olcegi} $XDG_CONFIG_HOME/corridor/
K(){ wtype -s 200 "$@"; sleep 1.2; }; s(){ grim -s 0.6 $O/$1.png; }
wins(){ swaymsg -r -t get_tree | jq -c '[..|objects|select(.type=="workspace")|.name as $w|(..|objects|select(.pid? and (.type=="con" or .type=="floating_con"))|$w+":"+(.app_id//"?"))]'; }
fuz(){ pgrep -x fuzzel -s 0 >/dev/null && echo "  MOR LISTE ACIK" || echo "  mor liste yok"; }
ok(){ echo "$1: pencereler $(wins)"; }
swaymsg -q workspace ultra
LD_PRELOAD=libgtk4-layer-shell.so.0 python3 -B -c "import sys,runpy; sys.path[:0]=['$L','/usr/lib/corridor']; runpy.run_path('$L/home-panel',run_name='__main__')" >$O/home.log 2>&1 & sleep 3
(cd $A && LD_PRELOAD=libgtk4-layer-shell.so.0 python3 -B dock2.py >$O/dock.log 2>&1) & bash $A/apply.sh >$O/wm.log 2>&1 & sleep 4
swaymsg -q workspace number 1; alacritty -T Rapor -o window.dynamic_title=false & sleep 2; ok "1 terminal"
K -M logo -k space -m logo; ok "Super+Space"; fuz; s 01-pencere-ustu
K chat; s 02-ara-chat
K -M logo -k space -m logo; s 11-ikinci-super
K -M logo -k space -m logo; K -k Escape; s 12-esc
K -M logo -k space -m logo; python3 -B $M/ptr.py click 60 300; sleep 1; s 13-disina-tikla
K -M logo -k space -m logo; K alacritty; K -k Return; sleep 1; ok "Enter: 1. masaustunde 2 terminal"; s 03-acildi
(python3 -B $M/ptr.py hover 558 899 3 &); sleep 1.6; python3 -B $M/ptr.py click 558 828; sleep 1.5; s 06-dock-dugmesi; K -k Escape
K -M logo -k space -m logo; swaymsg -q workspace number 3; sleep 1.2; s 14-masaustu-degisti
K -M logo -k space -m logo; s 04-bos-masaustu; K alacritty; K -k Return; sleep 1.5; ok "bos masaustunde acildi: 3"
swaymsg -q workspace ultra; sleep 1; K -M logo -k space -m logo; s 05-home; K alacritty; K -k Return; sleep 1.5; ok "Home'dan acildi: yeni masaustu"
cat $XDG_CONFIG_HOME/corridor/apps.json
for f in home dock wm; do echo "-- $f"; grep -vE 'portal|a11y|Deprecat|GLib.unix|if isinst|^$|dbus|\[info\]' $O/$f.log | head -12 | cut -c1-250; done
echo DONE
