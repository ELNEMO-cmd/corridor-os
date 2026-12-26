"""Yerel araçlar. Bu modül yalnızca açıkça etkinleştirilmiş bir oturumda çağrılır."""

import datetime
import json
import os
import re
import shutil
import socket
import subprocess
import time
import uuid
import zipfile
from pathlib import Path

from .sema import gecerli

SABIT = {
    "disk_bilgi": ["df", "-h", "-x", "tmpfs", "-x", "devtmpfs"],
    "sicaklik_bilgi": ["sensors"],
    "pil_bilgi": ["acpi", "-b"],
    "sistem_ozet": ["uname", "-srm"],
    "acik_kalma_suresi": ["uptime", "-p"],
    "surec_listele": ["ps", "-eo", "pid,comm,pcpu,pmem", "--sort=-pcpu"],
    "uygulama_listele": ["ls", "-1", "/usr/share/applications"],
    "pencere_listele": ["wmctrl", "-l"],
    "ekran_kilitle": ["loginctl", "lock-session"],
    "ag_durum": ["nmcli", "device", "status"],
    "ip_bilgi": ["ip", "-br", "address"],
    "wifi_listele": ["nmcli", "device", "wifi", "list", "--rescan", "no"],
    "port_listele": ["ss", "-lntu"],
    "tailscale_durum": ["tailscale", "status"],
    "servis_hatali_listele": ["systemctl", "--failed", "--no-pager"],
    "bluetooth_durum": ["bluetoothctl", "show"],
    "usb_listele": ["lsusb"],
    "pano_oku": ["wl-paste", "--no-newline", "--type", "text"],
    "uyku_modu": ["systemctl", "suspend"],
    "bilgisayar_kapat": ["systemctl", "poweroff"],
    "bilgisayar_yeniden_baslat": ["systemctl", "reboot"],
    "git_durum": ["git", "--no-optional-locks", "status", "-sb"],
    "git_gecmis": ["git", "--no-pager", "log", "-10", "--oneline"],
    "git_fark": ["git", "--no-pager", "diff", "--no-ext-diff", "--no-textconv"],
    "pencere_tam_ekran": ["wmctrl", "-r", ":ACTIVE:", "-b", "add,fullscreen"],
}
KAPALI = {
    "ses_seviyesi_ayarla",
    "ses_kapat_ac",
    "gpu_bilgi",
    "mining_baslat",
    "mining_durum",
    "mining_durdur",
    "web_ara",
    "site_ac",
    "hiz_testi",
    "dosya_ac",
}


def komut(argv, girdi=None):
    p = subprocess.run(
        argv,
        input=girdi if girdi is not None else "",
        capture_output=True,
        text=True,
        errors="replace",
        timeout=10,
        check=False,
    )
    if p.returncode:
        raise ValueError(f"{argv[0]} başarısız ({p.returncode}).")
    return p.stdout.strip()[:1200] or "Komut tamamlandı."


def corridor(veri):
    with socket.socket(socket.AF_UNIX) as sock:
        sock.settimeout(4)
        sock.connect("/run/corridor-display/settings.sock")
        sock.sendall(json.dumps(veri).encode() + b"\n")
        with sock.makefile("rb") as f:
            r = json.loads(f.readline(65536))
        if not isinstance(r, dict) or r.get("ok") is not True:
            raise ValueError("Corridor isteği kabul etmedi.")
        return "Corridor isteği kabul etti."


def kapi(t, k):
    r = json.loads(Path("/run/corridor-display/status.json").read_text())
    if not r.get("ok") or not 0 <= time.time() - r["timestamp"] < 5:
        raise ValueError("Kapı bilgisi güncel değil.")
    d = r["doors"][k]
    if t == "kapi_durum":
        return k + " · " + d["state"]
    op = {
        "kapi_baslat": "start",
        "kapi_durdur": "stop",
        "kapi_yeniden_baslat": "restart",
        "kapi_gec": "open",
    }[t]
    if op == "start" and d.get("state") not in ("stopped", "failed"):
        raise ValueError(
            "Kapı zaten açık veya geçişte. Yeniden başlatma ayrıca onaylanmalı."
        )
    if op in ("restart", "open", "stop") and d.get("state") != "running":
        raise ValueError("Kapı çalışır durumda değil.")
    if op == "open" and not d.get("booted"):
        raise ValueError("Kapı henüz hazır değil.")
    return corridor(
        {
            "command": "door-actions",
            "door": k,
            "action": op,
            "generation": d["generation"],
            "confirmed": op in ("stop", "restart"),
        }
    )


def yol(kok, isim):
    p = kok
    for part in Path(isim).parts:
        p = p / part
        if p.is_symlink():
            raise ValueError("Sembolik bağlantı kabul edilmiyor.")
    if p == kok or not p.resolve().is_relative_to(kok):
        raise ValueError("Dizin sınırı aşıldı.")
    return p


def normal(p):
    if not p.is_file() or p.is_symlink() or p.stat().st_nlink != 1:
        raise ValueError("Tek bağlantılı normal dosya gerekli.")


