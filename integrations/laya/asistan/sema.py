"""Katalogdaki eylemlerin kabul ettiği alanlar ve yetki sınırları."""

import re

from .model import ARAC

ALAN = {t: () for t in ARAC}
for names, keys in [
    ("dosya_bul", "ad"),
    ("dosya_icerik_ara pano_yaz bildirim_gonder", "metin"),
    (
        "dosya_oku dosya_ac dosya_sil klasor_olustur dosya_boyut arsiv_olustur arsiv_ac",
        "yol",
    ),
    ("dosya_tasi dosya_ad_degistir dosya_kopyala", "yol hedef"),
    ("zamanlayici_kur", "dakika"),
    ("hatirlatici_kur", "saat metin"),
    ("uygulama_ac surec_kapat pencere_odakla pencere_kapat", "uygulama"),
    ("paket_ara", "paket"),
    ("calisma_alani_gec", "alan"),
    ("kapi_baslat kapi_durdur kapi_yeniden_baslat kapi_gec kapi_durum", "kapi"),
    ("wifi_baglan", "ssid"),
    ("ping_test", "hedef"),
    ("servis_durum servis_yeniden_baslat gunluk_oku", "servis"),
    ("parlaklik_ayarla ses_seviyesi_ayarla", "yuzde"),
    ("ses_kapat_ac", "sessiz"),
    ("web_ara", "sorgu"),
    ("site_ac", "adres"),
    ("cok_adimli", "adimlar"),
]:
    for t in names.split():
        assert t in ARAC
        ALAN[t] = tuple(keys.split())

# Home-only variants. These don't change the model's training vocabulary.
HOME = {"ses_durum": "donanim", "ses_degistir": "donanim",
        "pencere_degistir": "pencere", "calisma_alani_degistir": "pencere"}
HOME_ALAN = {t: ("yon",) if t != "ses_durum" else () for t in HOME}

ONAY = {
    "dosya_sil",
    "dosya_tasi",
    "dosya_ad_degistir",
    "geri_al",
    "surec_kapat",
    "pencere_kapat",
    "kapi_durdur",
    "kapi_yeniden_baslat",
    "mining_baslat",
    "mining_durdur",
    "wifi_baglan",
    "servis_yeniden_baslat",
    "uyku_modu",
    "bilgisayar_yeniden_baslat",
    "bilgisayar_kapat",
    "web_ara",
    "site_ac",
    "hiz_testi",
    "cok_adimli",
}
# Gerçek modda tüm yazma ve ağ işlemlerinde ayrıca kullanıcı kararı gerekir.
YAZMA = ONAY | (set(HOME) - {"ses_durum"}) | {
    "dosya_ac",
    "dosya_kopyala",
    "klasor_olustur",
    "arsiv_olustur",
    "arsiv_ac",
    "zamanlayici_kur",
    "hatirlatici_kur",
    "uygulama_ac",
    "pencere_odakla",
    "pencere_tam_ekran",
    "calisma_alani_gec",
    "ekran_goruntusu",
    "kapi_baslat",
    "kapi_gec",
    "ping_test",
    "parlaklik_ayarla",
    "ses_seviyesi_ayarla",
    "ses_kapat_ac",
    "pano_yaz",
    "bildirim_gonder",
    "ekran_kilitle",
}
APPS = {
    "firefox",
    "chromium",
    "blender",
    "freecad",
    "cura",
    "gimp",
    "inkscape",
    "krita",
    "alacritty",
    "thunderbird",
    "prusaslicer",
    "kicad",
    "code",
    "gedit",
    "nautilus",
    "libreoffice",
    "brave",
    "terminal",
    "calculator",
    "kate",
    "obsidian",
    "konsole",
}
HOST = r"(?:[a-zA-Z0-9][a-zA-Z0-9-]{0,62}\.)*[a-zA-Z0-9][a-zA-Z0-9-]{0,62}"
DOSYA = r"(?<![\w/.-])(?:[\w-]+/)*[\w-]+(?:\.[\w-]+)+\b"


def norm(s):
    return s.translate(str.maketrans("çğıöşüÇĞİÖŞÜ", "cgiosucgiosu")).lower()


