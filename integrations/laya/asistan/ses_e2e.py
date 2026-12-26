"""Loopback, gerçek modeller ve Home istemcisi. Yalnız sentetik girdi."""

import json
import os
import queue
import secrets
import sys
import tempfile
import threading
import time
from contextlib import contextmanager
from pathlib import Path

import numpy as np

from .model import Laya
from .oturum import Oturum
from .ses import Ses
from .ses_egit import sentez
from .ses_olc import cerceve
from .tcp import TcpSunucu

sys.path.insert(0, os.getenv("PANEL_LIB", "/tmp/cx-panel2/image/mkosi.extra/usr/lib/corridor"))
from home_assistant import Endpoint
from home_voice import Stream


def piper():
    import onnxruntime as ort
    from piper_tts import PiperConfig, PiperVoice

    yol = Path(os.environ["PIPER_TR"])
    ayar = ort.SessionOptions()
    ayar.intra_op_num_threads = 2
    ayar.inter_op_num_threads = 1
    ort.set_seed(13)
    v = PiperVoice(
        config=PiperConfig.from_dict(json.loads(Path(str(yol) + ".json").read_text())),
        session=ort.InferenceSession(str(yol), ayar, providers=["CPUExecutionProvider"]),
    )
    return v


def dogal():
    """Eğitim dışındaki ikinci sentezleyici, tek Türkçe ses."""
    from piper_tts.config import SynthesisConfig

    from .uyandir import Modeller

    modeller = Modeller(Path("modeller/ses"))
    v = piper()
    satirlar = []
    for t in ["Jarvis", "Carvis", "Garvis", "servis", "Jar"]:
        for hiz in (0.8, 1.0, 1.2):
            for son in (".", "!", "?"):
                cfg = SynthesisConfig(length_scale=hiz)
                x = np.concatenate([a.audio_float_array for a in v.synthesize(t + son, cfg)])
                y = np.interp(np.arange(0, len(x), 22050 / 16000), np.arange(len(x)), x)
                r = modeller.akis()
                ses = np.r_[np.zeros(8000), y, np.zeros(16000)]
                ms = next((i * 40 - 500 for i, c in enumerate(cerceve(ses), 1) if r(c)), None)
                satirlar.append([t, hiz, son, ms, len(ses) / 16000])
    Path("olcum3/piper.json").write_text(json.dumps(satirlar, indent=1))


def komutlar():
    v = piper()
    for t in ("Terminali aç.", "Bilgisayarı kapat.", "Saat kaç?", "Firefox aç.", "Dur!"):
        x = np.concatenate([a.audio_float_array for a in v.synthesize(t)])
        yield t, np.interp(np.arange(0, len(x), 22050 / 16000), np.arange(len(x)), x)
    yield "Open the terminal", sentez("en-us", "Open the terminal", 152, 52)


def dene(ep, t, y):
    olaylar = queue.Queue()
    x = sentez("tr+m4", "Jarvis", 161, 55)
    pcm = np.r_[np.zeros(8000), x, np.zeros(6000), y, np.zeros(16 * 16000)]
    bas = None

    @contextmanager
    def kaynak():
        nonlocal bas
        veri = iter(cerceve(pcm))
        bas = son = time.monotonic()

        def oku():
            nonlocal son
            a = next(veri, None)
            if a is None:
                raise EOFError
            son += 0.04
            time.sleep(max(0, son - time.monotonic()))
            return a

        yield oku, lambda: None

    def bildir(d):
        olaylar.put((time.monotonic(), d))

    akis = Stream(ep, bildir, kaynak)
    akis.start()
    sonuc = {"komut": t}
    try:
        while True:
            an, d = olaylar.get(timeout=20)
            e = d["event"]
            if e in ("level", "connected"):
                continue
            sonuc[e] = round((an - bas - 0.5) * 1000)
            if e == "text":
                sonuc["duyulan"] = d["text"]
            if e == "decision":
                kart = d["card"]
                sonuc.update(durum=kart["status"], arac=kart["tool"])
                break
            if e in ("retry", "disabled", "idle"):
                sonuc["neden"] = d.get("reason")
                break
    finally:
        akis.stop()
    sonuc["pcm_bayt"] = akis.frames * 1280
    sonuc["sure_ms"] = round((an - bas) * 1000)
    return sonuc


def main():
    veriler = list(komutlar())
    model = Laya(isci=8, kapasite=0)
    model.isit()
    ses = Ses.yukle(Path.home() / "models/whisper/ggml-small.bin")
    with tempfile.TemporaryDirectory() as d:
        path = Path(d) / "token"
        path.touch(mode=0o600)
        path.write_text(secrets.token_hex(32))
        with TcpSunucu(("127.0.0.1", 0), Oturum(model), path.read_bytes(), 8192, ses) as srv:
            threading.Thread(target=srv.serve_forever, daemon=True).start()
            try:
                ep = Endpoint(*srv.server_address, path)
                sonuclar = []
                for t, y in veriler:
                    r = dene(ep, t, y)
                    print(r, flush=True)
                    sonuclar.append(r)
                    Path("olcum3/e2e.json").write_text(
                        json.dumps(sonuclar, indent=2, ensure_ascii=False)
                    )
                    time.sleep(0.25)
            finally:
                srv.shutdown()


if __name__ == "__main__":
    dogal() if "--piper" in sys.argv else main()
