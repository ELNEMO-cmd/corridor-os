"""Restore the user-owned runtime onto exec tmpfs (kiosk home is noexec)."""
import fcntl
import hashlib
import json
import os
from pathlib import Path
import shutil
import sys
import tarfile
import tempfile


def store():
    return Path.home() / ".local/share/corridor/freefall"


def prepare(runtime):
    source = store()
    archive = source / "runtime.tar.gz"
    manifest = json.loads((source / "runtime.json").read_text())
    if not isinstance(manifest, dict) or manifest.get("python") != list(sys.version_info[:2]):
        raise ValueError("Freefall Python sürümü değişti; çalışma ortamını yeniden kurun.")
    lock = os.open(runtime / "restore.lock", os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
    try:
        fcntl.flock(lock, fcntl.LOCK_EX)
        venv = runtime / "venv"
        stamp = venv / ".corridor-runtime"
        if stamp.is_file() and stamp.read_text() == manifest.get("sha256"):
            return str(venv / "bin/python")
        with archive.open("rb") as f:
            digest = hashlib.file_digest(f, "sha256").hexdigest()
            f.seek(0)
            if digest != manifest.get("sha256"):
                raise ValueError("Freefall arşiv doğrulaması başarısız; yeniden kurun.")
            with tempfile.TemporaryDirectory(prefix="restore-", dir=runtime) as work:
                work = Path(work)
                with tarfile.open(fileobj=f, mode="r:gz") as tar:
                    for member in tar.getmembers():
                        if not (member.name == "venv" or member.name.startswith("venv/")):
                            raise ValueError("Freefall arşiv yolu geçersiz.")
                    tar.extractall(work, filter="data")
                restored = work / "venv"
                if not (restored / "bin/python").is_file():
                    raise ValueError("Freefall arşivinde Python yok.")
                if venv.exists():
                    # Only this task's disposable runtime, never the persistent
                    # archive or the user's source tree.
                    shutil.rmtree(venv)
                restored.rename(venv)
                (venv / ".corridor-runtime").write_text(digest)
        return str(venv / "bin/python")
    finally:
        os.close(lock)
