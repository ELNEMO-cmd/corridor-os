"""Optional desktop scope; independent of legacy target-completion context."""
DESKTOPS = ("ultra", "windows", "zorin")
HOST_TOOLS = frozenset({"ses_durum", "ses_degistir", "ses_seviyesi_ayarla", "ses_kapat_ac",
    "parlaklik_ayarla", "kapi_baslat", "kapi_gec", "kapi_durum", "kapi_durdur",
    "kapi_yeniden_baslat", "calisma_alani_gec", "calisma_alani_degistir",
    "saat_tarih", "sistem_ozet", "cpu_ram_bilgi", "disk_bilgi", "acik_kalma_suresi",
    "pil_bilgi", "sicaklik_bilgi", "ag_durum", "ip_bilgi", "wifi_listele"})


def guest_screen(req, card=None):
    if req.get("desktop", "ultra") not in ("windows", "zorin"):
        return False
    card = card or {}
    plan = card.get("plan") or []
    if plan and all(p.get("tool") in HOST_TOOLS for p in plan):
        return False
    # Speculation has no card: recognize only exact host commands, never a
    # substring in a compound guest task such as 'sesi kıs sonra Chrome aç'.
    from .gunluk import gunluk
    candidate = gunluk(req.get("text", ""))
    return not (candidate and candidate[0] in HOST_TOOLS)
