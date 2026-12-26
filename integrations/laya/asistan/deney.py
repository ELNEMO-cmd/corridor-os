"""CPU deneyleri. Komutlar yalnız karar katmanına girer."""
import argparse
import json
import resource
import time

from .model import Laya, MODEL, ortam, sorular
from .olc_model import ROOT, oku
from .parca import bol

OUT = ROOT / "olcum2"


def saat():
    return time.perf_counter()*1000


def kaydet(f, **d):
    print(json.dumps(d, ensure_ascii=False), file=f, flush=True)


def yukle(ad, isci):
    t = saat()
    m = Laya(MODEL if not ad.startswith("dev") else ROOT/"modeller/laya-dev",
             isci, ad.endswith("int8"))
    yuk = saat() - t
    m.isit()
    print("yükleme", yuk, "ısınma", saat()-t-yuk, "MiB",
          resource.getrusage(resource.RUSAGE_SELF).ru_maxrss/1024, flush=True)
    return m


def tara(ad, isci):
    m = yukle(ad, isci)
    ss = dict.fromkeys(p for r in oku("held-out") for p in bol(r["komut"]))
    etiket = ad if isci == 12 else f"{ad}-{isci}"
    with (OUT / (etiket+".jsonl")).open("w") as f:
        for i, s in enumerate(ss, 1):
            t = saat()
            a = m(s)
            kaydet(f, metin=s, ms=saat()-t, **a)
            if i % 100 == 0:
                print(i, flush=True)


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("ad", choices=("v3", "v3-int8", "dev"))
    p.add_argument("--isci", type=int, default=16)
    opts = p.parse_args()
    ortam("asistan.deney", opts.isci)
    tara(opts.ad, opts.isci)