def gecerli(t, a):
    if t == "pencere_tam_ekran" and set(a) == {"etkin"}:
        return type(a["etkin"]) is bool
    alan = ALAN.get(t, HOME_ALAN.get(t))
    if alan is None or t == "cok_adimli" or set(a) != set(alan):
        return False
    for k, v in a.items():
        if k in ("dakika", "alan", "yuzde"):
            if (
                type(v) != int
                or not {"dakika": 1, "alan": 1, "yuzde": 0}[k]
                <= v
                <= {"dakika": 1440, "alan": 10, "yuzde": 100}[k]
            ):
                return False
            continue
        if k == "sessiz":
            if type(v) != bool:
                return False
            continue
        if (
            not isinstance(v, str)
            or not v.strip()
            or len(v) > 240
            or not v.isprintable()
        ):
            return False
        if k in ("yol", "hedef", "ad") and (
            v.startswith(("/", "-", "~"))
            or any(p.startswith(".") or not p for p in v.split("/"))
        ):
            return False
        if k == "yon" and v not in (("azalt", "artir") if t == "ses_degistir" else ("ileri", "geri")):
            return False
        if k == "kapi" and v not in ("windows", "zorin"):
            return False
        if k == "uygulama" and v not in APPS:
            return False
        if k == "saat" and not re.fullmatch(r"(?:[01]\d|2[0-3]):[0-5]\d", v):
            return False
        if k in ("paket", "servis") and not re.fullmatch(
            r"[A-Za-z0-9][A-Za-z0-9_.@+-]{0,79}", v
        ):
            return False
        if k == "adres" and (
            not re.fullmatch(r"(?:https?://)?" + HOST + r"(?:/[\w./%-]*)?", v)
            or "." not in v
        ):
            return False
        if t == "ping_test" and not re.fullmatch(HOST, v):
            return False
    return True


def cikar(t, s, tur):
    if not ALAN[t]:
        return {}
    n = norm(s)
    alinti = re.findall('"([^"]+)"', s)
    yollar = alinti or re.findall(DOSYA, s)
    if tur >= 3 and "yol" in ALAN[t]:
        if len(yollar) > (2 if "hedef" in ALAN[t] else 1):
            return {}
        if t == "dosya_sil" and re.search(r"\b(?:tum|butun|hepsi|hepsini)\b", n):
            return {}
    sayi = re.findall(r"(?<![\w.-])\d+\b", n)
    a = {}
    for k in ALAN[t]:
        v = None
        if k == "kapi":
            kapilar = re.findall(r"\b(?:windows|zorin)\b", n)
            if len(kapilar) == 1:
                v = kapilar[0]
        if k == "uygulama":
            apps = [w for w in re.findall(r"\b\w+\b", n) if w in APPS]
            if len(apps) == 1:
                v = apps[0]
        if k in ("metin", "ssid", "sorgu") and len(alinti) == 1:
            v = alinti[0]
        if k in ("yol", "ad") and yollar:
            v = yollar[0]
        if k == "hedef" and len(yollar) == 2:
            v = yollar[1]
        if k in ("alan", "dakika", "yuzde") and len(sayi) == 1:
            v = int(sayi[0])
        if k == "saat":
            m = re.search(r"\b\d\d?:\d\d\b", n)
            if m:
                v = m[0].zfill(5)
        if k == "sessiz":
            if re.search(r"\b(unmute|ac\w*|geri|cikar)\b", n):
                v = False
            elif re.search(r"\b(mute|kapat\w*|kes|sessize)\b", n):
                v = True
        if k == "adres" and yollar:
            v = yollar[0]
        if v is not None:
            a[k] = v
    return hedef_ayikla(t, s, a, tur) if tur >= 1 else a


