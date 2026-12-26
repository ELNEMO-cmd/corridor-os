#!/bin/sh
# One-command live acceptance run against a RUNNING door (harmless apps only; no mail, no deletes).
#   sudo is required (qemu-guest-agent sockets are root-only).
#   usage: integrations/live-tests/run-live.sh windows|zorin [path/to/corridor-assistant]
# Opens calc in the guest, runs scenarios/<door>-calc.json through corridor-computer-use, prints a metrics table and
# leaves screenshots + JSON in $OUT (default /tmp/live-tests/<door>-<timestamp>).
set -eu
door=$1; bin=${2:-/usr/bin/corridor-assistant}
here=$(cd "$(dirname "$0")" && pwd)
OUT=${OUT:-/tmp/live-tests/$door-$(date +%Y%m%d-%H%M%S)}; mkdir -p "$OUT" /tmp/live-tests/roothome /tmp/live-tests/rootrun
state=$(sudo -n corridor status | python3 -c "import json,sys;d=json.load(sys.stdin)['doors']['$door'];print(d['state'],d['booted'])")
if [ "$state" != "running True" ]; then
  echo "door $door is not running/booted ($state): start it with 'sudo corridor start $door' (a first start can fail with 'QMP disconnected' while the host miner still holds the eGPU; start again)" >&2
  exit 3
fi
case $door in
  windows)
    sudo -n python3 /usr/bin/corridor-windows-guest qga /run/corridor/windows.qga ps \
      'schtasks /create /f /tn corridor-live-calc /sc once /st 23:59 /ru corridor /it /tr calc.exe | out-null; schtasks /run /tn corridor-live-calc | out-null; Start-Sleep 3; schtasks /delete /f /tn corridor-live-calc | out-null' 60 ;;
  zorin)
    sudo -n python3 "$here/qga_exec.py" /run/corridor/zorin.qga --user kullanici --session -- 'setsid -f gnome-calculator >/dev/null 2>&1; sleep 3' ;;
  *) echo "door must be windows or zorin" >&2; exit 2 ;;
esac
sed "s#OUT/#$OUT/#g" "$here/scenarios/$door-calc.json" > "$OUT/scenario.json"
python3 "$here/mcp.py" "$bin" "$door" "$OUT/scenario.json" "$OUT/result.json"
python3 "$here/summarize.py" "$door" "$OUT/result.json"
echo "artifacts: $OUT"
