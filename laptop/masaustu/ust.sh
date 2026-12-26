#!/bin/bash
set -eu
cd -- "$(dirname -- "$0")"
theme=/usr/share/corridor/ultra
stylesheet=$(/usr/bin/python3 /usr/lib/corridor/home_preferences.py) || stylesheet=
# Only replace the stock process or this copy in our session.
python3 -B - "$theme/waybar.json" "$PWD/waybar.json" <<'PY'
import os, signal, sys
from pathlib import Path
for proc in Path('/proc').glob('[0-9]*'):
    try:
        if proc.stat().st_uid != os.getuid() or proc.joinpath('exe').resolve()!=Path('/usr/bin/waybar').resolve():
            continue
        if b'SWAYSOCK='+os.fsencode(os.environ['SWAYSOCK']) not in (proc/'environ').read_bytes().split(b'\0'):
            continue
        args = (proc/'cmdline').read_bytes().split(b'\0')
        if any(os.fsencode(path) in args for path in sys.argv[1:]):
            os.kill(int(proc.name), signal.SIGTERM)
    except OSError:
        continue
PY
echo "$$" > "$XDG_RUNTIME_DIR/ada-waybar.pid"
(sleep 1; swaymsg -q -t send_tick ada-ready) &
css=$XDG_RUNTIME_DIR/ada-waybar.css
printf '@import url("%s");\nwindow#waybar > box { transition: opacity 200ms ease-out; opacity: 1; }\nwindow#waybar.hidden > box { opacity: 0; }\n#custom-ajan { color: #d9c4ff; font-weight: 600; padding: 0 13px; margin-left: 2px; border-radius: 12px; }\n#custom-ajan:hover { background: rgba(209,165,255,.17); }\n' "${stylesheet:-$theme/waybar.css}" > "$css"
exec /usr/bin/waybar -c "$PWD/waybar.json" -s "$css"
