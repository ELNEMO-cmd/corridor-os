"""Laya v3 üzerinde yalnız dev bölümünden CPU ince ayarı."""
import argparse
import fcntl
import hashlib
import json
import os
import random
import tempfile
import time
from pathlib import Path

from .model import ARAC, K, KAT, MODEL, ortam
from .olc_model import ROOT, oku
from .parca import bol


def ornekler(rows):
    argo = {r["komut"]: r["arac"] for r in rows if r["stil"] == "argo"}
    zincir, tek = {}, {}
    for r in rows:
        if r["arac"] != "cok_adimli":
            continue
        zincir[r["komut"]] = r["arac"]
        parts = bol(r["komut"])
        plan = r["argumanlar"]["adimlar"]
        if len(parts) == len(plan):
            for p, a in zip(parts, plan):
                if p not in argo:
                    tek[p] = a["tool"]
    rng = random.Random(42)
    # Tekil araç dağılımını koru, yinelenen zincir adımlarını bir kere al.
    for group, n in [(argo, len(argo)), (zincir, 100), (tek, 170)]:
        for s, t in rng.sample(list(group.items()), min(n, len(group))):
            k = ARAC[t]
            yield {
                "state": s,
                "questions": {
                    "kategori": dict(type="choice", instructions=K["kategori_soru"],
                                     criteria={i: v["aciklama"] for i, v in KAT.items()}),
                    "arac": dict(type="choice", instructions=K["arac_soru"],
                                 criteria=KAT[k]["araclar"]),
                },
                "expected": {"kategori": k, "arac": t},
            }


def main():
    ortam("asistan.egit", 14)
    parser = argparse.ArgumentParser()
    parser.add_argument("--cikti", type=Path, default=ROOT / "modeller/laya-dev")
    yol = parser.parse_args().cikti.resolve()
    yol.parent.mkdir(exist_ok=True, parents=True)
    with (yol.parent / ("." + yol.name + ".lock")).open("a") as kilit:
        fcntl.flock(kilit, fcntl.LOCK_EX | fcntl.LOCK_NB)
        if yol.exists():
            parser.error("Çıktı zaten var. --cikti ile yeni bir dizin belirtin.")
        with tempfile.TemporaryDirectory(dir=yol.parent) as tmp:
            hedef = Path(tmp) / "model"
            egit(hedef)
            hedef.rename(yol)


def egit(hedef):
    import torch
    from laya.train import TrainConfig, finetune

    torch.set_num_threads(14)
    torch.set_default_device("cpu")
    assert os.environ["CUDA_VISIBLE_DEVICES"] == "" and torch.version.cuda is None
    t = time.monotonic()
    print(torch.__version__, torch.get_num_threads(), time.ctime(), flush=True)
    with tempfile.TemporaryDirectory() as tmp:
        f = Path(tmp) / "dev-egitim.jsonl"
        rows = list(ornekler(oku("dev")))
        f.write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows))
        print(len(rows), "dev örneği", hashlib.sha256(f.read_bytes()).hexdigest(), flush=True)
        config = TrainConfig(epochs=1, micro_batch=8, grad_accum=2, seed=42,
                             encoder_lr=8e-6, head_lr=3e-5, label_smoothing=0.1,
                             shuffle_options=("choice",), log_every=5, calib_max=64)
        finetune(str(f), str(MODEL), str(hedef), config, device="cpu")
    print("Süre (sn)", time.monotonic() - t)


if __name__ == "__main__":
    main()
