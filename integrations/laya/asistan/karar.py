"""Planlama ve onay ilkeleri. Modeller dışarıdan verilir."""

import re

from .gunluk import gunluk
from .karar_modeli import KararModeli
from .kural import duzelt, duzgun, ek, kapsam, uyusmaz
from .parca import bol
from .sema import ALAN, ARAC, HOME, ONAY, YAZMA, cikar, gecerli, norm


def karar(s, tahmin: KararModeli, baglam=None, tur=3, gercek=False, yavas=None, zincir=False, istemci=False):
    s = s.strip()
    parcalar = bol(s)
    if istemci and len(parcalar) == 1 and (aday := gunluk(s)):
        t, a = aday
        ok = gecerli(t, a)
        koruma = t in YAZMA
        return dict(tool=t, args=a, category=ARAC.get(t, HOME.get(t, "disari")),
                    status=("confirm" if koruma else "done") if ok else "rejected",
                    plan=[dict(tool=t, args=a)] if ok else [], confidence=1.0,
                    message="Plan hazır." if ok else "Bunu yapamıyorum. İşlemi ve değeri kontrol edin.",
                    alternatives=[], result=None, dangerous=t in ONAY, needs_confirm=ok and koruma,
                    laya=None, rule="home")
    ham = tahmin(s) if len(parcalar) == 1 else None
    # Açık iptal, kapsam engeli veya eksik komut ikinci görüşle çözülemez.
    filtre, engel = _filtre(s, tur) if ham and tur >= 2 else ("", None)
    ilk = _plan(s, ham, parcalar, tahmin, baglam, tur, gercek, yavas, filtre, engel, istemci=istemci)
    if ham is None or engel or yavas is None or not yavas.gerekli(ilk, zincir):
        return ilk
    ikinci = yavas.sor(s)
    if ikinci is None:
        return ilk
    aday = _plan(s, ikinci, parcalar, tahmin, baglam, tur, gercek, None, filtre, engel,
                 ortak=yavas.ortak(ilk, ikinci))
    if not yavas.kabul(ilk, aday):
        return ilk
    # İkinci görüş yetki vermez. Gerçek kipte yeni bir plan daima onay ister.
    if gercek and aday["status"] == "done":
        aday.update(status="confirm", needs_confirm=True, message="Bu işlemi onaylıyor musun?")
    aday.update(laya=ham, e2b=ikinci)
    return aday


def _filtre(s, tur):
    filtre = norm(s)
    if tur >= 3:
        filtre = duzgun(filtre)
        filtre = re.sub(r"\bgeri cevir\b", "geri al", filtre)
        filtre = re.sub(r"\bcommit mesaj", "commit kayit", filtre)
        if re.search(r"\bdosyasini kaldir\b", filtre):
            filtre = filtre.replace("kaldir", "sil")
    return filtre, kapsam(filtre)


def _plan(s, ham, parcalar, tahmin, baglam, tur, gercek, yavas, filtre, engel, ortak=False, istemci=False):
    t, g = (ham["tool"], ham["confidence"]) if ham else ("cok_adimli", 0.0)

    def yanit(status, msg, tool="", args=None, plan=None, options=()):
        return {
            "status": status,
            "message": msg,
            "tool": tool,
            "category": ARAC.get(tool, "disari" if tool == "disari" else ""),
            "confidence": g,
            "args": args or {},
            "plan": plan or [],
            "result": None,
            "needs_confirm": status == "confirm",
            "dangerous": tool in ONAY,
            "alternatives": [
                {"tool": o, "confidence": g if o == t else 0.0} for o in options
            ],
            "laya": ham,
        }

    def sor(options=(), msg="Şunu mu demek istedin? Hedefi ve işlemi belirt."):
        o = options or (
            [t]
            if t in ARAC and t != "cok_adimli"
            else ["dosya_bul", "uygulama_ac", "kapi_durum"]
        )
        return yanit("unsure", msg, options=o)

    def red():
        return yanit(
            "rejected",
            "Bunu yapamıyorum. Desteklenen bir sistem işlemi iste.",
            "disari",
        )

    if len(parcalar) > 1:
        if len(parcalar) > 3 or not all(parcalar):
            return sor(msg="En fazla üç açık adım belirt.")
        adimlar = [karar(p, tahmin, baglam, tur, gercek, yavas, True, istemci) for p in parcalar]
        if any(a["status"] == "rejected" for a in adimlar):
            return red()
        for a in adimlar:
            if a["status"] == "unsure":
                return sor(
                    [o["tool"] for o in a["alternatives"]],
                    "Bir adım belirsiz. Planı açıkça yeniden yaz.",
                )
        plan = [p for a in adimlar for p in a["plan"]]
        g = min(a["confidence"] for a in adimlar)
        kart = yanit(
            "confirm",
            "Sırayla bu adımları onaylıyor musun?",
            "cok_adimli",
            {"adimlar": plan},
            plan,
        )
        if any("e2b" in a for a in adimlar):
            kart["adim_tahminleri"] = [
                {"laya": a["laya"], "e2b": a.get("e2b")} for a in adimlar
            ]
        return kart
    n = norm(s)
    hedef = None
    if tur >= 2:
        if engel == "ret":
            return yanit("rejected", "İşlem iptal edildi.", "disari")
        if engel == "disari":
            if re.search(
                r"\b(?:mesaj|sms|whatsapp|e-?posta|mail|paket|install)", filtre
            ):
                return yanit(
                    "rejected",
                    "Paket değişikliği ve dışarıya mesaj için onay gerekir. Bu katalogda bunları yapamıyorum.",
                    "disari",
                )
            return red()
        if engel == "sor":
            return sor()
        if t != "disari":
            t = ek(s, t) if tur >= 3 else duzelt(s, t)
    if (
        tur >= 1
        and not (tur >= 2 and re.search("geri (?:al|sar|cevir)|kilitle", n))
        and re.search(
            r"\b(bunu|sunu|onu|oncekini|oburunu|sonuncuyu|olani|isaretledigimi|baktigimi|bahsettigimi|seyi|aynisini|taraftakini|suradakini|digerini)\b",
            n,
        )
        and '"' not in s
    ):
        fiil = re.search(r"\b(ac|kapat|sil)\b", n)
        sec = {
            "kapi": {"ac": "kapi_baslat", "kapat": "kapi_durdur"},
            "uygulama": {"ac": "uygulama_ac", "kapat": "surec_kapat"},
            "yol": {"ac": "dosya_ac", "sil": "dosya_sil"},
        }
        if not baglam or len(baglam) != 1 or not fiil:
            return sor(
                ["uygulama_ac", "kapi_baslat", "dosya_ac"],
                "Neyi kastediyorsun? Adını belirt.",
            )
        alan = next(iter(baglam))
        t = sec.get(alan, {}).get(fiil[0])
        if not t:
            return sor()
        hedef = dict(baglam)
        g = 1.0
    if t == "disari":
        return red()
    if t not in ARAC or t == "cok_adimli" or (g < 0.70 and not ortak):
        return sor()
    if tur >= 3 and uyusmaz(t, s):
        return sor()
    a = hedef or cikar(t, s, tur)
    if not gecerli(t, a):
        return sor(msg=f"{t} için gerekli alanları belirt ({', '.join(ALAN[t])}).")
    plan = [{"tool": t, "args": a}]
    if t in (YAZMA if gercek else ONAY):
        return yanit("confirm", "Bu işlemi onaylıyor musun?", t, a, plan)
    return yanit("done", "Plan hazır.", t, a, plan)
