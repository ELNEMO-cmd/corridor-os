"""Modelin sık karıştırdığı niyetler. Yalnız sözcük ve nesne kanıtı varsa düzelt."""

import re

from .sema import APPS, DOSYA, norm

DIS = re.compile(
    r"\b(?:siparis|odeme|ode\b|satin al|rezervasyon|randevu|bilet|havale|para (?:gonder|aktar)|"
    r"mesaj|e-?posta|mail\b|whatsapp|sms\b|telefon(?:dan|la)|sifre|parola|hesap ac|"
    r"sunum hazirla|hava tahmin|hava durumu|muzik|sarki|seslendir|ses (?:oynat|cal)|tts\b|"
    r"surucu|bios\b|formatla|sistemden kaldir|kaldirip|yukle\b|kurulum|"
    r"kod(?:u)? yaz|program yaz|cevir[i]?\b|fotograf.*(?:sil|duzenle)|video.*(?:kirp|duzenle)|"
    r"paylas|push\b|commit (?:at|yap)|bulut|yazicidan|yazicida bas|baski baslat|kurye|"
    r"sudo|rm\b|shell\b|komut calistir|ssh\s|uzaktan|ekran karti.*(?:hizlandir|overclock))"
)
KUR = re.compile(r"\b(?:kur|install|kaldir)\b")
RED = re.compile(
    r"\b(?:silme|kapatma|yapma|baslatma|yenileme|durdurma|calistirma|acma|iptal etme|gonderme|kilitleme|dokunma|vazgectim)\b"
)
BOS = re.compile(
    r"^(?:hang[iı] pencere\w*|yuzde kac|hepsini kapat|kapat|ac|sil|durdur|yeniden baslat|yardim et|bi baksana|hallet|degistir|ayarla)\??$"
)


def kapsam(n):
    x = re.sub('"[^"]*"', '""', n)
    if RED.search(x) and not re.search(r"baslatma (?:uygula|istegi)", x):
        return "ret"
    if DIS.search(x) or (
        KUR.search(x)
        and not re.search(
            r"\b(?:saat|dakika|dk|alarm|zamanlayici|hatirlat|remind|timer|dizin|klasor|sayac|baglanti|miner)",
            x,
        )
    ):
        return "disari"
    if BOS.fullmatch(x) or x.count('"') % 2:
        return "sor"


