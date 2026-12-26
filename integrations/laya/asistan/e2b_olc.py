"""E2B CPU hızı ve gerçek yönlendirme için tekil metin kayıtları."""
import argparse
import json
import os
import random

from .deney import OUT, kaydet, saat
from .e2b import E2B
from .olc_model import oku
from .parca import bol


def kos(ad, metinler, isci, uzun=False):
    with (OUT / (ad+".log")).open("w") as log, (OUT / (ad+".jsonl")).open("w") as f:
        m = E2B(isci, log, uzun, kisa=ad.startswith("kisa"))
        try:
            t = saat()
            m.baslat()
            print(ad, "başlangıç", saat()-t, flush=True)
            m("Merhaba")
            for s in metinler:
                t = saat()
                y = m(s)
                kaydet(f, metin=s, ms=saat()-t, **y, iz=m.iz)
        finally:
            m.kapat()


def main():
    os.environ["CUDA_VISIBLE_DEVICES"] = ""
    p = argparse.ArgumentParser()
    p.add_argument("--tara", type=int, help="Tüm tekil metinler, iş parçacığı sayısı")
    args = p.parse_args()
    if args.tara:
        ss = list(dict.fromkeys(s for r in oku("held-out") for s in bol(r["komut"])))
        random.Random(42).shuffle(ss)
        kos("e2b", ss, args.tara)
    else:
        dev = [r["komut"] for r in oku("dev") if r["stil"] == "argo"]
        ornek = random.Random(42).sample(dev, 20)
        for n in (8, 12, 16):
            kos("kv-"+str(n), ornek, n)
        kos("uzun-12", ornek, 12, True)
        kos("kisa-12", ornek, 12)


if __name__ == "__main__":
    main()
