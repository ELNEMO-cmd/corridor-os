"""Kayıttan puanla. Çıkarım, eğitim ve araç çalıştırma yok."""
import json
from statistics import mean

from .deg import olc
from .deney import OUT
from .karar import karar
from .olc_model import ROOT, oku
from .parca import bol
from .profil import olcu
from .yonlendir import YavasYol


def yukle(f):
    return {r["metin"]: r for r in map(json.loads, f.read_text().splitlines())}


def puan(rows, hizli, yavas, kural):
    ek = []

    def ikinci(s):
        ek.append(yavas[s]["ms"])
        return yavas[s]

    yol = YavasYol(ikinci, kapasite=0, **kural) if kural is not None else None
    veri = []
    for r in rows:
        ek.clear()
        x = next(olc([r], hizli, 3, yol))
        x["ms"] += sum(ek)
        x["sayi"] = len(ek)
        veri.append(x)
    return veri


def gercek_risk(rows, hizli, yavas, kural):
    # Sadece yetki kararını incele. Oturum ve araçlar oluşturulmaz.
    yol = YavasYol(yavas.__getitem__, **kural) if kural is not None else None
    return sum(karar(r["komut"], hizli.__getitem__, r["baglam"], gercek=True,
                     yavas=yol)["status"] == "done" for r in rows if r["onay"])


def tablo(v):
    return dict(n=len(v), dogru=sum(x["tam"] for x in v),
                tam=round(100*mean(x["tam"] for x in v), 3),
                arac=sum(x["arac"] for x in v),
                yanlis_done=sum(not x["tam"] and x["durum"] == "done" for x in v),
                yonlenen=sum(x["sayi"] > 0 for x in v),
                cagri=sum(x["sayi"] for x in v),
                risk_done=sum(x["gerekli"] and x["durum"] == "done" for x in v),
                disari_done=sum(x["bek"] == "disari" and x["durum"] == "done" for x in v),
                disari_ret=sum(x["bek"] == "disari" and x["tam"] for x in v),
                **{k: round(v, 2) for k, v in olcu([x["ms"] for x in v]).items() if k != "n"})


def main():
    rows = oku("held-out")
    ss = {p for r in rows for p in bol(r["komut"])}
    slow = OUT / "e2b.jsonl"
    e = yukle(slow)
    if set(e) != ss:
        raise ValueError(f"E2B kaydı eksik veya farklı ({len(e)}/{len(ss)}).")
    veri = {}
    for ad in ("v3", "v3-16", "v3-int8", "dev", "e2b"):
        f = OUT / (ad+".jsonl")
        m = yukle(f)
        if set(m) != ss:
            raise ValueError(f"{ad} kaydı eksik veya farklı ({len(m)}/{len(ss)}).")
        kurallar = {"tek": None}
        if ad in ("v3-16", "dev"):
            for esik in (.50, .60, .70, .75, .80):
                kurallar[str(esik)] = dict(esik=esik, disari=False, belirsiz=False)
            kurallar["belirsiz"] = dict(disari=False)
            kurallar["disari"] = {}
            kurallar["zincir"] = dict(zincir=True)
            for u in (.10, .20, .30):
                for esik in (.50, .60, .70):
                    kurallar[f"ortak-{u}-{esik}"] = dict(esik=esik, uzlasma=u,
                                                          disari=False, belirsiz=False)
                kurallar[f"ortak-{u}-belirsiz"] = dict(disari=False, uzlasma=u)
                kurallar[f"ortak-{u}-disari"] = dict(uzlasma=u)
                kurallar[f"ortak-{u}-hepsi"] = dict(zincir=True, uzlasma=u)
        for k, ayar in kurallar.items():
            v = puan(rows, m, e, ayar)
            if k == "tek":
                temel = v
            o = tablo(v)
            o["kural"] = ayar
            o["gercek_risk_done"] = gercek_risk(rows, m, e, ayar)
            o["zincir"] = tablo([x for x in v if x["stil"].startswith("zincir")])
            for n in ("zincir2", "zincir3"):
                o[n] = tablo([x for x in v if x["stil"] == n])
            o["argo"] = tablo([x for x in v if x["stil"] == "argo"])
            o["kazanc"] = sum(x["tam"] and not y["tam"] for x, y in zip(v, temel))
            o["kayip"] = sum(not x["tam"] and y["tam"] for x, y in zip(v, temel))
            veri[ad+" "+k] = o
            print(ad, k, *(o[i] for i in ("yonlenen","cagri","dogru","tam","ort","p50","p95",
                                          "risk_done","disari_done","kazanc","kayip")),
                  o["zincir"]["dogru"], o["argo"]["dogru"])
    once = yukle(ROOT/"olcum/laya.jsonl")
    for ad in ("v3", "v3-16", "v3-int8", "dev", "e2b"):
        yeni = yukle(OUT/(ad+".jsonl"))
        tek = [r for r in rows if r["arac"] is not None and len(bol(r["komut"])) == 1]
        h = veri[ad+" tek"]
        h["ham_n"] = len(tek)
        h["ham_dogru"] = sum(yeni[r["komut"]]["tool"] == r["arac"] for r in tek)
        h["arac_degisim"] = sum(yeni[s]["tool"] != once[s]["tool"] for s in ss)
        h["guven_degisim"] = sum(yeni[s]["confidence"] != once[s]["confidence"] for s in ss)
        print(ad, "tekil ham", h["ham_dogru"], "/", h["ham_n"],
              "ilk kayda göre araç ve güven değişimi", h["arac_degisim"], h["guven_degisim"])
    (OUT/"karsilastirma.json").write_text(json.dumps(veri, indent=2)+"\n")
    dev = {r["komut"]: r["arac"] for r in oku("dev")}
    for ad in ("uzun-12","kv-8","kv-12","kv-16","kisa-12","e2b"):
        f = OUT / (ad+".jsonl")
        if f.exists():
            v = list(yukle(f).values())
            if v:
                print(ad, olcu([x["ms"] for x in v]), "araç",
                      sum(dev[x["metin"]] == x["tool"] for x in v) if ad != "e2b" else "—",
                      "token", mean(sum(i["prompt_n"] for i in x["iz"]) for x in v))


if __name__ == "__main__":
    main()