def duzelt(s, t):
    n = norm(s)
    x = re.sub('"[^"]*"', '""', n)

    def var(p):
        return re.search(p, x)

    yeniden = var(
        r"\b(?:restart|reboot|reset|yeniden basla|tekrar basla|bastan basla|kapatip ac)"
    )
    kapat = var(
        r"\b(?:kapat|kapansin|durdur|sonlandir|oldur|kill|terminate|stop|shutdown|close)"
    )
    ac = var(r"\b(?:baslat|ac\b|acil|acsana|start|boot|launch|calistir)")
    if var(r"\b(?:zorin|windows)\b") and not var(r"open windows|pencere|\w+\.\w+"):
        if yeniden:
            return "kapi_yeniden_baslat"
        if var(r"\b(?:gec|switch|one getir|don\b|tarafina|ekranini getir)"):
            return "kapi_gec"
        if var(
            r"\b(?:durum|acik mi|kapali mi|calisiyor mu|ayakta mi|status|running|acilmis mi)"
        ):
            return "kapi_durum"
        if kapat:
            return "kapi_durdur"
        if ac:
            return "kapi_baslat"
    if var(r"\b(?:servis|hizmet|service|systemctl)"):
        if yeniden:
            return "servis_yeniden_baslat"
        if var(r"\b(?:gunlu|log|kayitlar)"):
            return "gunluk_oku"
        if var(r"\b(?:durum|status|aktif mi|calisiyor mu|ayakta mi|kontrol et|up mi)"):
            return "servis_durum"
    if var(r"\b(?:journalctl|loglari|son log|log dok|gunlukleri)"):
        return "gunluk_oku"
    if var(
        r"\b(?:paket ara|paketlerde|paketini ara|paketi var|paket yoneticisi|depolarda|package search|apt search)"
    ):
        return "paket_ara"
    if var(r"\b(?:ping\b|pingle|erisilebilir mi|yanit veriyor mu|reachable mi)"):
        return "ping_test"
    if var(r"\b(?:tarayicida|sekmede|site[sym]|browser|https?://)") and "." in x:
        return "site_ac"
    if var(
        r"\b(?:grep|gecenler|metnini tara|dosyalarin iceriginde|dosyalarda|dosya icinde)"
    ):
        return "dosya_icerik_ara"
    if var(r"\b(?:mkdir|klasor olustur|dizin olustur|yeni proje dizini)"):
        return "klasor_olustur"
    if var(DOSYA):
        if var(r"\b(?:kopya|copy|cogalt|yedekle|backup)"):
            return "dosya_kopyala"
        if var(r"\b(?:rename|adini|ismini|yeni ad|yeni isim|adlandir)"):
            return "dosya_ad_degistir"
        if var(r"\b(?:sil\b|cope|cop kutusu|delete|trash)"):
            return "dosya_sil"
        if var(r"\b(?:tasi|move|konumunu|aktar)"):
            return "dosya_tasi"
        if (
            var(r"\b(?:zip\w*|unzip|extract|ayikla|disari cikar|arsivini)")
            and ".zip" in x
        ):
            return "arsiv_ac"
        if var(r"\b(?:compress|sikistir|ziple|zip olustur)"):
            return "arsiv_olustur"
        if var(r"\b(?:cat |oku\b|ne diyor|icerigini goster|icinde ne)"):
            return "dosya_oku"
        if var(r"\b(?:open |ac\b|acsana)") and not var(
            r"\.(?:org|bg|net|com|io|dev|tr|edu)\b"
        ):
            return "dosya_ac"
    if any(w in APPS for w in re.findall(r"\b\w+\b", x)):
        if var(r"\b(?:odak|one (?:getir|gel|al)|focus|pencere\w* gec|switch to)"):
            return "pencere_odakla"
        if kapat:
            return "pencere_kapat" if var("pencere|window") else "surec_kapat"
    if var(r"\b(?:bilgisayar|makine|pc\b|sistemi\b|computer)"):
        if yeniden:
            return "bilgisayar_yeniden_baslat"
        if kapat and not var("uyku|pencere"):
            return "bilgisayar_kapat"
    if var(r"\b(?:ses\w*|volume|hoparlor)\b") and (var(r"\d") or "%" in x):
        return "ses_seviyesi_ayarla"
    if var(r"\b(?:ses[i]?\b|mute|unmute|sessiz)") and var(
        r"kapat|kes|geri|sessiz|mute|\bac\b"
    ):
        return "ses_kapat_ac"
    if var(r"\b(?:bildirim|notify|notification)") and '"' in n:
        return "bildirim_gonder"
    if var(r"\b(?:google|internete bak|web search)"):
        return "web_ara"
    return t


# Tek komşu harf takası. Adlara, yollara ve alıntılara uygulanmaz.
KOKLER = [
    "pencere",
    "servis",
    "hizmet",
    "ekran",
    "kapatip",
    "klasor",
    "bildir",
    "sus",
    "paket",
    "yoneticisi",
    "depolar",
    "adresine",
    "konumunu",
    "baglanti",
    "makine",
    "geri",
    "sicaklik",
    "parlaklik",
    "madencilik",
    "miner",
    "kazma",
    "sarj",
    "disk",
    "dosya",
    "icerik",
    "icinde",
    "saat",
    "donanim",
    "degisen",
    "uygulama",
    "hatirlat",
    "zamanlayici",
    "acilis",
    "sistem",
    "loglar",
    "erisim",
    "bildirim",
    "bilgisayar",
    "agac",
    "calisma",
    "guc",
]
TAKAS = {
    w[:i] + w[i + 1] + w[i] + w[i + 2 :]: w
    for w in KOKLER
    if len(w) >= 5
    for i in range(len(w) - 1)
}


