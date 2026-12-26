#!/bin/bash
# Install the Zorin-like desktop (ada/ + masaustu/) into the live session; waits while a door (Windows/Zorin) is on screen.
#   kur.sh        install     kur.sh geri   go back to the previous version
set -eu
B=$HOME/.local/share/corridor-local; H=$HOME/.local/share/corridor/freefall/home-lib; U=$HOME/.config/systemd/user; Y=$B/yedek-zorin-oncesi
if [ "${1:-}" = geri ]; then
  systemctl --user disable --now corridor-ustbar || true
  cp $Y/dock/* $B/dock/; cp $Y/home/* $H/; cp $Y/masaustu/* $B/masaustu/; cp $Y/corridor-window-move.service $U/; rm -f $U/corridor-ustbar.service
  systemctl --user daemon-reload; systemctl --user restart corridor-window-move corridor-dock corridor-masaustu corridor-freefall-home
  systemd-run --user --collect /usr/lib/corridor/start-waybar; echo "geri alındı"; exit
fi
while python3 -c "
import json,subprocess,sys
w=json.loads(subprocess.run(['swaymsg','-r','-t','get_workspaces'],capture_output=True,text=True,check=True).stdout)
m=json.loads(subprocess.run(['swaymsg','-r','-t','get_binding_state'],capture_output=True,text=True,check=True).stdout)
sys.exit(0 if any(x['focused'] and x['name'] in ('zorin','windows') for x in w) or m['name']!='default' else 1)"; do sleep 2; done
if [ ! -d $Y ]; then mkdir -p $Y/{dock,home,masaustu}; cp $B/dock/{dock2.py,dock2.css} $Y/dock/; cp $H/{home-panel,home-panel.css} $Y/home/; (cd $B/masaustu; for f in core.py overview.py overview.css; do git show c921627:$f > $Y/masaustu/$f; done); cp $U/corridor-window-move.service $Y/; fi
cp $B/ada/{dock2.py,dock2.css,pencere.py,apply.sh,ust.sh,waybar.json,parmak.sh} $B/dock/; cp $B/ada/{home-panel,home-panel.css} $H/
unit(){ printf '[Unit]\nDescription=%s\nAfter=corridor-session.service\nStartLimitIntervalSec=0\n\n[Service]\nExecStart=/usr/bin/bash %%h/.local/share/corridor-local/dock/%s\nRestart=always\nRestartSec=3\nUnsetEnvironment=LD_PRELOAD\n\n[Install]\nWantedBy=default.target\n' "$2" "$3" > $U/$1; }
unit corridor-window-move.service "Corridor window manager: floating windows, snapping, title bar buttons" apply.sh
unit corridor-ustbar.service "Corridor top bar that hides under windows" ust.sh
systemctl --user daemon-reload; systemctl --user enable corridor-window-move corridor-ustbar
systemctl --user restart corridor-freefall-home; sleep 5; systemctl --user restart corridor-ustbar; sleep 1
systemctl --user restart corridor-dock corridor-masaustu corridor-window-move; sleep 6
systemctl --user is-active corridor-freefall-home corridor-ustbar corridor-dock corridor-masaustu corridor-window-move; pgrep -a waybar
swaymsg -r -t get_tree | jq -c '[..|objects|select(.pid? and (.type=="con" or .type=="floating_con"))|[.app_id,.type[0:3],.rect.x,.rect.y,.rect.width,.rect.height]]'
out=$(mktemp -d /tmp/corridor-kur.XXXXXXXX)
grim -s 0.5 "$out/kuruldu.png"
date; echo "KURULDU ($out/kuruldu.png)"
