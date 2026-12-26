#!/bin/bash
# Announce the kiosk sway session to the systemd user manager, so that desktop portals
# (screen sharing, file dialogs) can start: they require graphical-session.target.
export XDG_RUNTIME_DIR=${XDG_RUNTIME_DIR:-/run/user/$(id -u)}
for i in $(seq 1 120); do
  for s in "$XDG_RUNTIME_DIR"/sway-ipc.*.sock; do
    p=${s%.sock}; p=${p##*.}
    [ -S "$s" ] || continue
    # the kiosk session owns the "ultra" workspace; hidden test desktops do not
    timeout 3 swaymsg -s "$s" -r -t get_workspaces 2>/dev/null | grep -q '"ultra"' || continue
    [ -S "$XDG_RUNTIME_DIR/wayland-1" ] || continue
    systemctl --user set-environment SWAYSOCK="$s" WAYLAND_DISPLAY=wayland-1 XDG_CURRENT_DESKTOP=sway XDG_SESSION_TYPE=wayland
    # Without this flag Brave does not publish its pages, and the assistant cannot read them (4/4 vs 0/4).
    busctl --user set-property org.a11y.Bus /org/a11y/bus org.a11y.Status IsEnabled b true
    exec systemctl --user start corridor-session.target
  done
  sleep 1
done
echo "kiosk sway not found"; exit 1
