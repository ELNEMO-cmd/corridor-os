"""Veri alanları ve süre ifadeleri bağlaç sayılmaz."""

import re

AYIR = re.compile(
    r"\s*(?:,?\s+\b(?:ve sonra|daha sonra|ardından|ardindan|then|(?<!dakika )(?<!saat )(?<!dk )sonra)\b\s+|;\s*)",
    re.IGNORECASE,
)
FIIL = re.compile(
    r"\b(?:aç|ac|kapat|al|sil|taşı|tasi|göster|goster|listele|bul|kopyala|oku|başlat|baslat|durdur|geç|gec|kilitle|kur|yap|bak|ölç|olc|oluştur|olustur)\s*$",
    re.IGNORECASE,
)


def bol(s):
    plan = [""]
    for i, p in enumerate(re.split(r'("[^"]*")', s)):
        if i % 2:
            plan[-1] += p
            continue
        p = re.sub(
            r"\s+ve\s+(?!sonra\b)",
            lambda m, p=p: "; " if FIIL.search(p[: m.start()]) else m[0],
            p,
            flags=re.IGNORECASE,
        )
        adim = AYIR.split(p)
        plan[-1] += adim[0]
        plan.extend(adim[1:])
    return [p.strip() for p in plan]
