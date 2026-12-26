"""Kimliği doğrulanmış tek mikrofon akışı. Dosya, oynatıcı ve gerçek eylem yok."""

import base64
import json
import select
import io
import os
import re
import shutil
import socket
import subprocess
import threading
import time
import wave
from collections import deque
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

BOY = 1280  # 40 ms, 16 kHz, tek kanal s16le
ISTEK = {"op": "audio", "format": "s16le", "rate": 16000, "channels": 1, "v": 1}


class Whisper:
    def __init__(self, yol, dil="tr"):
        self.dil = dil
        self.cli = shutil.which("whisper-cli")
        if not self.cli or not yol.is_file():
            raise FileNotFoundError("whisper-cli veya small modeli eksik")
        self.yol = yol

    def __call__(self, pcm):
        wav = io.BytesIO()
        with wave.open(wav, "wb") as w:
            w.setparams((1, 2, 16000, 0, "NONE", ""))
            w.writeframes(pcm)
        ctx = max(512, len(pcm) // 320 + 96)
        # Bu CLI sürümünde -f - için düz metin stdout ayrıca seçilmeli.
        p = subprocess.run(
            [
                self.cli,
                "-ng",
                "-m",
                str(self.yol),
                "-l",
                self.dil,
                "-t",
                "6",
                "-ac",
                str(ctx),
                "-nt",
                "-np",
                "-nf",
                "-bs",
                "3",
                "-bo",
                "1",
                "--prompt",
                "Tarayıcıyı aç. Sesi kıs. Terminali aç. Saat kaç? YouTube, Gmail, GitHub, Brave, Windows, Zorin. Dur.",
                "-f",
                "-",
                "-otxt",
                "-of",
                "-",
            ],
            input=wav.getvalue(),
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            env=dict(os.environ, CUDA_VISIBLE_DEVICES=""),
            check=True,
            timeout=25,
        )
        metin = " ".join(p.stdout.decode().split())
        # Yalnız açık uygulama açma kalıbında, katalog adıyla birebir eşleştir.
        # Dosya, arama sorgusu ve serbest metni değiştirme.
        from .sema import APPS

        es = re.fullmatch(r"([a-zA-Z ]{2,40}) aç[.!?]?", metin, re.IGNORECASE)
        if es:
            ad = es[1].replace(" ", "").lower()
            if ad in APPS and " " in es[1]:
                return ad + " aç"
        return metin


class FasterWhisper:
    """Keep the fw venv and weights warm; one CPU inference at a time."""
    def __init__(self, yol, dil="tr"):
        python = Path(os.environ.get("LAYA_FW_PYTHON", str(Path.home() / ".venvs/fw/bin/python")))
        threads = max(1, min(64, int(os.environ.get("LAYA_ASR_THREADS", "16"))))
        self.kilit = threading.Lock()
        self.proc = subprocess.Popen([str(python), "-B", str(Path(__file__).with_name("fw_worker.py")),
                           str(yol), dil, str(threads)], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                           stderr=subprocess.DEVNULL, env=dict(os.environ, CUDA_VISIBLE_DEVICES="", HF_HUB_OFFLINE="1",
                                    TRANSFORMERS_OFFLINE="1", OPENBLAS_NUM_THREADS="1"),
                           bufsize=0)
        try:
            if self._read(120) != {"ready": True}:
                raise RuntimeError("faster-whisper yüklenemedi")
        except Exception:
            self.close()
            raise

    def _read(self, timeout):
        end = time.monotonic() + timeout
        buf = bytearray()
        while len(buf) < 32768:
            remaining = end - time.monotonic()
            if remaining <= 0 or not select.select([self.proc.stdout], [], [], remaining)[0]:
                raise TimeoutError("faster-whisper zaman aşımı")
            byte = self.proc.stdout.read(1)
            if not byte:
                raise RuntimeError("faster-whisper kapandı")
            if byte == b"\n":
                return json.loads(buf)
            buf.extend(byte)
        raise ValueError("ASR yanıt sınırı")

    def __call__(self, pcm):
        with self.kilit:
            if len(pcm) % 2 or len(pcm) > 16000 * 2 * 120:
                raise ValueError("Geçersiz PCM")
            try:
                payload = memoryview(json.dumps(dict(pcm=base64.b64encode(pcm).decode())).encode() + b"\n")
                while payload:
                    size = self.proc.stdin.write(payload)
                    if not size:
                        raise BrokenPipeError
                    payload = payload[size:]
                result = self._read(30)
                if "error" in result:
                    raise RuntimeError("ASR hatası")
                return result["text"]
            except (OSError, RuntimeError, ValueError):
                self.close()  # A timed-out reply must never become the next command's text.
                raise

    def close(self):
        if self.proc.poll() is None:
            self.proc.kill()
        self.proc.wait()
        self.proc.stdin.close()
        self.proc.stdout.close()


class UyanisGunlugu:
    """Bounded energy VAD for speech for which KWS never fired; CPU ASR only."""
    def __init__(self):
        self.frames = deque(maxlen=200)  # eight seconds, including pre-roll
        self.noise = deque([50.] * 50, maxlen=50)
        self.speech = self.silence = 0

    def clear(self):
        self.frames.clear()
        self.speech = self.silence = 0

    def al(self, pcm, rms):
        threshold = max(250, min(1600, sorted(self.noise)[10] * 3))
        self.noise.append(rms)
        self.frames.append(pcm)
        if rms >= threshold:
            self.speech += 1
            self.silence = 0
        else:
            self.silence += 1
        if self.speech < 3:
            while len(self.frames) > 5:
                self.frames.popleft()
        if self.speech >= 3 and (self.silence >= 15 or len(self.frames) == 200):
            value = b"".join(self.frames)
            self.clear()
            return value
        if self.silence >= 15:
            self.speech = 0


def uyanis_incele(yaz, pcm):
    from .izler import kaydet
    start = time.monotonic()
    try:
        text = yaz(pcm)
        missed = bool(re.search(r"(?i)\b(?:jarvis|carvis|harry\s+jarvis)\b", text))
        kaydet(text, None, [], dict(status="unsure", reason="kaçan uyanış" if missed else "uyanış yok",
               speech_energy=True, wake_detected=False), time.monotonic() - start,
               phase="missed_wake" if missed else "background", pcm=pcm)
    except (OSError, RuntimeError, subprocess.SubprocessError, ValueError):
        kaydet("", None, [], dict(status="error", reason="asr_error"), time.monotonic() - start,
               phase="background", pcm=pcm)


class Dinle:
    """Akışlı enerji VAD. Uyanıştan önceki ses komuta girmez."""

    def __init__(self, algila, bekle=True, incele=None):
        self.algila, self.bekle = algila, bekle
        self.incele = incele
        self.audit = UyanisGunlugu()
        self.pre = deque(maxlen=50)
        self.wake_pcm = b""
        self.taban = deque(maxlen=50)
        self.tampon = deque(maxlen=3000)
        self.sifirla()

    def sifirla(self):
        self.uyandir = self.algila() if self.bekle else None
        self.tampon.clear()
        self.audit.clear()
        self.pre.clear()
        self.wake_pcm = b""
        self.dinliyor = not self.bekle
        self.esik = None
        if not self.bekle:
            self.uyandir = None
        self.sure = self.konusma = self.sessiz = 0

    def al(self, pcm, gonder):
        import math

        # Paketli s16le kaynak x86 ve ARM little endian sunucuda çalışır.
        x = memoryview(pcm).cast("h")
        rms = math.sqrt(sum(v * v for v in x) / len(x))
        if not self.dinliyor:
            self.pre.append(pcm)
            self.taban.append(rms)
            if self.uyandir(pcm):
                self.dinliyor = True
                self.wake_pcm = b"".join(self.pre)
                self.pre.clear()
                self.audit.clear()
                self.uyandir = None
                self.esik = max(180, min(1600, sorted(self.taban)[len(self.taban) // 5] * 2.8))
                gonder(event="wake", status="listening", level=0)
            elif self.incele:
                fragment = self.audit.al(pcm, rms)
                if fragment:
                    self.incele(fragment)
            return
        if self.sure == 0 and not self.bekle:
            gonder(event="wake", status="listening", level=0)
        self.sure += 1
        if self.esik is None:  # uyanışsız mod: ilk 0,4 sn oda gürültüsü tabanı
            self.taban.append(rms)
            if self.sure < 10:
                return
            self.esik = max(180, min(1600, sorted(self.taban)[len(self.taban) // 2] * 2.8))
        if self.sure % 2:
            gonder(event="level", status="listening", level=round(min(1, rms / 5000), 3))
        self.tampon.append(pcm)
        if rms >= self.esik:
            self.konusma += 1
            self.sessiz = 0
        else:
            self.sessiz += 1
        if self.konusma < 3:
            if self.sessiz >= 3:
                self.konusma = 0
            while len(self.tampon) > 8:
                self.tampon.popleft()
        if self.konusma >= 3 and (self.sessiz >= 15 or self.sure >= 3000):
            veri = b"".join(self.tampon)
            self.tampon.clear()
            gonder(event="thinking", status="thinking")
            return veri
        if self.sure >= 3000 or (self.konusma < 3 and self.sure >= 125):
            from .izler import kaydet
            kaydet("", None, [], dict(status="unsure", reason="wake_timeout", wake_detected=self.bekle),
                   self.sure * .04, phase="conversation", pcm=self.wake_pcm + b"".join(self.tampon))
            self.sifirla()
            gonder(event="idle", status="idle", reason="timeout")


def oku(sock):
    son = time.monotonic() + 5
    buf = bytearray()
    while len(buf) < BOY:
        kalan = son - time.monotonic()
        if kalan <= 0:
            raise TimeoutError
        sock.settimeout(kalan)
        parca = sock.recv(BOY - len(buf))
        if not parca:
            raise EOFError
        buf.extend(parca)
    return bytes(buf)


class Ses:
    def __init__(self, algila, yaz):
        self.algila, self.yaz = algila, yaz
        self.kilit = threading.Lock()

    @classmethod
    def yukle(cls, yol, dil="tr"):
        from .uyandir import Modeller

        return cls(
            Modeller(Path(__file__).resolve().parents[1] / "modeller/ses").akis, (FasterWhisper(yol, dil) if yol.is_dir() else Whisper(yol, dil))
        )

    def baslat(self, hat, req):
        dikte = req.pop("dictate", False)
        bekle = req.pop("wake", True)  # False: tıklanan mikrofon, uyanış kelimesi beklemez
        if req != ISTEK or type(dikte) is not bool or type(bekle) is not bool or any(type(req[k]) is not int for k in ("v", "rate", "channels")):
            return hat.gonder({"status": "rejected", "error": "invalid_audio"})
        if not self.kilit.acquire(False):
            return hat.gonder({"status": "rejected", "error": "audio_busy"})
        try:
            self.akis(hat, False if dikte else bekle, dikte)
        except (EOFError, OSError):
            pass
        finally:
            self.kilit.release()

    def akis(self, hat, bekle=True, dikte=False):
        sock = hat.request
        sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        oturum = hat.server.oturum

        def gonder(**olay):
            hat.gonder(dict(olay, dry_run=True))

        pending = deque(maxlen=2)

        def queue_audio(fragment):
            if len(pending) == pending.maxlen:
                from .izler import kaydet
                kaydet("", None, [], dict(status="unsure", reason="audit_queue_full"), 0, phase="gap")
            pending.append(fragment)

        d = Dinle(self.algila, bekle, queue_audio if not dikte and os.environ.get("LAYA_WAKE_AUDIT", "1") == "1" else None)
        audit = None
        busy_audit = UyanisGunlugu()
        audio = None
        started = None

        def planla(ask):
            from .izler import baglam
            with baglam(audio, started, goose_available=hat.server.goose):
                return oturum.istemci_plani(ask)

        def log_empty(text, reason):
            from .izler import kaydet
            kaydet(text, None, [], dict(status="error" if reason == "asr_error" else "unsure", reason=reason),
                   time.monotonic() - started, phase="conversation", pcm=audio)
        gonder(event="ready", status="idle", v=1, frame_bytes=BOY)
        islem = None
        say = 0
        # Yavaş ASR ve Laya sırasında akışı tüket. İstemci kapanırsa sonraki
        # aşamaya geçme. Yarım komutu yeni bağlantıya taşıma.
        ara = None
        son_ara = 0
        # Tek çıkarım işçisi: birikmiş ara istek kuyruğu oluşturma.
        # Ara metin yalnız yönlendirir; yalnız nihai metin plan üretir.
        with ThreadPoolExecutor(max_workers=1) as havuz:
            while True:
                pcm = oku(sock)
                say += 1
                if say % 25 == 0:
                    gonder(event="ack", frames=say)
                if not dikte and islem is not None and os.environ.get("LAYA_WAKE_AUDIT", "1") == "1":
                    import math
                    samples = memoryview(pcm).cast("h")
                    fragment = busy_audit.al(pcm, math.sqrt(sum(v*v for v in samples) / len(samples)))
                    if fragment:
                        queue_audio(fragment)
                if audit is not None and audit.done():
                    audit.result()
                    audit = None
                if islem is None:
                    veri = d.al(pcm, gonder)
                    if not d.dinliyor or veri:
                        if ara is not None:
                            ara.cancel()
                            ara = None
                    elif ara is not None and ara.done():
                        try:
                            parca = ara.result()
                            if parca and len(parca) <= 4000 and parca.isprintable():
                                from .goose_loop import route
                                secim = None if dikte else route({"text": parca, "source": "heard"}, details=True, partial=True)
                                gonder(event="partial", status="listening", text=parca, routing=secim)
                        except (OSError, RuntimeError, subprocess.SubprocessError, ValueError):
                            pass
                        ara = None
                    if (not veri and d.dinliyor and d.konusma >= 3 and ara is None
                            and d.sessiz < 3 and len(d.tampon) >= 40 and d.sure - son_ara >= 40):
                        son_ara = d.sure
                        ara = havuz.submit(self.yaz, b"".join(d.tampon))
                    if not d.dinliyor and not veri and pending and audit is None:
                        audit = havuz.submit(uyanis_incele, self.yaz, pending.popleft())
                    if veri:
                        audio, started = (d.wake_pcm + veri)[-16000 * 2 * 120:], time.monotonic()
                        islem = havuz.submit(self.yaz, veri)
                        del veri
                        asr = True
                    continue
                if not islem.done():
                    continue
                try:
                    sonuc = islem.result()
                except (OSError, RuntimeError, subprocess.SubprocessError, ValueError):
                    if audio is not None:
                        log_empty("", "asr_error")
                    gonder(event="idle", status="idle", reason="error")
                else:
                    if asr:
                        if not sonuc or len(sonuc) > 4000 or not sonuc.isprintable():
                            log_empty(sonuc, "empty")
                            gonder(event="idle", status="idle", reason="empty")
                        elif dikte:
                            from .izler import kaydet
                            kaydet(sonuc, None, [], dict(status="done", dictation=True, executed=False),
                                   time.monotonic() - started, phase="conversation", pcm=audio)
                            gonder(event="dictation", text=sonuc)
                        elif re.fullmatch(r"dur[.!?,…]*", sonuc, re.IGNORECASE):
                            from .izler import kaydet
                            kaydet(sonuc, "T0", [], dict(status="cancelled"), time.monotonic() - started,
                                   phase="conversation", pcm=audio)
                            gonder(event="idle", status="idle", reason="cancelled")
                        else:
                            from .goose_loop import route
                            secim = route({"text": sonuc, "source": "heard"}, details=True)
                            gonder(event="text", status="thinking", text=sonuc, routing=secim)
                            ask = {"op": "ask", "source": "heard", "text": sonuc}
                            islem = havuz.submit(planla, ask)
                            asr = False
                            continue
                    else:
                        if hat.server.goose:
                            from .goose_loop import route
                            # Binary PCM keeps flowing. Home opens a separate authenticated
                            # ask only if the local user enabled both execution and Goose.
                            if route(ask, sonuc) != "laya":
                                sonuc["agent_route"] = True
                        from .goose_loop import route
                        gonder(event="decision", card=sonuc, routing=route(ask, sonuc, details=True))
                islem = None
                audio = None
                busy_audit.clear()
                d.sifirla()
                son_ara = 0
