"""Boot-partition access through the running Zorin guest, which has that partition mounted read-write.
usage: esp.py check | put <uki>      (root; never writes the block device behind the guest's back)"""
import base64, hashlib, json, random, socket, sys, time
s = socket.socket(socket.AF_UNIX); s.connect('/run/corridor/zorin.qga'); s.settimeout(120); f = s.makefile('rwb')
def read():
    while True:
        line = f.readline()
        if not line: raise SystemExit('Zorin yanıt vermedi')
        r = json.loads(line)
        if 'return' in r or 'error' in r: return r
def call(name, **args):
    f.write(json.dumps({'execute': name, 'arguments': args}).encode() + b'\n'); f.flush(); r = read()
    if 'error' in r: raise SystemExit(f"{name}: {r['error']}")
    return r['return']
def sh(cmd):
    pid = call('guest-exec', path='/bin/bash', arg=['-c', cmd], **{'capture-output': True})['pid']
    while True:
        st = call('guest-exec-status', pid=pid)
        if st.get('exited'): break
        time.sleep(.2)
    out = base64.b64decode(st.get('out-data', '')).decode(errors='replace').strip()
    if st.get('exitcode'): raise SystemExit('Zorin: ' + (base64.b64decode(st.get('err-data', '')).decode(errors='replace').strip() or out or str(st['exitcode'])))
    return out
sid = random.randint(1, 1 << 30); f.write(json.dumps({'execute': 'guest-sync', 'arguments': {'id': sid}}).encode() + b'\n'); f.flush()
while read().get('return') != sid: pass
B = '/boot/efi/EFI'
if sys.argv[1] == 'check':
    free = sh(f"set -e; mountpoint -q /boot/efi; test -f {B}/corridor2/grubx64.efi; test -f {B}/corridor2/shimx64.efi; test -f {B}/corridor2/mmx64.efi; findmnt -no OPTIONS /boot/efi | grep -q '^rw'; echo $(( $(stat -f -c '%a*%S' /boot/efi) / 1048576 ))")
    print('Açılış bölümü Zorin üzerinden erişilebilir, boş', free, 'MB')
    done = sh(f"test -f {B}/corridor3/grubx64.efi && echo var || echo yok")
    if int(free) < 32 and done == 'yok': raise SystemExit('açılış bölümünde yer yok')
else:
    data = open(sys.argv[2], 'rb').read(); tmp = B + '/corridor3/grubx64.new'
    sh(f"set -e; mkdir -p {B}/corridor3; cp {B}/corridor2/shimx64.efi {B}/corridor2/mmx64.efi {B}/corridor3/")
    h = call('guest-file-open', path=tmp, mode='wb')
    try:
        for i in range(0, len(data), 1 << 20):
            part = data[i:i + (1 << 20)]
            n = call('guest-file-write', handle=h, **{'buf-b64': base64.b64encode(part).decode()})['count']
            assert n == len(part)
        call('guest-file-flush', handle=h)
    finally:
        call('guest-file-close', handle=h)
    want = hashlib.sha256(data).hexdigest()
    got = sh(f"sync; echo 1 > /proc/sys/vm/drop_caches; sha256sum {tmp} | cut -d' ' -f1")
    if got != want: sh(f"rm -f {tmp}"); raise SystemExit('açılış dosyası bozuk kopyalandı')
    sh(f"set -e; mv -f {tmp} {B}/corridor3/grubx64.efi; sync; for x in shimx64 mmx64; do cmp {B}/corridor2/$x.efi {B}/corridor3/$x.efi; done; test $(sha256sum {B}/corridor3/grubx64.efi | cut -d' ' -f1) = {want}")
    print('Açılış dosyası yazıldı ve doğrulandı (Zorin üzerinden).')