def tasi(p, h):
    # Aynı dosya sisteminde hedefi ezmeyen taşıma.
    normal(p)
    os.link(p, h, follow_symlinks=False)
    p.unlink()


class Araclar:
    def __init__(self, kok=None):
        self.kok = (kok or Path.home() / "Asistan").resolve()
        self.son = None
        self.saatler = []

    def dosya(self, t, a):
        k = self.kok
        if not k.is_dir():
            raise ValueError(f"Çalışma klasörü bulunamadı ({k}).")
        cop = yol(k, "_Cop")
        if t == "cop_kutusu":
            return (
                "\n".join(p.name for p in cop.iterdir()) if cop.exists() else "Çöp boş."
            )
        if t == "geri_al":
            if not self.son:
                raise ValueError("Bu oturumda geri alınacak silme yok.")
            tasi(*self.son)
            self.son = None
            return "Dosya geri getirildi."
        if t in ("dosya_bul", "dosya_icerik_ara", "son_dosyalar"):
            bulunan = []
            for i, f in enumerate(k.rglob("*")):
                if i >= 5000:
                    break
                if f.is_symlink() or cop in f.parents or f == cop:
                    continue
                if t == "dosya_bul" and a["ad"].casefold() not in f.name.casefold():
                    continue
                if t == "dosya_icerik_ara":
                    if (
                        not f.is_file()
                        or f.stat().st_size > 1048576
                        or f.stat().st_nlink != 1
                    ):
                        continue
                    if a["metin"] not in f.read_text(errors="replace"):
                        continue
                bulunan.append(f)
            bulunan.sort(key=lambda f: f.stat().st_mtime, reverse=True)
            return (
                "\n".join(str(p.relative_to(k)) for p in bulunan[:20])
                or "Sonuç bulunamadı."
            )
        p = yol(k, a["yol"])
        if p == cop or cop in p.parents:
            raise ValueError("Ayrılmış dizin.")
        if t == "klasor_olustur":
            p.mkdir(mode=0o700)
            return "Klasör oluşturuldu."
        normal(p)
        if t == "dosya_oku":
            with p.open("rb") as f:
                return f.read(2048).decode(errors="replace") or "Boş dosya."
        if t == "dosya_boyut":
            return f"{p.stat().st_size} bayt"
        if t == "dosya_sil":
            cop.mkdir(exist_ok=True, mode=0o700)
            h = cop / (uuid.uuid4().hex + "-" + p.name)
            tasi(p, h)
            self.son = h, p
            return "Yerel çöpe taşındı."
        if t == "arsiv_olustur":
            with zipfile.ZipFile(str(p) + ".zip", "x", zipfile.ZIP_DEFLATED) as z:
                z.write(p, p.name)
            return "ZIP oluşturuldu."
        if t == "arsiv_ac":
            with zipfile.ZipFile(p) as z:
                liste = z.infolist()
                if len(liste) > 500 or sum(v.file_size for v in liste) > 256 * 1024**2:
                    raise ValueError("Arşiv sınırı aşıldı.")
                if any(
                    Path(v.filename).is_absolute() or ".." in Path(v.filename).parts
                    for v in liste
                ):
                    raise ValueError("Geçersiz arşiv yolu.")
                h = p.with_name(p.name + "-acik")
                h.mkdir(mode=0o700)
                z.extractall(h)
                return "ZIP çıkarıldı."
        h = yol(k, a["hedef"])
        if h == cop or cop in h.parents:
            raise ValueError("Ayrılmış dizin.")
        if t == "dosya_ad_degistir":
            if "/" in a["hedef"]:
                raise ValueError("Yalnız yeni ad gerekli.")
            h = p.with_name(a["hedef"])
        elif h.is_dir():
            h = h / p.name
        if t == "dosya_kopyala":
            with p.open("rb") as src, h.open("xb") as dest:
                shutil.copyfileobj(src, dest)
            return "Kopyalandı."
        if t in ("dosya_ad_degistir", "dosya_tasi"):
            tasi(p, h)
            return "Taşındı."
        raise ValueError("Dosya işlemi desteklenmiyor.")

    def saat(self, t, a):
        now = datetime.datetime.now().astimezone()
        if t == "saat_tarih":
            return now.strftime("%d.%m.%Y %H:%M %Z")
        if t == "hatirlaticilari_listele":
            return (
                "\n".join(
                    ("Süresi doldu · " if dt <= now else "")
                    + dt.isoformat(timespec="minutes")
                    + " "
                    + m
                    for dt, m in sorted(self.saatler)
                )
                or "Kayıt yok."
            )
        if t == "hatirlatici_kur":
            h, m = map(int, a["saat"].split(":"))
            dt = now.replace(hour=h, minute=m, second=0, microsecond=0)
            if dt <= now:
                dt += datetime.timedelta(days=1)
        else:
            dt = now + datetime.timedelta(minutes=a["dakika"])
        if len(self.saatler) >= 100:
            raise ValueError("Sayaç listesi dolu.")
        self.saatler.append((dt, a.get("metin", "Sayaç")))
        return "Oturuma kaydedildi · " + dt.isoformat(timespec="minutes")

    def olaylar(self):
        # İstemciye bir kez teslim edilen sessiz bildirimler.
        now = datetime.datetime.now().astimezone()
        hazir = [
            {"time": dt.isoformat(timespec="seconds"), "text": m}
            for dt, m in self.saatler
            if dt <= now
        ]
        self.saatler = [(dt, m) for dt, m in self.saatler if dt > now]
        return hazir

    def calistir(self, t, a):
        if not gecerli(t, a) or t in KAPALI:
            raise ValueError("Bu araç gerçek modda kapalı veya hedef geçersiz.")
        if t in SABIT:
            return komut(SABIT[t])
        if t.startswith(("dosya_", "arsiv_")) or t in (
            "klasor_olustur",
            "geri_al",
            "son_dosyalar",
            "cop_kutusu",
        ):
            return self.dosya(t, a)
        if t.startswith("kapi_"):
            return kapi(t, a["kapi"])
        if t in (
            "saat_tarih",
            "zamanlayici_kur",
            "hatirlatici_kur",
            "hatirlaticilari_listele",
        ):
            return self.saat(t, a)
        if t == "bildirim_gonder":
            if len(self.saatler) >= 100:
                raise ValueError("Bildirim listesi dolu.")
            self.saatler.append((datetime.datetime.now().astimezone(), a["metin"]))
            return "Sessiz bildirim kuyruğa alındı."
        if t == "ping_test":
            # Adı bir kez çöz, onaylanan hedef dışında bir adrese gitme.
            hedef = a["hedef"].lower()
            if hedef not in ("ev-sunucu", "localhost", "127.0.0.1"):
                raise ValueError("Yalnız ev-sunucu ve localhost için ping açık.")
            ip = socket.gethostbyname(hedef)
            if ip == "192.0.2.5":
                raise ValueError("Bu hedef yasak.")
            return komut(["ping", "-n", "-c", "2", "-W", "2", ip])
        if t == "cpu_ram_bilgi":
            return komut(["uptime"]) + "\n" + komut(["free", "-h"])
        if t == "sohbet":
            return "Merhaba! Hangi sistem işlemine bakayım?"
        if t == "parlaklik_ayarla":
            return corridor(
                {"command": "brightness", "action": "set", "value": a["yuzde"]}
            )
        if t == "wifi_baglan":
            return komut(["nmcli", "connection", "up", "id", a["ssid"]])
        if t == "pano_yaz":
            return komut(["wl-copy", "--type", "text/plain"], a["metin"])
        if t == "calisma_alani_gec":
            return komut(["swaymsg", "workspace", "number", str(a["alan"])])
        if t == "ekran_goruntusu":
            f = self.kok / ("ekran-" + uuid.uuid4().hex + ".png")
            komut(["grim", str(f)])
            return str(f)
        if t in ("uygulama_ac", "surec_kapat", "pencere_kapat", "pencere_odakla"):
            app = a["uygulama"]
            if t == "uygulama_ac":
                # Yalnız sabit uygulama listesi, kullanıcıdan argüman alınmaz.
                subprocess.Popen(
                    [app],
                    stdin=subprocess.DEVNULL,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    start_new_session=True,
                )
                return app + " başlatma isteği gönderildi."
            if t == "surec_kapat":
                return komut(
                    ["pkill", "-TERM", "-u", str(os.getuid()), "-x", "--", app]
                )
            return komut(["wmctrl", "-x", "-c" if t == "pencere_kapat" else "-a", app])
        if t in ("servis_durum", "servis_yeniden_baslat", "gunluk_oku"):
            unit = a["servis"].removesuffix(".service") + ".service"
            if t == "gunluk_oku":
                return komut(["journalctl", "--no-pager", "-n", "12", "-u", unit])
            if t == "servis_durum":
                return komut(
                    [
                        "systemctl",
                        "show",
                        "-p",
                        "ActiveState",
                        "-p",
                        "SubState",
                        "--",
                        unit,
                    ]
                )
            return komut(["systemctl", "--no-ask-password", "restart", "--", unit])
        if t in ("paket_ara", "guncelleme_kontrol"):
            if shutil.which("apt-cache"):
                return komut(
                    ["apt-cache", "search", "--names-only", re.escape(a["paket"])]
                    if t == "paket_ara"
                    else ["apt", "list", "--upgradable"]
                )
            if shutil.which("dnf"):
                return komut(
                    ["dnf", "--cacheonly", "search", a["paket"]]
                    if t == "paket_ara"
                    else ["dnf", "--cacheonly", "list", "--upgrades"]
                )
            if shutil.which("pacman"):
                return komut(
                    ["pacman", "-Ss", re.escape(a["paket"])]
                    if t == "paket_ara"
                    else ["pacman", "-Qu"]
                )
        raise ValueError("Bu sistemde uygun yerel araç bulunamadı.")
