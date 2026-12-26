"""Laya, karar katmanı ve özel geçici AF_UNIX soketi üzerinde kuru ölçüm."""
import argparse
import json
import random
import resource
import socket
import statistics
import tempfile
import threading
from pathlib import Path

from .daemon import Sunucu, kodla
from .deney import OUT, saat
from .karar import karar
from .model import K, KAT, MODEL, Laya, ortam, sorular
from .olc_model import oku
from .oturum import Oturum
from .parca import bol
from .sema import cikar


def olcu(d):
    return dict(n=len(d), ort=statistics.mean(d), p50=statistics.median(d),
                p95=sorted(d)[int(len(d)*.95)])


def rss():
    return int(Path("/proc/self/status").read_text().split("VmRSS:")[1].split()[0])/1024


class Once:
    """RAPOR.md'nin predict çağrıları. Zincir üst tahmini soket ölçümünde eklenir."""
    def __init__(self):
        import laya
        import torch
        torch.set_num_threads(10)
        self.m = laya.load(str(MODEL), device="cpu")

    def __call__(self, s):
        def sor(key, options):
            q = dict(type="choice", instructions=K[key+"_soru"], criteria=options)
            a = self.m.predict(s, {key: q})["answers"][key]
            return a["choice"], float(a["answer_confidence"])

        k, g = sor("kategori", {i: v["aciklama"] for i, v in KAT.items()})
        a, h = ("disari", 1.) if k == "disari" else sor("arac", KAT[k]["araclar"])
        return dict(category=k, tool=a, confidence=g*h, category_confidence=g,
                    tool_confidence=h)


def soket(m, rows):
    class Deneme(Oturum):
        def iste(self, req):
            if isinstance(m, Once) and len(bol(req["text"])) > 1:
                m(req["text"])
            return super().iste(req)

    with tempfile.TemporaryDirectory() as d, Sunucu(Path(d)/"olc.sock", Deneme(m)) as srv:
        th = threading.Thread(target=srv.serve_forever, daemon=True)
        th.start()
        try:
            with socket.socket(socket.AF_UNIX) as s:
                s.connect(srv.server_address)
                with s.makefile("rb") as f:
                    for r in rows:
                        t = saat()
                        s.sendall(kodla({"text": r["komut"], "context": r["baglam"]}))
                        assert json.loads(f.readline())["status"] == "thinking"
                        a = json.loads(f.readline())
                        assert a["status"] != "offline"
                        yield saat()-t
        finally:
            srv.shutdown()
            th.join()


def profil(ad, isci):
    eski = ad == "once"
    rows = oku("dev")
    rng = random.Random(42)
    sec = rng.sample([r for r in rows if r["stil"] == "argo"], 32)
    zincir = rng.sample([r for r in rows if r["stil"].startswith("zincir")], 8)
    ss = [r["komut"] for r in sec]
    t = saat()
    m = Once() if eski else Laya(MODEL if ad != "dev" else OUT.parent/"modeller/laya-dev",
                                 isci, ad == "int8")
    sonuc = {"yuk_ms": saat()-t, "isci": 10 if eski else isci}
    t = saat()
    m("Saat kaç?")
    sonuc.update(ilk_ms=saat()-t, rss_mib=rss(), tepe_mib=resource.getrusage(0).ru_maxrss/1024)
    import torch

    def olc(k, fn, xs):
        v = []
        for x in xs:
            t = saat()
            fn(x)
            v.append(saat()-t)
        sonuc[k] = olcu(v)

    qs = sorular()
    def eski_sor(s, k):
        return m.m.predict(s, qs[k])

    if eski:
        q = {"kategori": m.m._to_internal(qs[None]["kategori"])}
        olc("token", lambda s: m.m._encode_state(s, ["kategori"], q), ss)
    else:
        olc("token", m.token, ss)
    with torch.inference_mode():
        tt = ss if eski else [m.token(s) for s in ss]
        for kat in (None, "sistem"):
            olc(kat or "kategori", lambda x: eski_sor(x, kat) if eski else
                list(m.sor([x], kat)), tt[:12])
    # Her tekrarda gerçek hesap. Ölçümler arasında sonuç önbelleği sıfırlanır.
    def temizle():
        if not eski:
            m._tek.cache_clear()

    temizle()
    raw = {}
    olc("tek", lambda s: raw.update({s: m(s)}), ss)
    olc("karar", lambda s: karar(s, raw.__getitem__), ss*5)
    olc("arguman", lambda r: cikar(r["arac"], r["komut"], 3), sec*5)
    def grup(xs):
        if not eski:
            return m.toplu(xs)
        cats = [a["answers"]["kategori"]["choice"]
                for a in m.m.predict_batch(xs, qs[None])]
        for k in set(cats)-{"disari"}:
            m.m.predict_batch([s for s, c in zip(xs, cats) if c == k], qs[k])

    olc("grup4", grup, [ss[i:i+4] for i in range(0, len(ss), 4)])
    temizle()
    v = list(soket(m, sec + zincir))
    sonuc["soket"] = olcu(v)
    sonuc["soket_tek"] = olcu(v[:len(sec)])
    sonuc["soket_zincir"] = olcu(v[len(sec):])
    sonuc["tekrar"] = olcu(list(soket(m, sec[:12]*2)))
    sonuc["rss_son"] = rss()
    if ad == "v3":
        # Aynı dev girdilerinde 77 araç ve disari tek soruda.
        opts = {k: v for kat in KAT.values() for k, v in kat["araclar"].items()}
        opts["disari"] = KAT["disari"]["aciklama"]
        q = {"arac": dict(type="choice", instructions=K["arac_soru"], criteria=opts)}
        flat = []
        def duz(s):
            flat.append(m.m.predict(s, q)["answers"]["arac"]["choice"])
        olc("duz", duz, ss)
        sonuc["duz_dogru"] = sum(a == r["arac"] for a, r in zip(flat, sec))
        sonuc["iki_dogru"] = sum(raw[r["komut"]]["tool"] == r["arac"] for r in sec)
    print(json.dumps(sonuc, indent=2), flush=True)
    etiket = ad if eski or isci == 12 else f"{ad}-{isci}"
    (OUT / ("profil-"+etiket+".json")).write_text(json.dumps(sonuc, indent=2)+"\n")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("ad", choices=("once", "v3", "dev", "int8"))
    parser.add_argument("--isci", type=int, default=16)
    ns = parser.parse_args()
    ortam("asistan.profil", 10 if ns.ad == "once" else ns.isci)
    profil(ns.ad, ns.isci)
