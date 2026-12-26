"""Bounded, local-only training traces. No raw tool output or credential fields."""
from collections import Counter
from contextlib import contextmanager
from contextvars import ContextVar
import uuid
import wave
import json
import os
from pathlib import Path
import re
import stat
import threading
import time

_LOCK = threading.Lock()
_CONTEXT = ContextVar("laya_trace_audio", default=None)
MAX_BYTES = 1_000_000_000
MAX_AGE = 30 * 86400


@contextmanager
def baglam(pcm, started=None, goose_available=None):
    """Audio stays inside this local worker context, never in the wire request."""
    token = _CONTEXT.set((uuid.uuid4().hex, pcm, started, goose_available))
    try:
        yield
    finally:
        _CONTEXT.reset(token)


def _dizin(path):
    path.mkdir(mode=0o700, parents=True, exist_ok=True)
    info = path.lstat()
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid():
        raise OSError("unsafe trace directory")
    path.chmod(0o700)
    return path


def _budama(root, now=None):
    now = time.time() if now is None else now
    files = []
    candidates = list(root.glob("*.jsonl"))
    audio = root / "ses"
    if audio.is_dir() and not audio.is_symlink():
        for day in audio.iterdir():
            if day.is_dir() and not day.is_symlink():
                candidates.extend(day.glob("*.wav"))
    for path in candidates:
        info = path.lstat()
        if stat.S_ISREG(info.st_mode) and info.st_uid == os.getuid():
            files.append((info.st_mtime, info.st_size, path))
    total = sum(size for _, size, _ in files)
    for stamp, size, path in sorted(files):
        if now - stamp > MAX_AGE or total > MAX_BYTES:
            path.unlink(missing_ok=True)
            total -= size
    for path in (audio.iterdir() if audio.is_dir() and not audio.is_symlink() else []):
        if path.is_dir() and not path.is_symlink():
            try:
                path.rmdir()
            except OSError:
                pass


def durum(metin, plan, sonuc):
    if not isinstance(metin, str) or not metin.strip():
        return "anlaşılmadı", "boş"
    result = sonuc if isinstance(sonuc, dict) else {}
    status = result.get("status", "")
    error = str(result.get("error") or "").lower()
    if ("goose" in error or result.get("goose") is True) and any(w in error for w in ("missing", "unavailable", "yok", "offline")):
        return "anlaşılmadı", "Goose YOK"
    if status in ("unsure", "offline", "error", "rejected") or result.get("reason") in ("empty", "asr_error"):
        return "anlaşılmadı", "belirsiz"
    if not plan and status not in ("done", "confirm", "cancelled"):
        return "anlaşılmadı", "belirsiz"
    return "anlaşıldı", None
_SECRET = re.compile(r"(?i)\b(?:parola\w*|şifre\w*|sifre\w*|password|token|secret|api[_ -]?key|authorization|cookie)\b\s*(?:[:=]|\s)\s*(?:bearer\s+)?(?:\"[^\"]*\"|'[^']*'|\S+)")
_EMAIL = re.compile(r"[\w.+-]+@[\w.-]+\.[a-zA-Z]{2,}")


def temiz(value):
    if isinstance(value, dict):
        return {str(k)[:80]: ("[MASK]" if re.search(r"(?i)parola|şifre|sifre|password|token|secret|key|cookie|kime|govde|body|authorization", str(k)) else temiz(v))
                for k, v in list(value.items())[:32]}
    if isinstance(value, (list, tuple)):
        return [temiz(v) for v in value[:16]]
    if isinstance(value, str):
        value = _SECRET.sub("[MASK]", value)
        value = re.sub(r"(?i)\bbearer\s+\S+|\b(?:sk|ghp|github_pat)[_-][A-Za-z0-9_-]{12,}", "[MASK]", value)
        value = re.sub(r"(https?://)[^/@\s]+:[^/@\s]+@", r"\1[MASK]@", value)
        value = re.sub(r"https?://\S+", lambda m: m[0].split('?')[0].split('#')[0], value)
        return _EMAIL.sub("[EMAIL]", value)[:512]
    return value if value is None or type(value) in (bool, int, float) else type(value).__name__