def hedef_ayikla(t, s, a, tur):
    n = norm(s)
    alinti = re.findall('"([^"]+)"', s)
    if tur >= 3:
        from .kural import duzgun

        n = duzgun(n)

    def bul(*patterns):
        for pat in patterns:
            m = re.search(pat, n)
            if m:
                return s[m.start(1) : m.end(1)]

    if t in ("servis_durum", "servis_yeniden_baslat", "gunluk_oku", "paket_ara"):
        w = r"([a-z0-9][a-z0-9.@_+-]*)"
        v = bul(
            r"\b(?:systemctl (?:restart|status)|journalctl -u|(?:apt|package) search|restart service|paket ara|paketlerde|repoda|paket yoneticisinde) "
            + w,
            r"\b"
            + w
            + r"\s+(?:servis|service|hizmet|log|gunluk|son log|paket|depoda|depolar|icin sistem)",
            r"\b([\w@.-]+)\.service\b",
        )
        if v:
            a[ALAN[t][0]] = v.removesuffix(".service")
    if t == "ping_test":
        v = bul(
            r"\b(" + HOST + r"(?:\.[a-z0-9-]+)+)\b",
            r"\b(?:ping test|ping|pingle) (" + HOST + r")",
            r"\b("
            + HOST
            + r") (?:adresine|pingle|ping|erisilebilir|yanit|icin baglanti|makinesine|reachable|bi pingle)",
        )
        if v:
            a["hedef"] = v
    if t in ("dosya_tasi", "dosya_kopyala", "dosya_ad_degistir") and "hedef" not in a:
        v = bul(
            r"([\w/-]+)(?:'[ae]y?[ae]?)? (?:dizin|klasor|icin[e]|altin)",
            r"\b(?:to|tasi|kopyala|tasinsin|backup al) ([\w/-]+)",
            r"([\w/-]+)'(?:y?[ae]) (?:tasi|kopyala)",
        )
        if v:
            a["hedef"] = v
    if t == "klasor_olustur" and not alinti:
        v = bul(
            r"\b([\w-]+) (?:adli |isminde |adinda )?(?:klasor|dizin)", r"mkdir ([\w-]+)"
        )
        if v and norm(v) not in ("bir", "yeni", "bos"):
            a["yol"] = v
    if t == "site_ac":
        v = bul(r'\b((?:https?://)?[a-z0-9.-]+\.[a-z]{2,}(?:/[^\s"]*)?)')
        if v:
            a["adres"] = v
    if t == "zamanlayici_kur" and "dakika" in a and re.search(r"\bsaat", n):
        a["dakika"] *= 60
    if (
        t
        in (
            "web_ara",
            "pano_yaz",
            "bildirim_gonder",
            "dosya_icerik_ara",
            "hatirlatici_kur",
            "wifi_baglan",
        )
        and not alinti
    ):
        v = bul(
            *{
                "web_ara": [
                    r"^(?:internette|webde|google) (.+?) (?:ara|arastir)$",
                    r"^(.+?) (?:internette|webde) ara$",
                ],
                "pano_yaz": [
                    r"^(.+?) (?:metnini )?panoya (?:yaz|kopyala)$",
                    r"^panoya yaz (.+)$",
                ],
                "bildirim_gonder": [r"^bildirim (?:gonder )?(.+)$"],
                "dosya_icerik_ara": [r"^dosyalarda (.+?) (?:ara|bul)$"],
                "hatirlatici_kur": [r"\d\d?:\d\d(?:.d[ae])? (.+?) hatirlat$"],
                "wifi_baglan": [
                    r"^([\w-]+) (?:wifi )?agina baglan$",
                    r"^wifi baglan ([\w-]+)$",
                ],
            }[t]
        )
        if v:
            a[ALAN[t][-1]] = v.strip()
    if tur >= 2:
        if t == "ping_test":
            v = bul(
                r"\b("
                + HOST
                + r") (?:adresine|pingle|erisilebilir|yanit|icin|makinesine|reachable|bi pingle|ping at)"
            )
            if v:
                a["hedef"] = v
        if t == "paket_ara":
            v = bul(r"\b(?:depoda|repoda|paketlerde|package search|apt search) " + w)
            if v:
                a["paket"] = v
        if t in ("dosya_tasi", "dosya_kopyala") and "hedef" not in a:
            v = bul(r"\b([\w/-]+) (?:icinde|olarak degistir)")
            if v:
                a["hedef"] = v
    if tur >= 3 and t == "ping_test":
        v = bul(
            r"\b(" + HOST + r"(?:\.[a-z0-9-]+)+)\b",
            r"\b("
            + HOST
            + r") (?:adresine|pingle|erisilebilir|yanit|icin .{1,15} ping|makinesine|reachable|bi pingle|ping at)",
        )
        if v:
            a["hedef"] = v
    return a
