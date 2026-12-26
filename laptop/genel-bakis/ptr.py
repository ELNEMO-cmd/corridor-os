"""test helper: ptr.py drag X1 Y1 X2 Y2 | click X Y | move X Y | hover X Y SECONDS   (hidden test desktop, 1440x900)"""
import os, subprocess, sys, time
from types import SimpleNamespace as N
sys.path.insert(0, os.path.expanduser('~/.local/share/corridor/freefall/home-lib'))
assert 'HEADLESS-1' in subprocess.run(['swaymsg', '-r', '-t', 'get_outputs'], capture_output=True, text=True).stdout, 'hidden desktop only'
import freefall_pointer as fp
v, *a = sys.argv[1:]
hold = float(a.pop()) if v == 'hover' else 0
a = [int(x) for x in a]
args = dict(zip(('x1', 'y1', 'x2', 'y2'), a if v == 'drag' else a * 2)) if v in ('drag', 'hover') else dict(x=a[0], y=a[1], count=2 if v == 'double' else 1)
if v in ('drag', 'hover'):     # a person moves slower than the default; hover keeps the pointer in place
    fp.time = N(monotonic=time.monotonic, sleep=lambda t: time.sleep(max(t, .05)))
if v == 'hover':               # walk from the middle to the point without a button, then stay
    from pathlib import Path
    src = Path(fp.__file__).read_text().replace('button(272, True)', 'pass').replace('            button(272, False)\n        else:', '            time.sleep(HOLD)\n        else:')
    ns = dict(__name__='hover'); exec(compile(src, 'hover', 'exec'), ns); ns['HOLD'] = hold; ns['time'] = fp.time; fp.execute = ns['execute']
    args.update(x1=720, y1=450)
fp.execute(N(verb='drag' if v == 'hover' else 'click' if v == 'double' else v, args=args), N(label='HEADLESS-1', width=1440, height=900))
