"""Metinden Laya tahmini üretir. Etiket ve bağlam modele verilmez."""

import json
import time
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

from .model import Laya, ortam
from .parca import bol

ROOT = Path(__file__).resolve().parents[1]


def oku(b):
    return [
        json.loads(l)
        for l in (ROOT / "senaryo" / f"{b}.jsonl").read_text().splitlines()
    ]


def hazirla():
    global model
    model = Laya()


def hesapla(s):
    t = time.perf_counter()
    d = model(s)
    return dict(metin=s, ms=(time.perf_counter() - t) * 1000, **d)


def tahminler(rows, resume=False, workers=3):
    f = ROOT / "olcum/laya.jsonl"
    cache = {}
    if resume and f.exists():
        cache = {r["metin"]: r for r in map(json.loads, f.read_text().splitlines())}
    todo = dict.fromkeys(
        s for x in rows for s in [x["komut"], *bol(x["komut"])] if s and s not in cache
    )
    print(f"{len(todo)} yeni metin, {len(cache)} kayıt", flush=True)
    if todo:
        with (
            ProcessPoolExecutor(max_workers=workers, initializer=hazirla) as pool,
            f.open("a" if resume else "w") as out,
        ):
            for i, r in enumerate(pool.map(hesapla, todo), 1):
                cache[r["metin"]] = r
                print(json.dumps(r, ensure_ascii=False), file=out, flush=True)
                if i % 100 == 0:
                    print(i, len(todo), flush=True)
    return cache


if __name__ == "__main__":
    ortam("asistan.olc_model")
    tahminler(oku("dev") + oku("held-out"), True)
