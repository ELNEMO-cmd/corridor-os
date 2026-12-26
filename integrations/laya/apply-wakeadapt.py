#!/usr/bin/env python3
"""Apply the reviewed local patch and atomically install the user KWS checkpoint.

No network, microphone, playback or service restart. --root permits a /tmp rehearsal.
"""
import argparse
import os
from pathlib import Path
import shutil
import subprocess
import tempfile


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--root',type=Path,default=Path.home()/'yerel-ajan/asistan')
    p.add_argument('--check',action='store_true')
    a=p.parse_args()
    here=Path(__file__).resolve().parent
    patch=(here/'live-wakeadapt.patch').read_bytes()
    source=here/'modeller/ses/ek.onnx'
    target=a.root/'modeller/ses/ek.onnx'
    if not target.is_file() or target.is_symlink():
        p.error('Existing regular ek.onnx is required for backup')
    subprocess.run(['patch','--batch','--dry-run','-d',str(a.root),'-p1'],input=patch,check=True)
    if a.check:return
    backup=target.with_name('ek.onnx.before-user')
    # Never overwrite the original user's rollback checkpoint.
    if not backup.exists():
        with backup.open('xb') as f, target.open('rb') as current:
            os.fchmod(f.fileno(),0o600)
            shutil.copyfileobj(current,f)
    subprocess.run(['patch','--batch','-d',str(a.root),'-p1'],input=patch,check=True)
    fd,name=tempfile.mkstemp(prefix='.ek-user-',dir=target.parent)
    try:
        with os.fdopen(fd,'wb') as f,source.open('rb') as model:
            shutil.copyfileobj(model,f)
            f.flush();os.fsync(f.fileno())
        os.replace(name,target)
    finally:
        Path(name).unlink(missing_ok=True)
    print('Local patch and user model installed; service was not restarted.')


if __name__=='__main__':main()
