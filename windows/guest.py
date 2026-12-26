#!/usr/bin/env python3
"""Minimal QEMU guest-agent / QMP client for test-install.sh (stdlib only).

  guest.py qga SOCK ping            exit 0 if the guest agent answers
  guest.py qga SOCK ps 'SCRIPT'     run PowerShell in the guest; print output, exit with its code
  guest.py qga SOCK shutdown
  guest.py qmp SOCK key KEY         press a key (QMP send-key, e.g. ret)
  guest.py qmp SOCK screendump FILE
  guest.py qmp SOCK status          print the QEMU run state
  guest.py qmp SOCK powerdown       request ACPI shutdown
"""
import base64, json, random, socket, sys, time


def conn(path, timeout):
    s = socket.socket(socket.AF_UNIX)
    s.settimeout(timeout)
    s.connect(path)
    return s, s.makefile('rwb')


def send(f, cmd, **args):
    f.write(json.dumps({'execute': cmd, 'arguments': args} if args else {'execute': cmd}).encode() + b'\n')
    f.flush()


def reply(f, tolerant=False):
    while True:  # skip QMP events and anything stale
        line = f.readline()
        if not line:
            raise ConnectionError('socket closed')
        try:
            msg = json.loads(line)
        except ValueError:
            continue
        if 'error' in msg and not tolerant:
            raise RuntimeError(msg['error'])
        if 'return' in msg:
            return msg['return']


def qga(path, timeout=10):
    s, f = conn(path, timeout)
    sid = random.randint(1, 2**31)
    send(f, 'guest-sync', id=sid)
    while reply(f, tolerant=True) != sid:  # drop stale replies/errors from earlier clients
        pass
    return s, f


def qga_ps(path, script, timeout):
    _, f = qga(path)
    script = "$ProgressPreference = 'SilentlyContinue'\n" + script  # else CLIXML progress noise on stderr
    enc = base64.b64encode(script.encode('utf-16-le')).decode()
    send(f, 'guest-exec', path='powershell.exe', **{'capture-output': True,
         'arg': ['-NoProfile', '-NonInteractive', '-ExecutionPolicy', 'Bypass', '-EncodedCommand', enc]})
    pid = reply(f)['pid']
    end = time.time() + timeout
    while time.time() < end:
        send(f, 'guest-exec-status', pid=pid)
        st = reply(f)
        if st.get('exited'):
            for k, out in (('out-data', sys.stdout), ('err-data', sys.stderr)):
                if k in st:
                    out.write(base64.b64decode(st[k]).decode('utf-8', 'replace'))
            return st.get('exitcode', 1)
        time.sleep(1)
    print(f'guest-exec timed out after {timeout}s', file=sys.stderr)
    return 124


def qmp(path):
    s, f = conn(path, 10)
    f.readline()  # greeting
    send(f, 'qmp_capabilities')
    reply(f)
    return s, f


def main(argv):
    kind, path, op, *rest = argv
    if kind == 'qga':
        if op == 'ping':
            _, f = qga(path, timeout=5)
            send(f, 'guest-ping')
            reply(f)
            return 0
        if op == 'ps':
            return qga_ps(path, rest[0], int(rest[1]) if len(rest) > 1 else 1800)
        if op == 'shutdown':
            _, f = qga(path)
            send(f, 'guest-shutdown')  # no reply on success
            return 0
    if kind == 'qmp':
        _, f = qmp(path)
        if op == 'key':
            send(f, 'send-key', keys=[{'type': 'qcode', 'data': rest[0]}])
        elif op == 'screendump':
            send(f, 'screendump', filename=rest[0])
        elif op == 'status':
            send(f, 'query-status')
            print(reply(f)['status'])
            return 0
        elif op == 'powerdown':
            send(f, 'system_powerdown')
        else:
            print(__doc__, file=sys.stderr)
            return 125
        reply(f)
        return 0
    print(__doc__, file=sys.stderr)
    return 125


if __name__ == '__main__':
    try:
        sys.exit(main(sys.argv[1:]))
    except (OSError, ConnectionError, RuntimeError) as e:
        print(f'guest.py: {e}', file=sys.stderr)
        sys.exit(125)  # transport error: distinct from a check's exit 1
