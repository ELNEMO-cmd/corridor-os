#!/bin/bash
# run through night/nest.sh: real clicks, drags and keys on the overview
cd "$(dirname "$0")"; O=${O:-$(mktemp -d /tmp/corridor-ov.XXXXXXXX)} || exit 1; mkdir -p -- "$O" || exit 1; echo "Output: $O"
S(){ swaymsg -q "$@"; }
K(){ wtype -s 150 "$@"; sleep .6; }
show(){ python3 -B -c "
import core; s=core.read_state(); print('$1:', s.focused, {d.number:(d.mode,' '.join(w.title for w in d.windows)) for d in s.desktops}, 'odak', [w.title for d in s.desktops for w in d.windows if w.focused])"; }
drag(){ S seat - cursor set $1 $2; sleep .2; S seat - cursor press button1; for i in 1 2 3 4 5 6 7 8; do S seat - cursor set $(($1+($3-$1)*i/8)) $(($2+($4-$2)*i/8)); sleep .05; done; sleep .3; S seat - cursor release button1; sleep .9; }
S workspace number 1
for t in Rapor Notlar Kod; do alacritty -T $t -o window.dynamic_title=false & sleep .5; done
S workspace number 2; for t in Muzik Sohbet; do alacritty -T $t -o window.dynamic_title=false & sleep .5; done; S workspace number 1; sleep .4
LD_PRELOAD=libgtk4-layer-shell.so.0 python3 -B overview.py & P=$!; sleep 2.5
show baslangic
K -M logo -k Tab -m logo; grim $O/1.png
if [ -n "$DRAG" ]; then eval "$DRAG"; else
K -k 2; show "klavye 2"; grim $O/2.png
K -k i; show "I (izgara)"
K -k n; show "N (yeni masaustu)"; grim $O/3.png
K -k Return; show "Enter (git)"
K -M logo -k Tab -m logo; K -k Escape; fi
kill -0 $P && echo "surec ayakta"; for i in 4 5 6 7; do S workspace number $i; alacritty -T "P$i uzun bir pencere basligi" -o window.dynamic_title=false & sleep .5; done
K -M logo -k Tab -m logo; grim $O/4.png
echo DONE
