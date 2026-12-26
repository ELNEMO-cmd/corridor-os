"""İsteğe bağlı ek Jarvis sınıflandırıcısını yalnız sentetik örneklerle üretir."""

import io
import os
import subprocess
import wave

import numpy as np


def sentez(dil, metin, hiz, perde):
    # eSpeak yalnız boruya WAV yazar. Ses cihazı açılmaz.
    veri = subprocess.check_output(
        [
            os.getenv("ESPEAK", "espeak-ng"),
            "--stdout",
            "-v",
            dil,
            "-s",
            str(hiz),
            "-p",
            str(perde),
            metin,
        ]
    )
    with wave.open(io.BytesIO(veri)) as w:
        x = np.frombuffer(w.readframes(w.getnframes()), "<i2")
        y = np.interp(np.arange(0, len(x), w.getframerate() / 16000), np.arange(len(x)), x)
    return (y / 32768).astype("float32")


def egit():
    import torch
    from torch import nn

    from .uyandir import LogMel

    torch.set_num_threads(4)
    torch.manual_seed(197)
    rng = np.random.default_rng(197)
    mel = LogMel()
    sesler = []
    for dil in ("tr", "en-us", "en-gb"):
        for ek in ("", "+m1", "+m3", "+f1", "+f3", "+m5"):
            for i in range(72):
                arti = i < 24
                if arti:
                    metin = rng.choice(["Jarvis", "Carvis"] if dil == "tr" else ["Jarvis"])
                elif i < 38:
                    metin = "Garvis"
                else:
                    metin = rng.choice(
                        (
                            "Garvis Garvis Garvis servis servis service Jar "
                            "Jale Ceviz harvis Davis servisler temiz car John "
                            "jazz justice office garbage Travis Marvin Java "
                            "servisimiz dört kısa aç saat kapat verir misin "
                            "yarın gelecek şimdi burada görebilirsiniz"
                        ).split()
                    )
                x = sentez(dil + ek, metin, rng.integers(115, 215), rng.integers(28, 73))
                x = x[: np.flatnonzero(abs(x) > 0.005)[-1] + 1]
                sesler.append((x, int(arti)))
    print("Kaynak", len(sesler), flush=True)
    net = nn.Sequential(
        nn.Conv2d(1, 12, 5, 2, 2),
        nn.BatchNorm2d(12),
        nn.ReLU(),
        nn.Conv2d(12, 24, 3, 2, 1),
        nn.BatchNorm2d(24),
        nn.ReLU(),
        nn.Conv2d(24, 32, 3, 2, 1),
        nn.BatchNorm2d(32),
        nn.ReLU(),
        nn.Conv2d(32, 32, 3, 1, 1),
        nn.BatchNorm2d(32),
        nn.ReLU(),
        nn.Flatten(),
        nn.Dropout(0.25),
        nn.Linear(32 * 8 * 4, 2),
    )
    opt = torch.optim.AdamW(net.parameters(), lr=0.002)
    for epoch in range(24):
        features, labels = [], []
        for j in rng.permutation(len(sesler)):
            x, y = sesler[j]
            x = np.interp(np.arange(0, len(x), rng.uniform(0.87, 1.14)), np.arange(len(x)), x)
            z = rng.normal(0, 10 ** rng.uniform(-5, -1.55), 15616)
            end = len(z) - rng.integers(-300, 3500)
            if not y:
                end -= rng.integers(-800, 4500)
            start = end - len(x)
            z[max(0, start) : end] += x[max(0, -start) : len(x) - max(0, end - len(z))]
            delay = rng.integers(180, 1600)
            z[delay:] += rng.uniform(0, 0.35) * z[:-delay]
            features.append(mel(z.astype("float32")))
            labels.append(y)
        X = torch.from_numpy(np.stack(features))[:, None]
        Y = torch.tensor(labels)
        for a, b in zip(X.split(48), Y.split(48)):
            opt.zero_grad()
            loss = nn.functional.cross_entropy(net(a), b)
            loss.backward()
            opt.step()
        print(epoch, round(loss.item(), 4), flush=True)
    net.eval()
    torch.onnx.export(
        net, X[:1], "modeller/ses/ek.onnx", dynamo=False, opset_version=17, input_names=["mel"]
    )


if __name__ == "__main__":
    import sys
    if "--user" in sys.argv:
        sys.argv.remove("--user")
        from .wakeadapt import main
        main()
    else:
        egit()
