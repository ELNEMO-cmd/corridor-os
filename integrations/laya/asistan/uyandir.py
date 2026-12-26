"""Tek akış için CPU anahtar kelime modelleri."""

from collections import deque

import numpy as np


class LogMel:
    def __init__(self):
        self.window = np.hanning(512).astype("float32")
        f = np.linspace(0, 8000, 257)
        hz = 700 * (np.geomspace(1 + 60 / 700, 1 + 7600 / 700, 34) - 1)
        self.bank = np.array(
            [
                np.maximum(0, np.minimum((f - a) / (b - a), (c - f) / (c - b)))
                for a, b, c in zip(hz, hz[1:], hz[2:])
            ],
            dtype="float32",
        ).T

    def __call__(self, x):
        frames = np.lib.stride_tricks.sliding_window_view(x, 512)[::256]
        spec = np.abs(np.fft.rfft(frames * self.window)) ** 2
        m = np.log(1e-8 + spec @ self.bank)
        return ((m - m.mean()) / (m.std() + 0.01)).astype("float32")


class Modeller:
    def __init__(self, dizin):
        import sys

        import onnxruntime as ort

        # Sunucuya özel, isteğe bağlı yerel Sherpa kurulumu.
        paket = str(dizin / "python")
        if paket not in sys.path:
            sys.path.append(paket)
        import sherpa_onnx

        ort.disable_telemetry_events()

        ad = "-epoch-12-avg-2-chunk-16-left-64.int8.onnx"
        self.kws = sherpa_onnx.KeywordSpotter(
            **{k: str(dizin / (k + ad)) for k in ("encoder", "decoder", "joiner")},
            tokens=str(dizin / "tokens.txt"),
            keywords_file=str(dizin / "jarvis.txt"),
            num_threads=1,
            provider="cpu",
            keywords_score=1,
            keywords_threshold=0.25,
        )
        ayar = ort.SessionOptions()
        ayar.inter_op_num_threads = ayar.intra_op_num_threads = 1
        self.ek = ort.InferenceSession(
            str(dizin / "ek.onnx"), ayar, providers=["CPUExecutionProvider"]
        )
        self.mel = LogMel()

    def akis(self):
        return Jarvis(self)


class Jarvis:
    def __init__(self, modeller):
        self.m = modeller
        self.s = modeller.kws.create_stream()
        self.seviye = deque([0.0] * 30, maxlen=30)
        self.aday = deque(maxlen=5)
        self.x = np.zeros(15616, dtype="float32")
        self.n = 0
        self.onceki = self.puan = 0.0
        self.hazir = False

    def __call__(self, pcm):
        x = np.frombuffer(pcm, "<i2").astype("float32") / 32768
        self.x[: -len(x)] = self.x[len(x) :]
        self.x[-len(x) :] = x
        self.n += 1
        k = self.m.kws
        self.s.accept_waveform(16000, x)
        self.hazir = False
        while k.is_ready(self.s):
            k.decode_stream(self.s)
            if k.get_result(self.s):
                self.hazir = True
                k.reset_stream(self.s)
        if self.n % 2 == 0:
            mel = self.m.mel(self.x)
            a, b = self.m.ek.run(None, {"mel": mel[None, None]})[0][0]
            p = 1 / (1 + np.exp(np.clip(a - b, -60, 60)))
            self.puan = min(self.onceki, p)
            self.onceki = p
        # Ek sınıflandırıcı için iki komşu yüksek puan ve sözcüğün
        # iki yanında görece düşük enerji ara. Sürekli TV konuşmasını bastır.
        self.seviye.append(float(np.sqrt(x @ x / len(x))))
        self.aday.append(self.puan)
        enerji = list(self.seviye)
        tepe = max(enerji)
        self.ek = (
            max(self.aday) >= 0.9
            and tepe > 0.01
            and max(enerji[-2:]) < 0.24 * tepe
            and max(enerji[:4]) < 0.24 * tepe
        )
        return self.hazir or self.ek