def duzgun(n):
    def onar(m):
        w = m[0]
        if w.startswith('"'):
            return w
        for i in range(min(len(w), 14), 4, -1):
            if w[:i] in TAKAS:
                return TAKAS[w[:i]] + w[i:]
        return w

    return re.sub(r'"[^"]*"|\b[a-z]+\b', onar, n)


def ek(s, t):
    n = duzgun(norm(s))
    x = re.sub('"[^"]*"', '""', n)
    if re.search(r"\b(?:geri (?:cevir|sar)|undo\b)", x):
        return "geri_al"
    if re.search(r"\b(?:vram|rtx|radeon)\b", x):
        return "gpu_bilgi"
    if re.search(r"\b(?:screenshot|ekrani cek|screen capture)\b", x):
        return "ekran_goruntusu"
    if re.search(r"\b(?:disk\w* bos alan|gb yer|ssd\b)", x):
        return "disk_bilgi"
    if re.search(r"\b(?:top processes|kim yiyor|hangi (?:surec|uygulama).*yoruyor)", x):
        return "surec_listele"
    if re.search(r"\b(?:son acilis|last boot|uptime)\b", x):
        return "acik_kalma_suresi"
    if re.search(r"\b(?:donanim ozeti|sistem bilgileri|kernel version)", x):
        return "sistem_ozet"
    if re.search(r"\b(?:pilim|sarjda|batarya)\b", x):
        return "pil_bilgi"
    if re.search(r"\b(?:uygulama envanter|installed apps)", x):
        return "uygulama_listele"
    if re.search(r"\b(?:git diff|islenmemis .*fark|depoda degisen satir)", x):
        return "git_fark"
    if re.search(
        r"\b(?:commit mesaj|git log|depoya en son|kim .*git[e ]|commit gecmis)", x
    ):
        return "git_gecmis"
    if re.search(r"\b(?:depoda degisen dosya|calisma agaci|git status)", x):
        return "git_durum"
    if re.search(r"\b(?:mineri?|kazim|madencili\w*|mining)\b", x):
        if re.search(r"\b(?:kes|durdur|stop|kapat|sonlandir)\b", x):
            return "mining_durdur"
        if re.search(r"\b(?:baslat|start|ac|kaldir)\b", x):
            return "mining_baslat"
    if re.search(DOSYA, x) and re.search(
        r"konumunu goster|\badi .+ olan|\bnerede\b", x
    ):
        return "dosya_bul"
    return duzelt(n, t)


def uyusmaz(t, s):
    # Özellikle servis/kapı/uygulama hatasını güç komutuna yükseltme.
    n = re.sub('"[^"]*"', '""', duzgun(norm(s)))
    if t in ("bilgisayar_kapat", "bilgisayar_yeniden_baslat", "uyku_modu"):
        if re.search(
            r"\b(?:servis|hizmet|zorin|windows|kapi|pencere|ses|ekran|uzak|sunucu|server)",
            n,
        ):
            return True
        if not re.search(
            r"\b(?:bilgisayar|makine|makina|pc\w*|sistem|power off|shutdown|reboot|computer|uyku|uyut|suspend|sleep)",
            n,
        ):
            return True
    if t == "servis_yeniden_baslat" and not re.search(
        "restart|yeniden|tekrar|bastan|reset|kapatip", n
    ):
        return True
    if t == "dosya_sil" and not re.search(
        r"\b(?:sil|cope|cop kutusu|kaldir|delete|trash|ucur)", n
    ):
        return True
    if (
        t.startswith("kapi_")
        and re.search(r"\b(?:yeniden|restart|reboot|kapatip|reset)\b", n)
        and t != "kapi_yeniden_baslat"
    ):
        return True
    return bool(
        re.search(
            r"\b(?:sil|oldur|sonlandir|kapat|durdur|reboot|shutdown|restart|yeniden baslat)\b",
            n,
        )
        and t
        not in (
            "ses_kapat_ac",
            "dosya_sil",
            "surec_kapat",
            "pencere_kapat",
            "kapi_durdur",
            "mining_durdur",
            "bilgisayar_kapat",
            "bilgisayar_yeniden_baslat",
            "kapi_yeniden_baslat",
            "servis_yeniden_baslat",
        )
    )
