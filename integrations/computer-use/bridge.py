#!/usr/bin/env python3
"""One bounded, silent host exchange. Embedded in corridor-assistant; no service/port.
All input admission and verification belong to Rust Retained<GuestDriver>.
"""
import base64
import fcntl
import json
import os
from pathlib import Path
import random
import socket
import stat
import sys
import time
import types

MAX_REPLY = 24 * 1024 * 1024


class QGA:
    def __init__(self, path):
        self.path = path

    def call(self, cmd, args=None, t=15):
        deadline = time.monotonic() + min(t, 20)
        with socket.socket(socket.AF_UNIX) as s:
            s.settimeout(max(0.001, deadline - time.monotonic()))
            s.connect(self.path)
            pending = bytearray()

            def line():
                while b'\n' not in pending:
                    s.settimeout(max(0.001, deadline - time.monotonic()))
                    chunk = s.recv(min(65536, MAX_REPLY + 1 - len(pending)))
                    if not chunk or len(pending) >= MAX_REPLY:
                        raise RuntimeError('QGA response limit or EOF')
                    pending.extend(chunk)
                raw, _, rest = bytes(pending).partition(b'\n')
                pending[:] = rest
                return raw

            # A client that timed out earlier may have left its reply in the channel.
            # guest-sync with a fresh random id discards it, so this command can never
            # read another command's (e.g. an earlier input's) result.
            token = random.randint(1, 2**31 - 1)
            s.sendall(json.dumps(dict(execute='guest-sync', arguments=dict(id=token))).encode() + b'\n')
            while True:
                raw = line().lstrip(b'\xff')
                try:
                    synced = json.loads(raw).get('return') == token
                except ValueError:
                    synced = False
                if synced:
                    break
            s.sendall(json.dumps(dict(execute=cmd, arguments=args or {})).encode() + b'\n')
            return json.loads(line())

    def run(self, source, request):
        # JSON stdin transported as one argument; never a shell or interpolated script.
        pid = self.call('guest-exec', dict(path='/usr/bin/python3',
            arg=['-c', source, json.dumps(request, ensure_ascii=False)],
            **{'capture-output': True}))['return']['pid']
        deadline = time.monotonic() + 18
        while time.monotonic() < deadline:
            result = self.call('guest-exec-status', dict(pid=pid), t=max(.001, deadline-time.monotonic()))['return']
            if result.get('exited'):
                if result.get('exitcode') or result.get('out-truncated'):
                    raise RuntimeError('Guest helper failed or truncated')
                return json.loads(base64.b64decode(result.get('out-data', ''), validate=True))
            time.sleep(.05)
        # No retry: a guest-exec timeout may have already applied the input.
        raise TimeoutError('Guest result uncertain')


def load_uia(source):
    module = types.ModuleType('corridor_uia_embedded')
    exec(compile(source, 'uia_host.py', 'exec'), module.__dict__)
    return module


def handle(req, uia, zorin_source, qga_factory=QGA):
    desktop = req.get('desktop')
    if desktop not in ('windows', 'zorin'):
        raise ValueError('Invalid desktop')
    if desktop == 'windows':
        # Share the installed bridge's serial mailbox and pending-input state.
        # Selection happens BEFORE dispatch; a socket failure never retries via QGA.
        path = os.environ.get('CORRIDOR_UIA_SOCK', '/run/corridor-uia/uia.sock')
        if Path(path).is_socket():
            deadline = time.monotonic() + 20
            with socket.socket(socket.AF_UNIX) as client:
                client.settimeout(20)
                client.connect(path)
                client.sendall(json.dumps(req, ensure_ascii=False).encode() + b'\n')
                out = bytearray()
                while b'\n' not in out:
                    client.settimeout(max(.001, deadline-time.monotonic()))
                    chunk = client.recv(min(65536, MAX_REPLY+1-len(out)))
                    if not chunk or len(out) >= MAX_REPLY:
                        raise RuntimeError('UIA bridge limit or EOF')
                    out.extend(chunk)
                return json.loads(out.split(b'\n', 1)[0])
        qga = qga_factory(os.environ.get('CORRIDOR_WINDOWS_QGA', '/run/corridor/windows.qga'))
        uia.q = qga.call
        return uia.handle(req)
    qga = qga_factory(os.environ.get('CORRIDOR_ZORIN_QGA', '/run/corridor/zorin.qga'))
    return qga.run(zorin_source, req)


def main():
    # Sources are supplied only by the embedding Rust binary, never MCP arguments.
    raw = sys.stdin.buffer.read(256 * 1024 + 1)
    if len(raw) > 256 * 1024:
        raise ValueError('Bridge input limit')
    req = json.loads(raw)
    uia_source = req.pop('_uia_source', None)
    zorin_source = req.pop('_zorin_source', None)
    if uia_source is None:
        uia_source = Path(__file__).parents[1].joinpath('uia/uia_host.py').read_text()
    if zorin_source is None:
        zorin_source = Path(__file__).with_name('zorin_guest.py').read_text()
    desktop = req.get('desktop')
    if desktop not in ('windows', 'zorin'):
        raise ValueError('Invalid desktop')
    # Serialize the existing guest mailbox across MCP processes. No watchdog/startup.
    root = Path(os.environ.get('XDG_RUNTIME_DIR', '/tmp')) / ('corridor-computer-' + str(os.getuid()))
    root.mkdir(mode=0o700, exist_ok=True)
    meta = root.lstat()
    if not stat.S_ISDIR(meta.st_mode) or meta.st_uid != os.getuid() or stat.S_IMODE(meta.st_mode) != 0o700:
        raise RuntimeError('Unsafe lock directory')
    fd = os.open(root / (desktop + '.lock'), os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600)
    try:
        meta = os.fstat(fd)
        if not stat.S_ISREG(meta.st_mode) or meta.st_uid != os.getuid() or stat.S_IMODE(meta.st_mode) != 0o600:
            raise RuntimeError('Unsafe lock file')
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        result = handle(req, load_uia(uia_source), zorin_source)
        encoded = json.dumps(result, ensure_ascii=False).encode()
        if len(encoded) > MAX_REPLY:
            raise ValueError('Bridge output limit')
        sys.stdout.buffer.write(encoded + b'\n')
    finally:
        os.close(fd)


if __name__ == '__main__':
    try:
        main()
    except Exception:
        print('{"ok":false,"status":"uncertain","error":"Guest channel unavailable; never retried"}')
