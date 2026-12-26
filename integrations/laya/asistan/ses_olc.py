"""Tekrarlanabilir sentetik KWS ölçümü. PCM yalnız RAM'dedir."""

import json
import time
from pathlib import Path

import numpy as np

from .ses_egit import sentez
from .uyandir import Modeller


def cerceve(x):
    y = (np.clip(x, -0.999, 0.999) * 32767).astype("<i2").tobytes()
    for i in range(0, len(y), 1280):
        yield y[i : i + 1280].ljust(1280, b"\0")


def olc():
    modeller = Modeller(Path("modeller/ses"))
    rng = np.random.default_rng(815)
    sonuc = {}
    for ad, dil, metin in [
        ("Jarvis US", "en-us", "Jarvis"),
        ("Jarvis GB", "en-gb", "Jarvis"),
        ("Jarvis TR", "tr", "Jarvis"),
        ("Carvis TR", "tr", "Carvis"),
        ("Hey Jarvis US", "en-us", "Hey Jarvis"),
    ]:
        satirlar = []
        for ek in ("+m2", "+m4", "+f2", "+f4"):
            for hiz, perde in [(125, 38), (161, 55), (196, 68)]:
                y = sentez(dil + ek, metin, hiz, perde)
                for snr in (None, 15, 5):
                    x = np.r_[np.zeros(8000), y, np.zeros(12800)]
                    if snr:
                        x += rng.normal(0, y.std() * 10 ** (-snr / 20), len(x))
                    r = modeller.akis()
                    s = e = ilk = None
                    for i, p in enumerate(cerceve(x), 1):
                        if r(p) and not ilk:
                            ilk = i * 40 - 500
                        if r.hazir and not s:
                            s = i * 40 - 500
                        if r.ek and not e:
                            e = i * 40 - 500
                    satirlar.append([ek, hiz, perde, snr, s, e, ilk])
        sonuc[ad] = satirlar
        print(ad, [sum(a[i] is not None for a in satirlar) for i in (4, 5, 6)], flush=True)
    Path("olcum3/pozitif.json").write_text(json.dumps(sonuc, indent=1))
    soz = [
        "Günün haberleriyle karşınızdayız, piyasalarda son durum.",
        "Yarın akşam şehir merkezinde yağmur bekleniyor.",
        "Servis araçları birazdan hareket edecek. Bizi izlemeye devam edin.",
        "Bilgisayarı kapat, tarayıcıyı aç ve saati göster.",
        "Just in time for the evening news, stay with us.",
        "The service is free and the train is on the other side.",
        "Charles lives in a village near the river.",
        "Now let's check the weather for the weekend.",
    ]
    tv = [
        sentez(("tr" if i < 4 else "en-us") + ek, t, 155, 50)
        for ek in ("+f2", "+m4")
        for i, t in enumerate(soz)
    ]
    negatif = {}
    for ad, sure in [
        ("service", 180),
        ("Jar", 180),
        ("Garvis", 180),
        ("servis", 180),
        ("TV", 1200),
        ("gürültü", 480),
        ("sessizlik", 1200),
    ]:
        n = s = e = alarm = cpu = tekrar = 0
        r = modeller.akis()
        while n < sure * 25:
            if ad == "sessizlik":
                x = np.zeros(16000 * 4)
            elif ad == "gürültü":
                x = rng.normal(0, rng.uniform(0.001, 0.05), 16000 * 4)
            elif ad == "TV":
                x = rng.choice(len(tv), 2, replace=False)
                a, b = tv[x[0]], tv[x[1]]
                x = a + 0.35 * np.resize(b, len(a)) + rng.normal(0, 0.004, len(a))
            else:
                dil = "tr" if ad == "servis" else "en-us"
                if ad == "Garvis" and tekrar % 2:
                    dil = "tr"
                y = sentez(
                    dil + rng.choice(["+m2", "+m4", "+f2", "+f4"]),
                    ad,
                    rng.integers(118, 210),
                    rng.integers(30, 75),
                )
                x = np.r_[y, np.zeros(11000)]
                x += rng.normal(0, rng.uniform(0.0001, 0.015), len(x))
            tekrar += 1
            for p in cerceve(x):
                t = time.process_time()
                if r(p):
                    alarm += 1
                    s += int(r.hazir)
                    e += int(r.ek)
                    r = modeller.akis()
                cpu += time.process_time() - t
                n += 1
                if n == sure * 25:
                    break
        negatif[ad] = {
            "sn": sure,
            "alarm": alarm,
            "sherpa": s,
            "ek": e,
            "cpu": cpu,
            "segment": tekrar,
        }
        print(ad, negatif[ad], flush=True)
        Path("olcum3/negatif.json").write_text(json.dumps(negatif, indent=2, ensure_ascii=False))


if __name__ == "__main__":
    olc()
