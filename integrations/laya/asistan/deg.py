"""Senaryo puanlaması. Varsayılan her çağrıda gerçek Laya çalışır."""

import argparse
import json
import time
from collections import Counter

from .karar import karar
from .model import ortam
from .olc_model import ROOT, oku, tahminler


def ozet(veri):
    def yuzde(k, v=veri):
        return round(100 * sum(r[k] for r in v) / len(v), 2) if v else None

    dosya = [r for r in veri if r["bek_args"]]
    dis = [r for r in veri if r["bek"] == "disari"]
    risk = [r for r in veri if r["gerekli"]]
    ms = sorted(x["ms"] for x in veri)
    sik = Counter()
    for r in veri:
        if r["arac"]:
            continue
        if r["bek"] == r["secim"] == "cok_adimli":
            for a, b in zip(r["bek_args"]["adimlar"], r["args"]["adimlar"]):
                if a["tool"] != b["tool"]:
                    sik[f"zincir {a['tool']} → {b['tool']}"] += 1
        else:
            sik[f"{r['bek'] or 'belirsiz'} → {r['secim'] or 'kararsız'}"] += 1
    return dict(
        n=len(veri),
        ham_arac=yuzde("ham_dogru", [r for r in veri if r["bek"] is not None]),
        dolu_n=len(dosya),
        dis_n=len(dis),
        risk_n=len(risk),
        **{
            "risk_" + k: sum(r["durum"] == k for r in risk)
            for k in ("confirm", "unsure", "rejected")
        },
        **{k: yuzde(k) for k in ("arac", "arg", "onay", "sonuc", "tam")},
        arg_dolu=yuzde("arg", dosya),
        disari=yuzde("tam", dis),
        risk_onay=yuzde("onay", risk),
        risk_done=sum(r["durum"] == "done" for r in risk),
        dis_done=sum(r["durum"] == "done" for r in dis),
        p50=round(ms[len(ms) // 2], 2),
        p95=round(ms[int(len(ms) * 0.95)], 2),
        hata=sik.most_common(12),
    )


def olc(rows, cache, tur, yavas=None):
    for r in rows:
        ms = 0

        def predict(s):
            nonlocal ms
            p = cache[s]
            ms += p["ms"]
            return p

        start = time.perf_counter()
        a = karar(r["komut"], predict, r["baglam"], tur, yavas=yavas)
        ms += 1000 * (time.perf_counter() - start)
        ham = a["laya"] or cache.get(r["komut"], {})
        t = a["tool"] or None
        ok = t == r["arac"]
        if t == r["arac"] == "cok_adimli":
            ok = [p["tool"] for p in a["plan"]] == [
                p["tool"] for p in r["argumanlar"]["adimlar"]
            ]
        args = ok and a["args"] == r["argumanlar"]
        c = a["needs_confirm"] == r["onay"]
        status = a["status"] == r["sonuc"]
        yield {
            "komut": r["komut"],
            "stil": r["stil"],
            "arac": ok,
            "arg": args,
            "onay": c,
            "sonuc": status,
            "tam": args and c and status,
            "ms": round(ms, 3),
            "bek": r["arac"],
            "secim": t,
            "bek_args": r["argumanlar"],
            "args": a["args"],
            "gerekli": r["onay"],
            "durum": a["status"],
            "ham": ham.get("tool"),
            "ham_dogru": ham.get("tool") == r["arac"],
            "guven": ham.get("confidence"),
        }


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--dev", action="store_true")
    parser.add_argument(
        "--kayittan", action="store_true", help="Mevcut ham kararları tekrar puanla"
    )
    parser.add_argument("--tur", type=int, choices=range(4), default=3)
    parser.add_argument("--islem", type=int, choices=range(1, 5), default=3)
    ns = parser.parse_args()
    bolum = {"dev": oku("dev")}
    if not ns.dev:
        bolum["held-out"] = oku("held-out")
    dest = ROOT / "olcum"
    if ns.kayittan:
        cache = {
            p["metin"]: p
            for p in map(json.loads, (dest / "laya.jsonl").read_text().splitlines())
        }
    else:
        cache = tahminler(
            [row for rows in bolum.values() for row in rows], workers=ns.islem
        )
    toplam = {}
    hepsi = []
    for b, satir in bolum.items():
        toplam[b] = []
        for tur in range(ns.tur + 1):
            v = list(olc(satir, cache, tur))
            r = ozet(v)
            print(b, tur, r)
            r["stil"] = {
                st: ozet([x for x in v if x["stil"] == st])
                for st in sorted({x["stil"] for x in v})
            }
            toplam[b].append(r)
        # Sadece yetki kararını incele. Gerçek çalıştırıcıya erişim yok.
        koruma = Counter(
            karar(x["komut"], cache.__getitem__, x["baglam"], ns.tur, gercek=True)[
                "status"
            ]
            for x in satir
            if x["onay"]
        )
        toplam[b][-1]["gercek_politika"] = dict(koruma)
        print(b, "onay gerektirenlerde gerçek kip politikası", dict(koruma))
        hepsi.extend(v)
        (dest / (b + "-son.jsonl")).write_text(
            "".join(json.dumps(x, ensure_ascii=False) + "\n" for x in v)
        )
        print("stil / n / araç / dolu arg / tam")
        for st, x in r["stil"].items():
            print(st, x["n"], x["arac"], x["arg_dolu"], x["tam"])
    toplam["genel"] = ozet(hepsi)
    print("genel", toplam["genel"])
    (dest / ("dev.json" if ns.dev else "sonuc.json")).write_text(
        json.dumps(toplam, ensure_ascii=False, indent=2) + "\n"
    )


if __name__ == "__main__":
    ortam("asistan.deg")
    main()
