"""Home için tam ifadeler. Yalnız tipli bir aday üretir, yetki vermez."""
import re

from .sema import APPS, norm

from .niyet import SITELER, site_adresi

UYGULAMA = {**{a: a for a in APPS}, "tarayici": "brave", "internet tarayicisi": "brave",
            "web tarayicisi": "brave", "browser": "brave", "brave browser": "brave",
            "brave-browser": "brave", "terminal": "alacritty", "ucbirim": "alacritty"}
BILGI = {
    "saat_tarih": r"(?:(?:su an |simdi )?saat kac|sat kac|saat|tarih|bugun (?:gunlerden ne|ayin kaci)|saat ve tarih|tarih ve saat)",
    "sistem_ozet": r"(?:sistem (?:ozeti|bilgisi|bilgileri|durumu)|sistemi kontrol et)",
    "cpu_ram_bilgi": r"(?:cpu|ram|bellek|islemci|cpu ve ram)(?: kullanimi| durumu| bilgisi)?",
    "disk_bilgi": r"(?:disk durumu|disk bilgisi|diski kontrol et|diskte ne kadar (?:bos )?yer (?:var|kaldi))",
    "pil_bilgi": r"(?:pil|sarj|batarya)(?: durumu| bilgisi| yuzde kac| kac| ne kadar| ne durumda)?",
    "ag_durum": r"(?:ag|internet|baglanti|wi-?fi)(?: durumu| bilgisi| var mi| bagli mi| nasil)",
    "ip_bilgi": r"ip(?: adresim| adresi)?(?: ne| nedir| kac)?",
    "pano_oku": r"(?:panoyu (?:oku|goster)|panoda ne var|pano)",
    "uygulama_listele": r"(?:uygulamalari listele|hangi uygulamalar var)",
    "pencere_listele": r"(?:acik )?pencereleri (?:listele|goster)",
    "geri_al": r"(?:son islemi )?geri al|undo",
    "ses_durum": r"ses(?: seviyesi| duzeyi)?(?: kac| yuzde kac| ne kadar| durumu| ne durumda)",
}
EK = r"(?:'?(?:yi|yu|ya|ye|i|u|a|e|ni|nu|na|ne))?"


def adlar(items):
    return "(" + "|".join(re.escape(v) for v in sorted(items, key=len, reverse=True)) + ")"


AC = r"(?:ac|acsana|acar misin|baslat|calistir)"
KAPAT = r"(?:kapat|kapatsana|kapatir misin|durdur|sonlandir)"


HITAP = re.compile(r"^(?:(?:alo|hey|hi|merhaba|tamam|peki),? )?(?:jarvis|carvis|jarvi|harry jarvis)[,.!? ]+", re.I)
# Duyma hataları: Whisper "Brave"i sık "breyvac/3G/rigi" diye duyuyor; yalnız komut kalıbında düzelt.
DUYMA = {"breyv": "brave", "breyvi": "brave", "breyvac": "brave", "brevi": "brave", "rigi": "brave",
         "3g": "brave", "bravi": "brave", "reyvi": "brave", "breyk": "brave"}


def duzelt(n):
    m = re.fullmatch(r"(.+?) (ac|acsana|kapat|kapatsana)", n)
    if not m:
        return n
    ad = m[1]
    if ad in UYGULAMA or any(ad.startswith(k) for k in UYGULAMA):
        return n
    if ad in DUYMA:
        return DUYMA[ad] + " " + m[2]
    import difflib
    yakin = difflib.get_close_matches(ad, ["brave", "alacritty", "terminal", "tarayici", "firefox"], n=1, cutoff=0.72)
    return (yakin[0] + " " + m[2]) if yakin else n


