"""Aynı dev komutlarını aynı Laya örneğinde, sonuç önbelleği kapalı ölç."""
import argparse
import json
import os
import random

from .deney import OUT, saat
from .model import Laya, ortam
from .olc_model import oku
from .profil import olcu


def main():
    ortam("asistan.isci_olc")
    parser = argparse.ArgumentParser()
    parser.add_argument("--isciler", type=int, nargs="+", default=[8, 10, 12, 14, 16])
    ns = parser.parse_args()
    import torch

    aday = [r["komut"] for r in oku("dev") if r["stil"] == "argo"]
    komutlar = random.Random(42).sample(aday, 20)
    model = Laya(isci=ns.isciler[0], kapasite=0)
    sureler = {n: [] for n in ns.isciler}
    tahmin = {}
    # İkinci yarıda sıra ters çevrilir. Her ayarda önce havuzu ısıt.
    for i, sira in enumerate((ns.isciler, ns.isciler[::-1])):
        for n in sira:
            torch.set_num_threads(n)
            model.isit()
            for s in komutlar[i*10:(i+1)*10]:
                t = saat()
                y = model(s)
                sureler[n].append(saat()-t)
                if tahmin.setdefault(s, y["tool"]) != y["tool"]:
                    raise ValueError("İş parçacığı ayarı araç seçimini değiştirdi.")
            print(n, olcu(sureler[n]), flush=True)
    rapor = dict(cpu=sorted(os.sched_getaffinity(0)), torch=torch.__version__,
                 sure_ms=sureler, ozet={n: olcu(v) for n, v in sureler.items()})
    (OUT / "laya-isci.json").write_text(json.dumps(rapor, indent=2)+"\n")


if __name__ == "__main__":
    main()
