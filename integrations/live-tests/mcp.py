#!/usr/bin/env python3
"""Live MCP harness for corridor-computer-use (guest-only path). Records per-call metrics.

usage: mcp.py BINARY DESKTOP SCRIPT.json OUT.json
SCRIPT: list of steps {"tool": name, "args": {...}, "fresh": true}  ("fresh" -> use last state_id)
Special: {"tool":"screenshot","save":"/tmp/x.png"}
"""
import base64, json, os, subprocess, sys, time

binary, desktop, script_path, out_path = sys.argv[1:5]
steps = json.load(open(script_path))
env = dict(HOME=os.environ.get('LIVE_ROOT_HOME', '/tmp/live-tests/roothome'), XDG_RUNTIME_DIR=os.environ.get('LIVE_ROOT_RUN', '/tmp/live-tests/rootrun'), PATH='/usr/bin:/bin',
           CORRIDOR_COMPUTER_AUDIT=os.environ.get('LIVE_ROOT_HOME', '/tmp/live-tests/roothome') + '/audit')
proc = subprocess.Popen(['sudo', '-n', 'env'] + [f'{k}={v}' for k, v in env.items()] + [binary, 'corridor-computer-use'],
                        stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, bufsize=0)
rid = 0
def call(method, params):
    global rid
    rid += 1
    proc.stdin.write((json.dumps(dict(jsonrpc='2.0', id=rid, method=method, params=params)) + '\n').encode())
    while True:
        line = proc.stdout.readline()
        if not line:
            raise RuntimeError('server closed: ' + proc.stderr.read().decode()[-500:])
        msg = json.loads(line)
        if msg.get('id') == rid:
            return msg

call('initialize', dict(protocolVersion='2025-11-25', capabilities={}, clientInfo=dict(name='live', version='0')))
state = None
results = []
for step in steps:
    args = dict(step.get('args', {}), desktop=desktop)
    if step.get('fresh') and state is not None:
        args['state_id'] = state
    t0 = time.monotonic()
    msg = call('tools/call', dict(name=step['tool'], arguments=args))
    dt = round((time.monotonic() - t0) * 1000)
    res = msg.get('result') or {}
    data = None
    image = None
    for c in res.get('content', []):
        if c.get('type') == 'text':
            try: data = json.loads(c['text'])
            except ValueError: data = c['text']
        if c.get('type') == 'image':
            image = c.get('data')
    if isinstance(data, dict) and data.get('state_id'):
        state = data['state_id']
    if image and step.get('save'):
        open(step['save'], 'wb').write(base64.b64decode(image))
    row = dict(tool=step['tool'], args={k: v for k, v in args.items() if k != 'desktop'}, ms=dt,
               is_error=bool(res.get('isError')) or 'error' in msg,
               data=data if not isinstance(data, dict) else {k: v for k, v in data.items() if k not in ('png',)})
    if 'error' in msg:
        row['data'] = msg['error']
    results.append(row)
    print(json.dumps(row, ensure_ascii=False)[:400], flush=True)
    if step.get('sleep'):
        time.sleep(step['sleep'])
proc.stdin.close()
proc.wait(timeout=10)
json.dump(results, open(out_path, 'w'), ensure_ascii=False, indent=1)
