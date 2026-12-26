#!/bin/bash
# Door shortcuts must not start one door while the other is running (an accidental
# Ctrl+Super+F1/F2 would take the RTX from the running door).
set -u
cd "$(dirname "$0")"
script=$PWD/mkosi.extra/usr/lib/corridor/workspace-switch
work=$(mktemp -d)
trap 'rm -rf "$work"' EXIT
mkdir -p "$work/bin"
for tool in swaymsg notify-send logger; do
    printf '#!/bin/bash\n[[ " $* " == *" -t get_workspaces "* ]] && { echo "[]"; exit 0; }\necho "%s $*" >> "%s/calls"\n' "$tool" "$work" > "$work/bin/$tool"
    chmod +x "$work/bin/$tool"
done
fails=0
run() {  # run <name> <zorin state> <windows state> <target> <expected regex> <forbidden regex>
    local name=$1 zorin=$2 windows=$3 target=$4 want=$5 deny=$6
    : > "$work/calls"
    printf '{"ok":true,"timestamp":%s,"doors":{"zorin":{"state":"%s","booted":true},"windows":{"state":"%s","booted":true}}}\n' \
        "$(date +%s)" "$zorin" "$windows" > "$work/status.json"
    PATH="$work/bin:$PATH" XDG_RUNTIME_DIR=$work CORRIDOR_STATUS=$work/status.json CORRIDOR_ASCII=/nonexistent \
        bash "$script" left "$target" >/dev/null 2>&1
    if grep -qE "$want" "$work/calls" && ! grep -qE "$deny" "$work/calls"; then
        echo "ok   $name"
    else
        echo "FAIL $name"; sed 's/^/       /' "$work/calls"; fails=1
    fi
}
run windows-blocked-by-zorin running stopped windows 'notify-send' 'corridor-start'
run zorin-blocked-by-windows stopped running zorin 'notify-send' 'corridor-start'
run blocked-while-other-starts starting stopped windows 'notify-send' 'corridor-start'
run start-when-both-off stopped stopped windows 'corridor-start windows' 'notify-send'
run open-running-door running running windows 'corridor-open windows' 'corridor-start|notify-send'
exit $fails
