#!/usr/bin/env python3
"""Tiny qga client: qga.py SOCK [--timeout N] [--user U] -- shell command (runs /bin/sh -c in guest)."""
import base64, json, random, socket, sys, time

def main():
    args = sys.argv[1:]
    sock = args.pop(0)
    timeout = 120
    user = None
    stdin = None
    session = False
    while args and args[0] != '--':
        k = args.pop(0)
        if k == '--timeout': timeout = int(args.pop(0))
        elif k == '--user': user = args.pop(0)
        elif k == '--stdin': stdin = open(args.pop(0), 'rb').read()
        elif k == '--session': session = True
    args.pop(0)
    cmd = ' '.join(args)
    if session:
        cmd = ('export XDG_RUNTIME_DIR=/run/user/1000 WAYLAND_DISPLAY=wayland-0 XDG_SESSION_TYPE=wayland '
               'DBUS_SESSION_BUS_ADDRESS=unix:path=/run/user/1000/bus; ' + cmd)
    if user:
        cmd = "runuser -u %s -- /bin/bash -lc %s" % (user, json.dumps(cmd))
    s = socket.socket(socket.AF_UNIX); s.settimeout(30); s.connect(sock)
    f = s.makefile('rwb')
    def send(c, **a):
        f.write(json.dumps({'execute': c, 'arguments': a} if a else {'execute': c}).encode() + b'\n'); f.flush()
    def reply(tol=False):
        while True:
            line = f.readline()
            if not line: raise ConnectionError('closed')
            try: m = json.loads(line)
            except ValueError: continue
            if 'error' in m and not tol: raise RuntimeError(m['error'])
            if 'return' in m: return m['return']
    sid = random.randint(1, 2**31)
    send('guest-sync', id=sid)
    while reply(True) != sid: pass
    a = {'path': '/bin/bash', 'arg': ['-c', cmd], 'capture-output': True}
    if stdin is not None: a['input-data'] = base64.b64encode(stdin).decode()
    send('guest-exec', **a)
    pid = reply()['pid']
    end = time.time() + timeout
    while time.time() < end:
        send('guest-exec-status', pid=pid)
        st = reply()
        if st.get('exited'):
            for k, o in (('out-data', sys.stdout.buffer), ('err-data', sys.stderr.buffer)):
                if k in st: o.write(base64.b64decode(st[k])); o.flush()
            return st.get('exitcode', 1)
        time.sleep(0.5)
    print('timeout', file=sys.stderr); return 124

sys.exit(main())
