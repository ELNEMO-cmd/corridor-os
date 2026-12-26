#!/usr/bin/env python3
"""Drive `corridor-assistant worker` like the Home bridge, with a scripted approval policy.

usage: worker.py BINARY TASK OUT.json [--execute] [--approve screen,session,...] [--deny irreversible,...]
       [--profile freefall] [--mode auto] [--turns 6] [--timeout 180] [--op ask|act]
Every confirm event is answered per kind; unknown kinds are denied. Records events + timing.
"""
import argparse, json, os, select, subprocess, time

ap = argparse.ArgumentParser()
ap.add_argument('binary'); ap.add_argument('task'); ap.add_argument('out')
ap.add_argument('--execute', action='store_true')
ap.add_argument('--approve', default='session,screen')
ap.add_argument('--deny', default='')
ap.add_argument('--profile', default='freefall')
ap.add_argument('--provider', default='openai-compatible:qwen4-35b-a3b')
ap.add_argument('--mode', default='auto')
ap.add_argument('--turns', type=int, default=6)
ap.add_argument('--timeout', type=int, default=180)
ap.add_argument('--op', default='ask')
a = ap.parse_args()
approve = set(filter(None, a.approve.split(',')))
settings = dict(provider=a.provider, cwd=os.environ['HOME'], terminal=False, confirm_screen=True, output='',
                timeout=a.timeout, max_turns=a.turns, key_file='', profile=a.profile, screen_mode=a.mode, execute=a.execute)
env = dict(os.environ, CORRIDOR_STEP_LOG='stderr')
t0 = time.monotonic()
p = subprocess.Popen([a.binary, 'worker'], stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, env=env)
p.stdin.write((json.dumps(dict(op=a.op, text=a.task, settings=settings, trace='live-' + str(int(time.time()))), ensure_ascii=False) + '\n').encode()); p.stdin.flush()
events, steps = [], []
buf = b''
while True:
    r, _, _ = select.select([p.stdout, p.stderr], [], [], 1)
    if p.stderr in r:
        line = p.stderr.readline()
        if line:
            try: steps.append(json.loads(line))
            except ValueError: pass
    if p.stdout in r:
        line = p.stdout.readline()
        if not line:
            break
        ev = json.loads(line)
        ev['_t'] = round(time.monotonic() - t0, 2)
        events.append(ev)
        print(json.dumps(ev, ensure_ascii=False)[:300], flush=True)
        if ev.get('event') == 'confirm':
            ok = ev['kind'] in approve and ev['kind'] not in a.deny.split(',')
            p.stdin.write((json.dumps(dict(op='approve', id=ev['id'], approve=ok)) + '\n').encode()); p.stdin.flush()
        if ev.get('event') == 'result':
            break
    if time.monotonic() - t0 > a.timeout + 30:
        p.kill(); break
try: p.wait(5)
except subprocess.TimeoutExpired: p.kill()
for line in p.stderr.read().decode(errors='replace').splitlines():
    try: steps.append(json.loads(line))
    except ValueError: pass
json.dump(dict(task=a.task, elapsed=round(time.monotonic() - t0, 2), events=events, steps=steps), open(a.out, 'w'), ensure_ascii=False, indent=1)
print('elapsed', round(time.monotonic() - t0, 2), 'steps', [s.get('event') for s in steps])