def kaydet(metin, kademe, plan, sonuc, sure, *, phase="command", pcm=None, kimlik=None):
    """Best effort local trace; raw audio is explicitly requested and may contain secrets."""
    try:
        root = _dizin(Path(os.environ.get("LAYA_TRACE_DIR", str(Path.home() / ".local/share/laya/izler"))))
        context = _CONTEXT.get()
        if context:
            cid, audio, started, goose_available = context
            kimlik = kimlik or cid
            pcm = audio if pcm is None else pcm
            if started is not None:
                sure = time.monotonic() - started
        kimlik = kimlik or uuid.uuid4().hex
        if context and goose_available is False and isinstance(sonuc, dict) and sonuc.get("suggested_tier") in ("T1", "T2", "T3"):
            sonuc = dict(sonuc, error="goose_unavailable")
        state, reason = durum(metin, plan, sonuc)
        row = dict(ts=time.time(), id=kimlik, metin=metin, kademe=kademe, plan=plan,
                   sonuc=sonuc, sure=round(sure, 4), phase=phase, durum=state, neden=reason)
        with _LOCK:
            _budama(root)
            if pcm is not None and os.environ.get("LAYA_TRACE_AUDIO", "1") == "1":
                if not isinstance(pcm, bytes) or len(pcm) % 2 or len(pcm) > 16000 * 2 * 120:
                    raise ValueError("invalid trace PCM")
                folder = _dizin(root / "ses")
                folder = _dizin(folder / time.strftime("%Y-%m-%d"))
                path = folder / (uuid.uuid4().hex + ".wav")
                fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
                with os.fdopen(fd, "wb") as f:
                    with wave.open(f, "wb") as w:
                        w.setparams((1, 2, 16000, 0, "NONE", ""))
                        w.writeframes(pcm)
                row["ses"] = str(path.relative_to(root))
                row["ses_sure"] = round(len(pcm) / 32000, 3)
            raw = (json.dumps(temiz(row), ensure_ascii=False, allow_nan=False) + "\n").encode()
            fd = os.open(root / (time.strftime("%Y-%m-%d") + ".jsonl"),
                         os.O_WRONLY | os.O_CREAT | os.O_APPEND | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600)
            with os.fdopen(fd, "ab") as f:
                info = os.fstat(f.fileno())
                if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid():
                    return False
                os.fchmod(f.fileno(), 0o600)
                f.write(raw)
            _budama(root)
        return True
    except (OSError, ValueError, TypeError):
        return False


def ozet(root=None):
    root = Path(root or os.environ.get("LAYA_TRACE_DIR", str(Path.home() / ".local/share/laya/izler")))
    rows, feedback, gaps = [], {}, []
    for path in sorted(root.glob("*.jsonl")):
        if path.is_symlink():
            continue
        for line in path.read_text().splitlines():
            try:
                row = json.loads(line)
            except ValueError:
                continue
            if row.get("phase") == "gap":
                gaps.append(row)
            elif row.get("phase") == "feedback":
                feedback[row.get("id")] = row.get("sonuc", {}).get("deger")
            elif row.get("phase") in ("command", "plan", "execution", "conversation", "missed_wake", "background"):
                rows.append(row)
    return dict(toplam=len(rows), kayiplar=gaps,
        anlasilmayanlar=[r for r in rows if r.get("durum") == "anlaşılmadı"],
        yanlis_anlasilanlar=[r for r in rows if feedback.get(r.get("id")) == "yanlis"],
        kacan_uyanislar=[r for r in rows if r.get("phase") == "missed_wake"],
        kademe_dagilimi=dict(Counter(r.get("kademe") or "yok" for r in rows)))


def main():
    import argparse
    parser = argparse.ArgumentParser(description="Yerel konuşma günlüğü; yanlış anlama yalnız kullanıcı değerlendirmesidir.")
    parser.add_argument("islem", choices=("ozet", "degerlendir"))
    parser.add_argument("id", nargs="?")
    parser.add_argument("deger", nargs="?", choices=("dogru", "yanlis"))
    args = parser.parse_args()
    if args.islem == "ozet":
        print(json.dumps(ozet(), ensure_ascii=False, indent=2))
    elif args.id and args.deger:
        kaydet("", None, [], dict(deger=args.deger), 0, phase="feedback", kimlik=args.id)
    else:
        parser.error("degerlendir ID dogru|yanlis")


if __name__ == "__main__":
    main()
