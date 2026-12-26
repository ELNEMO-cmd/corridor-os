#!/bin/bash
# Corridor desktops overview (Super+Tab): wait for the kiosk session, then run it. systemd restarts it.
export XDG_RUNTIME_DIR=/run/user/$(id -u)
while :; do
  for s in $(ls -t $XDG_RUNTIME_DIR/sway-ipc.*.sock 2>/dev/null); do
    # Skip sockets left behind by a dead compositor.
    export SWAYSOCK=$s; swaymsg -r -t get_workspaces 2>/dev/null | grep -q '"ultra"' && break; SWAYSOCK=
  done
  if [ -n "$SWAYSOCK" ]; then
    WAYLAND_DISPLAY=$(python3 -I -c '
import glob, os, socket
for p in sorted(glob.glob(os.environ["XDG_RUNTIME_DIR"] + "/wayland-[0-9]")):
    s = socket.socket(socket.AF_UNIX)
    try: s.connect(p); print(os.path.basename(p)); break
    except OSError: pass')
    export WAYLAND_DISPLAY; [ -n "$WAYLAND_DISPLAY" ] && break
  fi
  sleep 2
done
LD_PRELOAD=libgtk4-layer-shell.so.0 exec python3 -B "$(dirname "$0")/overview.py"
