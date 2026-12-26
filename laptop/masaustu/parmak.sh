#!/bin/bash
# Three-finger swipe between Home and the numbered desktops, like Zorin's workspaces.
#   parmak.sh next|previous    no wrap-around; "next" on the last desktop opens a new one unless that one is empty
set -euo pipefail
dir=${1:?next|previous}
# One swipe at a time: the second of two quick swipes starts from where the first one ends.
exec 8>"${XDG_RUNTIME_DIR:?}/corridor-parmak.lock"; flock -w 2 8 || exit 0
here=$(swaymsg -r -t get_workspaces | jq -r '.[] | select(.focused).name')
case $here in
    zorin) [[ $dir == next ]] && exec /usr/lib/corridor/door-swipe inner-right; exec /usr/lib/corridor/door-swipe inner-left ;;
    ultra) here=0 ;;
    *[!0-9]*|'') exit 0 ;;
esac
target=$(swaymsg -r -t get_tree | jq -r --argjson here "$here" --arg dir "$dir" '
    [.. | objects | select(.type == "workspace" and (.name | test("^[1-9][0-9]*$")))
        | {n: (.name | tonumber), used: ((.nodes + .floating_nodes) | length > 0)}] | sort_by(.n)
    | if $dir == "next" then
        ([.[] | select(.n > $here)][0].n)
        // (if $here == 0 or any(.[]; .n == $here and .used) then $here + 1 else empty end)
      elif $here == 0 then empty
      else ([.[] | select(.n < $here)][-1].n) // "ultra" end')
[[ -n $target ]] || exit 0
wipe=right; [[ $dir == next ]] && wipe=left
/usr/lib/corridor/workspace-switch "$wipe" "$target" 8>&-