def gunluk(s):
    ham = s.strip().rstrip(".!?…").strip()
    while (k := HITAP.match(ham)):
        ham = ham[k.end():].strip()
    n = duzelt(norm(ham).replace("’", "'"))
    n = re.sub(r", (?=(?:ac|kapat|baslat|durdur|gec)$)", " ", n)
    n = re.sub(r"^(?:lutfen |jarvis,? )| lutfen$", "", n)
    if re.search(r"\b(?:oynat\w*|cal|calsin|caldir\w*|dinlet\w*|seslendir\w*|muzik|sarki|"
                 r"ssh|sudo|bootorder|efivars|formatla|parola\w*|sifre\w*|token\w*|anahtar dosyasi\w*)\b", n):
        return "disari", {}
    if re.search(r"\b[\w-]+\.(?:pdf|txt|docx?|png|jpe?g|toml|json|key|pem|csv|zip|mp[34]|desktop)\b", n):
        # A local filename must not become an outbound browser request.
        return None
    if adres := site_adresi(ham):
        return "site_ac", {"adres": adres}
    if re.fullmatch(r"(?:pencereyi )?tam ekran(?: yap|a gec|dan cik|i kapat|i ac)?", n):
        return "pencere_tam_ekran", ({} if n == "tam ekran" else {"etkin": not n.endswith(("cik", "kapat"))})
    for tool, pattern in BILGI.items():
        if re.fullmatch(pattern, n):
            return tool, {}
    if re.fullmatch(r"(?:sesi? )?(?:sessize al|sessiz yap|sessiz|mute|sustur)|sesi? (?:kapat|kes)", n):
        return "ses_kapat_ac", {"sessiz": True}
    if re.fullmatch(r"sesi? (?:geri )?ac|sessizden (?:cik|cikar)|unmute|sessiz modu kapat", n):
        return "ses_kapat_ac", {"sessiz": False}
    if re.fullmatch(r"sesi? biraz ac", n):
        return "ses_degistir", {"yon": "artir"}
    if m := re.fullmatch(r"sesi? (?:biraz )?(kis|azalt|dusur|yukselt|artir|arttir|ac biraz)", n):
        return "ses_degistir", {"yon": "azalt" if m[1] in ("kis", "azalt", "dusur") else "artir"}
    if m := re.fullmatch(r"(ses(?:i| seviyesini)?|parlakli[kgi]+) (?:%\s*|yuzde )?([0-9]{1,3})"
                         r"(?:'?[ae]|'?[ae]ya|'?y[ae])?(?: yap| ayarla| getir| cikar| indir)?", n):
        return ("ses_seviyesi_ayarla" if m[1].startswith("ses") else "parlaklik_ayarla"), {"yuzde": int(m[2])}
    if m := re.fullmatch(r"(?:calisma alani|masaustu) ([0-9]{1,2})" + EK + r"(?: gec)?|"
                         r"([0-9]{1,2})\.?(?:'?[iu]nci)? (?:calisma alanina|masaustune) gec", n):
        return "calisma_alani_gec", {"alan": int(m[1] or m[2])}
    if m := re.fullmatch(r"(?:(onceki|sonraki|diger) )?(pencere|masaustu|calisma alani)"
                         r"(?:yi|nu|ni|ne|ye|na)? (?:gec|degistir)", n):
        return ("pencere_degistir" if m[2] == "pencere" else "calisma_alani_degistir"), {
            "yon": "geri" if m[1] == "onceki" else "ileri"}
    if re.fullmatch(r"(?:windows|zorin) (?:kapi(?:si)? )?(?:durumu nedir|ne durumda)", n):
        return "kapi_durum", {"kapi": n.split()[0]}
    if m := re.fullmatch(r"(windows|zorin)" + EK + r"(?: kapisi(?:ni|na|nin)?)? (.+)", n):
        for tool, pat in (("baslat", AC), ("durdur", KAPAT), ("yeniden_baslat", "yeniden baslat|restart"),
                          ("gec", "gec|don|one getir"), ("durum", "durum[u]?|acik mi|calisiyor mu|hazir mi")):
            if re.fullmatch(pat, m[2]):
                return "kapi_" + tool, {"kapi": m[1]}
    if m := re.fullmatch(r"(?:tarayicida )?" + adlar(SITELER) + EK +
                         r"(?: sitesini| sayfasini)? (?:" + AC + r"|git|gir)", n):
        return "site_ac", {"adres": SITELER[m[1]]}
    if m := re.fullmatch(r"(?:lutfen )?(?:tarayicida )?((?:https://)?(?:[a-z0-9-]+\.)+[a-z]{2,24}"
                         r"(?:/[a-z0-9_~-]+)*/?)(?:'[ayie]+)?(?: sitesini)? (?:" + AC +
                         r"|git|gir)(?: lutfen)?", norm(ham).replace("’", "'")):
        return "site_ac", {"adres": ham[m.start(1):m.end(1)]}
    if m := re.fullmatch(r"(?:bir )?" + adlar(UYGULAMA) + EK + r"(?: uygulamasini| penceresini)? (" + AC + "|" +
                         KAPAT + r"|one getir|odakla|gec)", n):
        app = UYGULAMA.get(m[1])
        if app:
            tool = ("uygulama_ac" if re.fullmatch(AC, m[2]) else
                    "pencere_kapat" if re.fullmatch(KAPAT, m[2]) else "pencere_odakla")
            return tool, {"uygulama": app}
    for pattern in (r"panoya (.+?) (?:yaz|kopyala)", r"panoya (?:yaz|kopyala) (.+)",
                    r"(.+?) (?:metnini )?panoya (?:yaz|kopyala)", r'(["“].+["”]) kopyala'):
        if m := re.fullmatch(pattern, norm(ham)):
            text = ham[m.start(1):m.end(1)]
            if (text[0], text[-1]) in (('"', '"'), ('“', '”')):
                text = text[1:-1]
            return "pano_yaz", {"metin": text}
    if m := re.fullmatch(r"(?:internette|webde|google(?:'da|da)?) (.+) ara", norm(ham)):
        return "web_ara", {"sorgu": ham[m.start(1):m.end(1)].strip('"')}
    return None
