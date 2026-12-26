#!/bin/bash
set -eu
cd -- "$(dirname -- "$0")"
export XDG_RUNTIME_DIR=${XDG_RUNTIME_DIR:-/run/user/$(id -u)}
if [[ ! -S ${SWAYSOCK:-} ]]; then
for i in $(seq 1 60); do
  for SWAYSOCK in /run/user/$(id -u)/sway-ipc.*.sock; do swaymsg -s "$SWAYSOCK" -r -t get_workspaces >/dev/null 2>&1 && break; done
  [ -S "${SWAYSOCK:-/nonexistent}" ] && break; sleep 2
done
[ -S "${SWAYSOCK:-/nonexistent}" ] || { echo "no sway socket"; exit 1; }
fi
export SWAYSOCK
if [[ -z ${WAYLAND_DISPLAY:-} ]]; then
  for display in "$XDG_RUNTIME_DIR"/wayland-[0-9]*; do
    if [[ -S $display ]]; then export WAYLAND_DISPLAY=${display##*/}; break; fi
  done
fi
swaymsg "floating_modifier Mod4 normal" >/dev/null
# 1.5 gives 1920x1200 of room on the 2880x1800 panel; sway would pick 2 by itself.
scale=$(cat "$HOME/.config/corridor/ekran-olcegi" 2>/dev/null || true)
if [[ $scale =~ ^[12]([.][0-9]+)?$ ]]; then swaymsg "output eDP-1 scale $scale" >/dev/null
elif [[ -n $scale ]]; then echo "ekran-olcegi: '$scale' is not a scale between 1 and 2.99, for example 1.5" >&2; fi
# Overlapping windows: only a click changes the focus. New windows float from their first frame, so nothing splits.
swaymsg "focus_follows_mouse no" >/dev/null; swaymsg "mouse_warping none" >/dev/null
swaymsg 'for_window [app_id="^(?!org[.]corridor[.]Home$|corridor-zorin$|corridor-windows$)"] floating enable' >/dev/null
swaymsg 'for_window [class=".*"] floating enable' >/dev/null
# The Windows viewer maps with a fixed size, so sway floats it and shows it 1024x768 in the corner.
# One rule each: swaymsg would cut a list at its commas and run the rest on the focused window at once.
for c in 'fullscreen disable' 'floating disable' 'fullscreen enable'; do
  swaymsg "for_window [app_id=\"^corridor-(windows|zorin)\$\"] $c" >/dev/null || true
done
# The assistant from anywhere, also on the Zorin and Windows screens: those run in a mode of their own, where a key that is
# not named again does nothing. Copilot key or Ctrl+Super+Space: talk (hold it: let go to send). Ctrl+Super+D: dictate here.
A='exec gapplication action org.corridor.Home'
for mode in '' 'mode "corridor-pass-through" '; do
  for k in 'bindcode --no-repeat --inhibited Mod4+Shift+201' 'bindsym --no-repeat --inhibited Ctrl+Mod4+space'; do
    swaymsg "$mode$k $A talk" >/dev/null || true
    swaymsg "$mode${k/--no-repeat/--release} $A talk-release" >/dev/null || true
  done
  swaymsg "${mode}bindsym --no-repeat --inhibited Ctrl+Mod4+d $A dictate" >/dev/null || true
done
# Super+Space: Home's Apps page here too, instead of the image's separate purple list. Only in the default mode:
# on the Zorin and Windows screens these keys belong to the guest.
swaymsg "mode \"default\" bindsym --no-repeat Mod4+space $A apps" >/dev/null || true
# The Super (Windows) key by itself opens the same page, ready to type a name; again closes it. pencere.py tells a tap from a drag.
for k in Super_L Super_R; do
  swaymsg "mode \"default\" bindsym --no-repeat $k nop ada-super" >/dev/null || true
  swaymsg "mode \"default\" bindsym --release $k nop ada-super-up" >/dev/null || true
done
# Point at a window: Ctrl+Super+B takes the one in front, Ctrl+Super+click the one under the pointer; again lets go. Its title says [SEÇİLİ]
# and the assistant takes "bunu" for exactly this window. --add: the window manager keeps notes of its own as marks.
for k in 'bindsym --no-repeat Ctrl+Mod4+b' 'bindsym --whole-window Ctrl+Mod4+button1'; do
  swaymsg "$k mark --add --toggle SEÇİLİ" >/dev/null || true
done
# Individual borders are applied by pencere.py after checking the workspace.
for c in 'font pango:Inter 9' 'titlebar_padding 10 2' 'default_border normal 0' 'default_floating_border normal 3' 'titlebar_border_thickness 0' 'title_align center' 'tiling_drag enable' \
  'client.focused #16222e #16222e #f2f6fa #a0e4e0 #16222e' 'client.focused_inactive #0d151f #0d151f #b4c5d5 #0d151f #0d151f' \
  'client.unfocused #0d151f #0d151f #8fa2b3 #0d151f #0d151f'; do
  swaymsg "$c" >/dev/null
done
LD_PRELOAD=libgtk4-layer-shell.so.0 exec /usr/bin/python3 -IB "$PWD/pencere.py"
