#!/bin/bash
# A layer-shell launcher has no Sway toplevel to close. Let it see Alt+F4 itself.
set -eu
exec 8>"${XDG_RUNTIME_DIR:?}/corridor-fuzzel.lock"
flock -n 8 || exit 1
swaymsg -q 'mode corridor-pass-through'
restore() {
    workspace=$(swaymsg -rt get_workspaces | jq -r '.[] | select(.focused) | .name') || return 0
    case $workspace in
        zorin|windows|'') ;;
        ultra)
            # Home is a layer surface. An empty workspace has no focused
            # xdg-toplevel for the criteria-based restore below.
            swaymsg -q 'mode default' || :
            ;;
        *) swaymsg -q '[con_id=__focused__ workspace="^(?!zorin$|windows$).+$"] mode default' || : ;;
    esac
}
trap restore EXIT
/usr/bin/fuzzel --config "$(dirname "$0")/fuzzel.ini" --layer=overlay --show-actions --fields=name,generic,keywords --placeholder="Uygulama adı" 8>&-
