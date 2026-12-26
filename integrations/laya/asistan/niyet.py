"""Açık mail alanları ve bilinen siteler; içerik üretmez, işlem yapmaz."""
import re
from urllib.parse import quote_plus


def normalized(s):
    return s.translate(str.maketrans("çğıöşüÇĞİÖŞÜ", "cgiosucgiosu")).lower().replace("’", "'")


SITELER = {"youtube": "www.youtube.com", "you tube": "www.youtube.com",
           "gmail": "mail.google.com", "g mail": "mail.google.com",
           "github": "github.com", "git hub": "github.com", "google": "www.google.com",
           "wikipedia": "tr.wikipedia.org", "claude": "claude.ai"}
ARAMA = {"www.youtube.com": "https://www.youtube.com/results?search_query=",
         "github.com": "https://github.com/search?q=",
         "mail.google.com": "https://mail.google.com/mail/u/0/#search/",
         "www.google.com": "https://www.google.com/search?q=",
         "tr.wikipedia.org": "https://tr.wikipedia.org/w/index.php?search=",
         "claude.ai": "https://www.google.com/search?q=site%3Aclaude.ai+"}


def mail_istegi(s):
    n = re.sub(r'"[^"]*"', '""', normalized(s))
    return bool(re.search(r"\b(?:mail|e-?posta)(?:i|si|sini|yi)?\b|\btaslak\w*", n)
                and re.search(r"\b(?:yaz\w*|hazirla\w*|olustur\w*|taslak\w*)", n)
                and not re.search(r"\b(?:gonder\w*|yolla\w*)", n))


def mail_alanlari(s):
    # Only labelled, quoted fields and literal email addresses are explicit.
    a = {}
    for key, label in (("konu", "konu(?:su)?"), ("govde", "govde(?:si)?|icerik|metin"),
                       ("kime", "kime|alici")):
        m = re.search(r'\b(?:' + label + r')\s*:?\s*"([^"]+)"', normalized(s))
        if m:
            a[key] = s[m.start(1):m.end(1)]
    if "kime" not in a:
        m = re.search(r"\b[\w.+-]+@[\w.-]+\.[a-zA-Z]{2,}\b", s)
        if m:
            a["kime"] = m[0]
    return a


def site_adresi(s):
    ham = s.strip().rstrip(".!?…").strip()
    n = normalized(ham)
    names = "(?:" + "|".join(re.escape(k) for k in sorted(SITELER, key=len, reverse=True)) + ")"
    m = re.fullmatch(r"(?:lutfen )?(?:tarayicida )?(" + names + r")(?:'?(?:da|de|ta|te)) (.+?) (?:ara|ac)(?: lutfen)?", n)
    if m:
        query = ham[m.start(2):m.end(2)].strip('"')
        return ARAMA[SITELER[m[1]]] + quote_plus(query)
    m = re.fullmatch(r"(?:lutfen )?(?:tarayicida )?(" + names + r")(?:'?(?:yi|yu|ya|ye|i|u|a|e))?(?: sitesini| sayfasini)? (?:ac|acsana|git|gir)(?: lutfen)?", n)
    if m:
        return SITELER[m[1]]
    return None


def dosya_duzenleme(s):
    return bool(re.fullmatch(r"(?:bir )?metin dosyasi ac ve duzenle[.!?]?", normalized(s).strip()))
