"""Corridor Home's local capability boundary. No network or GTK dependency at import.

Call run_tool(name, args) on a worker thread. Every invocation, including
undo, is built from local constants and checked data, never a command string.
"""
import json
import os
import re
import select
import shutil
import signal
import socket
import stat
import subprocess
import threading
import time
from collections import deque
from datetime import datetime
from pathlib import Path
from urllib.parse import quote_plus, urlencode, unquote, urlsplit

DISPLAY = Path("/run/corridor-display")
PROC = Path("/proc")
SYS = Path("/sys/class")
DESKTOP = Path("/usr/share/applications")
SINK = "@DEFAULT_AUDIO_SINK@"
TIMEOUT = 4
PLAN_SECONDS = 15
LOG_LIMIT = 256 * 1024
LOCK = threading.Lock()
UNDO = deque(maxlen=20)

# An installed desktop file is necessary, never sufficient. Don't interpret
# Exec=, apps.json (recent/pinned IDs), a window title, or a remote executable.
APPS = {
    "brave": ("brave-browser.desktop", "brave-browser", "Brave"),
    "alacritty": ("Alacritty.desktop", "alacritty", "Alacritty"),
}
APP_IDS = {"brave": ("brave-browser", "brave", "Brave-browser", "Brave"),
           "alacritty": ("Alacritty", "alacritty")}
EXE = {"brave": ("/opt/brave.com/brave/brave", "/usr/bin/brave-browser"),
       "alacritty": ("/usr/bin/alacritty",)}
DOORS = {"kapi_baslat": "start", "kapi_durdur": "stop", "kapi_yeniden_baslat": "restart",
         "kapi_gec": "open", "kapi_durum": "status"}
REQUIRE_CONFIRM = frozenset({"kapi_durdur", "kapi_yeniden_baslat", "surec_kapat"})
WINDOWS = {"pencere_odakla", "pencere_kapat", "surec_kapat"}
INFO = {"saat_tarih", "sistem_ozet", "cpu_ram_bilgi", "disk_bilgi", "acik_kalma_suresi",
        "pil_bilgi", "sicaklik_bilgi", "ag_durum", "ip_bilgi", "wifi_listele", "uygulama_listele"}
SCHEMA = {
    **dict.fromkeys(INFO | {"pano_oku", "pano_temizle", "pencere_listele", "pencere_tam_ekran", "geri_al",
                            "ses_durum", "parlaklik_durum", "surec_listele"}, None),
    **dict.fromkeys(DOORS, "kapi"),
    **dict.fromkeys(WINDOWS | {"uygulama_ac"}, "uygulama"),
    **dict.fromkeys(("ses_degistir", "pencere_degistir", "calisma_alani_degistir"), "yon"),
    "ses_seviyesi_ayarla": "yuzde", "parlaklik_ayarla": "yuzde", "ses_kapat_ac": "sessiz",
    "mail_taslagi": None,
    "program_ac": "ad", "calisma_alani_gec": "alan", "pano_yaz": "metin", "site_ac": "adres", "web_ara": "sorgu",
}
DOMAIN = re.compile(r"(?:https://)?(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+"
                    r"[a-z]{2,24}(?:/[a-z0-9_~./%?#=&+-]*)?", re.I | re.ASCII)


class ToolError(Exception):
    """Only fixed local messages reach the user."""


def validate(name, args):
    if type(name) is not str or name not in SCHEMA:
        raise ToolError("Bunu yapamıyorum. Laptopta bu araç yok veya kapalı.")
    if name == "mail_taslagi":
        if (type(args) is not dict or not {"konu", "govde"} <= set(args) <= {"konu", "govde", "kime"}
                or any(not isinstance(v, str) or not v.strip() or len(v) > (4000 if k == "govde" else 240)
                       or not all(c.isprintable() or (k == "govde" and c == "\n") for c in v)
                       for k, v in args.items())):
            raise ToolError("Mail taslağı alanları geçersiz.")
        return
    if name == "pencere_tam_ekran" and type(args) is dict and set(args) == {"etkin"}:
        if type(args["etkin"]) is not bool:
            raise ToolError("Tam ekran değeri geçersiz.")
        return
    key = SCHEMA[name]
    if type(args) is not dict or set(args) != ({key} if key else set()):
        raise ToolError("Araç alanları geçersiz.")
    if not key:
        return
    v = args[key]
    if key == "metin":
        # Clipboard text is data for the user to paste; it may be a whole message.
        if type(v) is not str or not v.strip() or len(v) > 2000 or not all(c.isprintable() or c == "\n" for c in v):
            raise ToolError("Panoya yazılacak metin geçersiz.")
        return
    if key in ("alan", "yuzde"):
        ok = type(v) is int and (1 <= v <= 10 if key == "alan" else 0 <= v <= 100)
    elif key == "sessiz":
        ok = type(v) is bool
    elif type(v) is not str or not (1 <= len(v) <= 240 and v.isprintable() and v.strip()):
        ok = False
    elif key == "kapi":
        ok = v in ("windows", "zorin")
    elif key == "uygulama":
        ok = v in (*APPS, "terminal")
    elif key == "yon":
        ok = v in (("artir", "azalt") if name == "ses_degistir" else ("ileri", "geri"))
    elif key == "adres":
        if not DOMAIN.fullmatch(v):
            raise ToolError("Araç değeri geçersiz.")
        path = urlsplit(v if v.startswith("https://") else "https://" + v).path
        ok = ".." not in unquote(path) and not v.lower().split("://")[-1].split("/")[0].endswith(
            (".local", ".localhost", ".internal", ".lan", ".onion", ".home", ".arpa",
             ".pdf", ".doc", ".docx", ".txt", ".json", ".toml", ".zip", ".key", ".pem", ".png",
             ".jpg", ".jpeg", ".gif", ".mp3", ".mp4", ".csv", ".xlsx", ".sh", ".py", ".desktop"))
    else:
        # Plain data for GTK or a percent-encoded search. Never parsed by Sway.
        ok = not any(c in v for c in (";", "$(", "..", "`", "\\", "|", "<", ">"))
    if not ok:
        raise ToolError("Laptopta bu uygulama yok veya izinli değil." if key == "uygulama"
                        else "Araç değeri geçersiz.")


def installed(app):
    desktop, binary, _ = APPS[app]
    return (DESKTOP / desktop).is_file() and bool(shutil.which(binary))


def read(path, limit=65536):
    with path.open("rb") as f:
        data = f.read(limit + 1)
    if len(data) > limit:
        raise ToolError("Yerel çıktı sınırı aşıldı.")
    return data.decode().strip()


def programs():
    """{desktop id: name} of the graphical programs the signed image offers; nothing from the writable home."""
    found = {}
    for path in sorted(DESKTOP.glob("*.desktop")):
        try:
            text = path.read_text(encoding="utf-8").split("\n[Desktop Action", 1)[0]
        except (OSError, UnicodeError):
            continue
        name = re.search(r"^Name=(.+)", text, re.M)
        if name and not re.search(r"^(?:NoDisplay|Hidden|Terminal)=true", text, re.M):
            found[path.stem] = name[1].strip()
    return found


def folded(text):
    return re.sub(r"[^a-z0-9]", "", text.translate(str.maketrans("çğıöşüÇĞİÖŞÜ", "cgiosucgiosu")).lower())


def find_program(wanted):
    """The one installed program the user means, or an error that names the choices."""
    want, all_programs = folded(wanted), programs()
    for test in (lambda n: n == want, lambda n: n.startswith(want), lambda n: want in n or len(n) > 3 and n in want):
        hits = [i for i, n in all_programs.items() if len(want) > 1 and (test(folded(n)) or test(folded(i)))]
        if len(hits) == 1:
            return hits[0], all_programs[hits[0]]
        if hits:
            raise ToolError("Hangisi? " + ", ".join(sorted(all_programs[h] for h in hits)))
    raise ToolError(f"“{wanted[:40]}” yüklü değil. Yüklü programlar: " + ", ".join(sorted(set(all_programs.values()))))


def top_programs(count=5):
    """Programs by resident memory; all processes of one program are added up."""
    totals = {}
    for path in PROC.iterdir():
        if not path.name.isdigit():
            continue
        try:
            status = (path / "status").read_text()
            size = re.search(r"^VmRSS:\s+(\d+)", status, re.M)
            shared = re.search(r"^RssShmem:\s+(\d+)", status, re.M)
            name = re.search(r"^Name:\s+(.+)", status, re.M)[1]
        except (OSError, TypeError, UnicodeError):
            continue
        if size:
            kib = int(size[1]) - (int(shared[1]) if shared and not name.startswith("qemu") else 0)
            totals[name] = totals.get(name, 0) + max(kib, 0)
    top = sorted(totals.items(), key=lambda x: -x[1])[:count]
    return "En çok bellek kullananlar · " + ", ".join(f"{n} {k / 1048576:.1f} GiB" for n, k in top)


def audit(name, args):
    root = Path(os.environ.get("XDG_STATE_HOME") or Path.home() / ".local/state") / "corridor"
    root.mkdir(mode=0o700, parents=True, exist_ok=True)
    path = root / "assistant-actions.log"
    safe = {k: ("[gizli]" if k in ("adres", "metin", "sorgu", "kime", "konu", "govde") else v) for k, v in args.items()}
    row = dict(time=datetime.now().astimezone().isoformat(timespec="seconds"), tool=name, args=safe)
    for attempt in range(2):
        fd = os.open(path, os.O_APPEND | os.O_WRONLY | os.O_CREAT | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600)
        try:
            st = os.fstat(fd)
            if not stat.S_ISREG(st.st_mode) or st.st_uid != os.getuid() or st.st_nlink != 1:
                raise OSError
            os.fchmod(fd, 0o600)
            if st.st_size + 1024 <= LOG_LIMIT:
                return os.fdopen(fd, "a", encoding="utf-8"), row
        except BaseException:
            os.close(fd)
            raise
        os.close(fd)
        path.replace(path.with_suffix(".log.1"))
    raise OSError


class Job:
    def __init__(self, cancel, deadline, desktop):
        self.cancel = cancel
        self.deadline = deadline
        self.desktop = desktop

    def remaining(self, end=None):
        if self.cancel.is_set():
            raise ToolError("Durduruldu.")
        left = min(self.deadline, end or self.deadline) - time.monotonic()
        if left <= 0:
            raise TimeoutError
        return left

    def command(self, *argv, launch=False, limit=65536):
        self.remaining()
        end = time.monotonic() + TIMEOUT
        proc = subprocess.Popen(list(argv), shell=False, start_new_session=True,
                                stdin=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                stdout=subprocess.DEVNULL if launch else subprocess.PIPE,
                                env=dict(os.environ, LC_ALL="C") if not launch else None)
        try:
            if launch:
                # The application must outlive the card. Catch immediate launch
                # errors and reap the child later without holding a GTK thread.
                try:
                    proc.wait(timeout=.25)
                except subprocess.TimeoutExpired:
                    threading.Thread(target=proc.wait, daemon=True).start()
                    return ""
                data = b""
            else:
                data = bytearray()
                with proc.stdout:
                    while True:
                        if not select.select([proc.stdout], [], [], min(.05, self.remaining(end)))[0]:
                            continue
                        chunk = os.read(proc.stdout.fileno(), min(8192, limit + 1 - len(data)))
                        if not chunk:
                            break
                        data.extend(chunk)
                        if len(data) > limit:
                            raise ToolError("Yerel çıktı sınırı aşıldı.")
                while proc.poll() is None:
                    self.cancel.wait(min(.03, self.remaining(end)))
            if proc.returncode:
                raise ToolError(f"{argv[0]} işlemi başarısız oldu ({proc.returncode}).")
            return data.decode("utf-8", "replace").strip()
        except BaseException:
            # Only our short-lived helper group. Never signal an existing app.
            if not launch and proc.returncode is None:
                try:
                    os.killpg(proc.pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
                proc.wait()
            raise

    def settings(self, **payload):
        self.remaining()
        end = time.monotonic() + TIMEOUT
        with socket.socket(socket.AF_UNIX) as sock:
            sock.settimeout(self.remaining(end))
            sock.connect(str(DISPLAY / "settings.sock"))
            self.remaining(end)
            sock.sendall(json.dumps(payload).encode() + b"\n")
            data = bytearray()
            while b"\n" not in data:
                if not select.select([sock], [], [], min(.05, self.remaining(end)))[0]:
                    continue
                chunk = sock.recv(4096)
                if not chunk or len(data) + len(chunk) > 16384:
                    raise ToolError("Corridor yanıtı geçersiz.")
                data.extend(chunk)
        reply = json.loads(data)
        if not isinstance(reply, dict) or reply.get("ok") is not True:
            raise ToolError("Corridor isteği kabul etmedi. Durumu yeniden kontrol edin.")
        return reply

    def door(self, name, key):
        data = json.loads(read(DISPLAY / "status.json"))
        if data.get("ok") is not True or not 0 <= time.time() - data["timestamp"] < 5:
            raise ToolError("Kapı bilgisi güncel değil.")
        door = data["doors"][key]
        state, gen = door["state"], door["generation"]
        title = key.capitalize()
        action = DOORS[name]
        if type(gen) is not int or not 0 <= gen < 2**64:
            raise ToolError("Kapı nesli geçersiz.")
        ready = state == "running" and door.get("booted") is True
        if action == "status":
            return title + " · " + {"starting": "başlıyor", "running": "hazır" if ready else "açılıyor",
                                    "stopping": "duruyor", "stopped": "kapalı", "failed": "hata"}[state]
        if action == "open":
            if not ready:
                raise ToolError("Kapı hazır değil. Önce başlatıp açılmasını bekleyin.")
            self.command("swaymsg", "-q", "-t", "send_tick", "nop corridor-show " + key)
            return title + " kapısına geçiş istendi."
        if action == "start":
            if ready:
                self.command("swaymsg", "-q", "-t", "send_tick", "nop corridor-show " + key)
                return title + " kapısına geçiş istendi."
            if state not in ("stopped", "failed"):
                raise ToolError("Kapı zaten açık veya geçişte.")
            if Path("/run/corridor-eco-session").exists() or (
                    key == "zorin" and (DISPLAY / "zorin-journal-needed").exists()):
                raise ToolError("Bu kipte kapı başlatılamıyor. Home kapı menüsünü kontrol edin.")
            self.command("swaymsg", "-q", "-t", "send_tick", "nop corridor-start " + key)
            return f"{title} için başlatma isteği kabul edildi."
        elif state != "running":
            raise ToolError("Kapı çalışır durumda değil.")
        # The kiosk socket checks the observed generation, then accepts only
        # graceful stop/restart. It rejects even an extra field on 'start'.
        self.settings(command="door-actions", door=key, action=action, generation=gen,
                      **({} if action == "start" else {"confirmed": True}))
        verb = {"start": "başlatma", "stop": "durdurma", "restart": "yeniden başlatma"}[action]
        return f"{title} için {verb} isteği kabul edildi."

    def volume(self, name, value):
        raw = self.command("wpctl", "get-volume", SINK)
        m = re.fullmatch(r"Volume: (\d(?:\.\d{1,5})?)( \[MUTED\])?", raw)
        if not m:
            raise ToolError("Ses düzeyi okunamadı.")
        before, muted = round(float(m[1]) * 100), bool(m[2])
        if name == "ses_durum":
            return f"Ses %{before}" + (" · sessiz" if muted else " · açık")
        if name == "ses_kapat_ac":
            if value != muted:
                self.command("wpctl", "set-mute", SINK, "1" if value else "0")
                UNDO.append(("mute", muted))
            return "Ses kapalı." if value else "Ses açık."
        if before > 100:
            raise ToolError("Ses %100 üzerinde. Önce Home’dan düzeyi düşürün.")
        if name == "ses_degistir":
            value = max(0, min(100, before + (10 if value == "artir" else -10)))
        if before != value:
            self.set_volume(value)
            UNDO.append(("volume", before))
        return f"Ses %{value}" + (" · sessiz mod sürüyor" if muted else "")

    def set_volume(self, value):
        self.command("wpctl", "set-volume", "-l", "1.0", SINK, f"{value}%")

    def brightness(self, value):
        old = self.settings(command="brightness", action="get")["percent"]
        if type(old) is not int or not 0 <= old <= 100:
            raise ToolError("Parlaklık okunamadı.")
        new = self.settings(command="brightness", action="set", value=value)["percent"]
        if old != new:
            UNDO.append(("brightness", old))
        return f"Parlaklık %{new}"

    def workspaces(self):
        items = json.loads(self.command("swaymsg", "-r", "-t", "get_workspaces"))
        current = next((w["name"] for w in items if w.get("focused")), None)
        names = sorted([w["name"] for w in items if numbered(w["name"])], key=int)
        if current not in ["ultra", *names]:
            raise ToolError("Önce Home’a dönün.")
        return current, ["ultra", *names]

    def switch(self, target):
        if target != "ultra" and not numbered(target):
            raise ToolError("Masaüstü geçersiz.")
        self.command("swaymsg", "-q", "workspace --no-auto-back-and-forth " + target)

    def workspace(self, value):
        current, names = self.workspaces()
        target = str(value)
        if type(value) is str:
            if len(names) == 1:
                raise ToolError("Başka açık masaüstü yok.")
            target = names[(names.index(current) + (1 if value == "ileri" else -1)) % len(names)]
        if current != target:
            self.switch(target)
            UNDO.append(("desktop", current))
        return "Masaüstü · " + ("Home" if target == "ultra" else target)

    def others(self):
        """(node, desktop id, workspace) of windows that belong to other installed programs."""
        names, found = programs(), []
        stack = [(json.loads(self.command("swaymsg", "-r", "-t", "get_tree", limit=1 << 20)), None)]
        while stack:
            node, ws = stack.pop()
            ws = node.get("name") if node.get("type") == "workspace" else ws
            identity = folded(str(node.get("app_id") or (node.get("window_properties") or {}).get("class") or ""))
            if ws and numbered(ws) and node.get("pid") and len(identity) > 2 and not owned_app(node):
                match = next((i for i in names if folded(i) in identity or identity in folded(i)), None)
                if match:
                    found.append((node, match, ws))
            stack += [(c, ws) for c in node.get("nodes", []) + node.get("floating_nodes", [])]
        return sorted(found, key=lambda x: int(x[2]))

    def program(self, wanted):
        entry, title = find_program(wanted)
        known = next((a for a, (desktop, _, _) in APPS.items() if desktop == entry + ".desktop"), None)
        if known:
            return self.launch(known)
        running = next(((n, ws) for n, i, ws in self.others() if i == entry), None)
        current, names = self.workspaces()
        if running:
            self.target(running[0]["id"], running[0]["pid"], "focus")
            if current != running[1]:
                UNDO.append(("desktop", current))
            return f"{title} zaten açıktı, öne getirildi."
        if current == "ultra":
            current = str(next(i for i in range(1, len(names) + 1) if str(i) not in names))
            self.switch(current)
            if self.desktop:
                self.desktop(current)
        self.command("gtk-launch", entry, launch=True)
        return f"{title} açılışı istendi."

    def focus_brave(self, workspace):
        """Focus the most recent Brave window on this desktop so that a new tab opens there."""
        if workspace == "ultra":
            return False
        try:
            node = next(n for n, app, ws in self.windows() if app == "brave" and ws == workspace)
            self.command("swaymsg", f"[con_id={int(node['id'])}] focus")
            # A successful command need not have matched a live window.
            return any(n["id"] == node["id"] and n.get("focused") for n, _, _ in self.windows())
        except (StopIteration, OSError, ValueError, KeyError, ToolError):
            return False

    def launch(self, app, url=None):
        if not installed(app):
            raise ToolError("Laptopta bu uygulama yok veya Home’a kayıtlı değil.")
        current, names = self.workspaces()
        if current == "ultra":
            target = str(next(i for i in range(1, len(names) + 1) if str(i) not in names))
            self.switch(target)

        _, executable, title = APPS[app]
        args = []
        if app == "brave":
            # The flag lets the page tools read the page; it counts only for the first Brave process.
            args = ["--force-renderer-accessibility"]
            # Reuse a Brave window of this desktop: a new tab instead of ever narrower tiles.
            if not (url and self.focus_brave(current)):
                args.append("--new-window")
        if url:
            args.append(url)
        try:
            self.command(executable, *args, launch=True)
            if current == "ultra" and self.desktop:
                self.desktop(target)
        except (OSError, ToolError):
            if current == "ultra" and not self.cancel.is_set():
                self.switch("ultra")
            raise
        return f"{title} açılışı istendi" + (" · " + url.split("/")[2] if url else ".")

    def windows(self):
        tree = json.loads(self.command("swaymsg", "-r", "-t", "get_tree", limit=1 << 20))
        found = []

        def walk(node, ws=None):
            if node.get("type") == "workspace":
                ws = node.get("name")
                if ws != "ultra" and not numbered(ws):
                    return
            if ws and (app := owned_app(node)):
                found.append((node, app, ws))
            order = {cid: i for i, cid in enumerate(node.get("focus", []))}
            children = node.get("nodes", []) + node.get("floating_nodes", [])
            for child in sorted(children, key=lambda n: order.get(n.get("id"), len(order))):
                walk(child, ws)
        walk(tree)
        return found

    def window(self, name, value):
        windows = self.windows()
        if name == "pencere_listele":
            names = programs()
            rows = [(ws, APPS[a][2]) for _, a, ws in windows] + [(ws, names[i]) for _, i, ws in self.others()]
            return ", ".join(f"{title} ({ws})" for ws, title in sorted(rows)) or "Kayıtlı açık pencere yok."
        matches = [w for w in windows if name not in WINDOWS or w[1] == value]
        if not matches:
            raise ToolError("Bu kullanıcıya ait eşleşen bir uygulama penceresi yok.")
        node, app, ws = matches[0]
        if name == "pencere_degistir":
            if node.get("focused") and len(matches) == 1:
                raise ToolError("Başka kayıtlı pencere yok.")
            if value == "geri":
                node, app, ws = matches[-1]
            elif node.get("focused"):
                node, app, ws = matches[1]
        cid, pid = node["id"], node["pid"]
        title = f"{APPS[app][2]} · {ws}"
        if name in ("pencere_kapat", "surec_kapat"):
            # Aynı uygulamanın tüm pencereleri, hangi masaüstünde olursa olsun.
            for n, _, _ in matches:
                self.target(n["id"], n["pid"], "kill")
            return title + (f" ve {len(matches) - 1} pencere daha" if len(matches) > 1 else "") + " kapatma isteği gönderildi."
        current, _ = self.workspaces()
        if not node.get("focused"):
            self.target(cid, pid, "focus")
        if name == "pencere_tam_ekran":
            enabled = bool(node.get("fullscreen_mode"))
            if enabled is value:
                return title + (" zaten tam ekranda." if enabled else " zaten pencere kipinde.")
            self.target(cid, pid, "fullscreen disable" if enabled else "fullscreen enable")
            UNDO.append(("fullscreen", (cid, pid, enabled)))
            return title + (" tam ekrandan çıktı." if enabled else " tam ekranda.")
        if current != ws:
            UNDO.append(("desktop", current))
        return title + " öne getirildi."

    def target(self, cid, pid, action):
        self.command("swaymsg", "-q", f"[con_id={cid} pid={pid}] {action}")

    def undo(self):
        if not UNDO:
            raise ToolError("Bu oturumda geri alınabilir işlem yok.")
        kind, old = UNDO[-1]
        if kind == "volume":
            self.set_volume(old)
            result = f"Ses %{old}."
        elif kind == "mute":
            self.command("wpctl", "set-mute", SINK, "1" if old else "0")
            result = "Ses kapalı." if old else "Ses açık."
        elif kind == "brightness":
            self.settings(command="brightness", action="set", value=old)
            result = f"Parlaklık %{old}."
        elif kind == "desktop":
            self.switch(old)
            result = "Masaüstü · " + old
        else:
            cid, pid, enabled = old
            if not any((n["id"], n["pid"]) == (cid, pid) for n, _, _ in self.windows()):
                raise ToolError("Önceki pencere artık yok.")
            self.target(cid, pid, "fullscreen enable" if enabled else "fullscreen disable")
            result = "Tam ekran ayarı geri yüklendi."
        UNDO.pop()
        return "Geri alındı. " + result

    def perform(self, name, args):
        value = args.get(SCHEMA[name])
        if value == "terminal" and SCHEMA[name] == "uygulama":
            value = "alacritty"
        if name in DOORS:
            return self.door(name, value)
        if name.startswith("ses_"):
            return self.volume(name, value)
        if name == "parlaklik_durum":
            level = self.settings(command="brightness", action="get")["percent"]
            if type(level) is not int or not 0 <= level <= 100:
                raise ToolError("Parlaklık okunamadı.")
            return f"Parlaklık %{level}"
        if name == "parlaklik_ayarla":
            return self.brightness(value)
        if name in WINDOWS or name.startswith("pencere_"):
            return self.window(name, args.get("etkin", value))
        if name.startswith("calisma_alani_"):
            return self.workspace(value)
        if name == "uygulama_ac":
            return self.launch(value)
        if name == "program_ac":
            return self.program(value)
        if name == "mail_taslagi":
            url = "https://mail.google.com/mail/?" + urlencode({
                "view": "cm", "fs": "1", "to": args.get("kime", ""),
                "su": args["konu"], "body": args["govde"]})
            self.launch("brave", url)
            return "Gmail taslağı açıldı. Mail gönderilmedi."
        if name == "site_ac":
            return self.launch("brave", value if value.lower().startswith("https://") else "https://" + value)
        if name == "web_ara":
            return self.launch("brave", "https://search.brave.com/search?q=" + quote_plus(value))
        if name in ("pano_yaz", "pano_oku", "pano_temizle"):
            from home_clipboard import clipboard
            if name == "pano_temizle":
                clipboard("", self.cancel, min(self.deadline, time.monotonic() + TIMEOUT))
                return "Pano temizlendi."
            return clipboard(value, self.cancel, min(self.deadline, time.monotonic() + TIMEOUT))
        if name == "geri_al":
            return self.undo()
        return self.info(name)

    def info(self, name):
        if name == "surec_listele":
            return top_programs()
        if name == "saat_tarih":
            now = datetime.now().astimezone()
            day = ("Pazartesi", "Salı", "Çarşamba", "Perşembe", "Cuma", "Cumartesi", "Pazar")[now.weekday()]
            return now.strftime(f"%H:%M · {day} · %d.%m.%Y %Z")
        if name == "acik_kalma_suresi":
            minutes = int(float(read(PROC / "uptime").split()[0])) // 60
            return f"{minutes // 60} saat {minutes % 60} dakikadır açık."
        if name == "disk_bilgi":
            total, _, free = shutil.disk_usage(Path.home())
            return f"Ev dizini · {free / 2**30:.1f} GiB boş / {total / 2**30:.1f} GiB"
        if name in ("sistem_ozet", "cpu_ram_bilgi"):
            mem = {k: int(v) for k, v in re.findall(r"^(MemTotal|MemAvailable):\s+(\d+)", read(PROC / "meminfo"), re.M)}
            total = mem["MemTotal"]
            load = float(read(PROC / "loadavg").split()[0])
            if name == "sistem_ozet":
                cpu = re.search(r"^model name\s*:\s*(.+)", read(PROC / "cpuinfo", 1 << 20), re.M)
                try:
                    release = Path("/usr/lib/corridor/VERSION").read_text().strip()
                except OSError:
                    release = "corridor-os"
                try:
                    out = json.loads(self.command("swaymsg", "-r", "-t", "get_outputs"))[0]
                    mode = out["current_mode"]
                    screen = f" · ekran {mode['width']}×{mode['height']} {round(mode['refresh'] / 1000)} Hz, ölçek {out['scale']:g}"
                except (ToolError, ValueError, KeyError, IndexError, TypeError):
                    screen = ""
                return (f"{release} (Fedora tabanlı) · {cpu[1].strip() if cpu else 'işlemci bilinmiyor'}, {os.cpu_count()} iş parçacığı · "
                        f"RAM {(total - mem['MemAvailable']) / 2**20:.1f}/{total / 2**20:.1f} GiB · Linux {os.uname().release.split('-')[0]}{screen}")
            return (f"Linux {os.uname().release} · {os.cpu_count()} mantıksal CPU · 1 dk yük {load:.2f} · "
                    f"RAM {(total - mem['MemAvailable']) / 2**20:.1f}/{total / 2**20:.1f} GiB")
        if name == "pil_bilgi":
            for bat in sorted((SYS / "power_supply").glob("BAT*")):
                level = int(read(bat / "capacity"))
                state = read(bat / "status")
                return f"Pil %{level} · " + {"Charging": "şarj oluyor", "Discharging": "pilde",
                                          "Full": "dolu", "Not charging": "şarj olmuyor"}.get(state, "bilinmiyor")
            raise ToolError("Pil bilgisi yok.")
        if name == "sicaklik_bilgi":
            values = []
            for sensor in sorted((SYS / "thermal").glob("thermal_zone*/temp"))[:32]:
                try:
                    values.append(int(read(sensor)) / 1000)
                except (OSError, ValueError):
                    continue
            if not values:
                raise ToolError("Sıcaklık sensörü bulunamadı.")
            return f"En sıcak bölge {max(values):.1f} °C."
        if name == "uygulama_listele":
            return "Yüklü programlar · " + (", ".join(sorted(set(programs().values()))) or "yok")
        if name == "wifi_listele":
            data = self.command("nmcli", "-t", "-f", "SSID", "device", "wifi", "list", "--rescan", "no")
            return "Wi-Fi · " + (", ".join(dict.fromkeys(data.splitlines())) or "kayıtlı tarama yok")
        if name == "ag_durum":
            state = {"full": "İnternet bağlantısı var", "limited": "Ağa bağlı ama internet yok", "portal": "Giriş sayfası bekleyen bir ağ",
                     "none": "Bağlantı yok"}.get(self.command("nmcli", "networking", "connectivity", "check"), "Bağlantı durumu bilinmiyor")
            link = next((row.split(":", 2) for row in self.command(
                "nmcli", "-t", "-f", "TYPE,STATE,CONNECTION", "device").splitlines()
                if row.startswith(("wifi:connected:", "ethernet:connected:"))), None)
            return state + (f" · {'Wi-Fi' if link[0] == 'wifi' else 'Kablo'}: {link[2]}" if link else "")
        if name == "ip_bilgi":
            items = json.loads(self.command("ip", "-j", "address", "show", "up"))
            entries = []
            for row in items:
                if "LOOPBACK" in row.get("flags", []):
                    continue
                ips = [a["local"] for a in row["addr_info"] if a.get("scope") == "global"]
                if ips:
                    entries.append(row["ifname"] + " · " + ", ".join(ips))
            return " / ".join(entries) or "Etkin ağ adresi yok."
        raise ToolError("Laptopta bu araç yok.")


def numbered(text):
    return isinstance(text, str) and re.fullmatch("[1-9][0-9]{0,8}", text)


def owned_app(node):
    # Sway's pid comes from the Wayland client. Match exact app identity AND
    # local process owner/executable. No regex supplied by the user or server.
    pid, cid = node.get("pid"), node.get("id")
    if any(type(n) is not int or not 1 <= n < 2**31 for n in (pid, cid)):
        return None
    app_id = node.get("app_id") or (node.get("window_properties") or {}).get("class")
    for app, ids in APP_IDS.items():
        if app_id not in ids or not installed(app):
            continue
        path = PROC / str(pid)
        try:
            if path.stat().st_uid == os.getuid() and os.readlink(path / "exe") in EXE[app]:
                return app
        except OSError:
            pass


def run_tool(name, args, *, cancel=None, deadline=None, desktop=None, agent_step=None):
    """Return {ok: bool, message: local display text, code: safe result enum}."""
    job = Job(cancel or threading.Event(), deadline or time.monotonic() + PLAN_SECONDS, desktop)
    try:
        args = args.copy() if type(args) is dict else args
        validate(name, args)
    except ToolError as error:
        return dict(ok=False, message=str(error), code="invalid")
    if not LOCK.acquire(blocking=False):
        return dict(ok=False, message="Başka bir işlem sürüyor.", code="busy")
    try:
        try:
            log, row = audit(name, args)
        except OSError:
            return dict(ok=False, message="Eylem günlüğü açılamadı. İşlem yapılmadı.", code="failed")
        with log:
            if type(agent_step) is int and 1 <= agent_step <= 6:
                row.update(agent="goose", step=agent_step)
            try:
                job.remaining()
                text = job.perform(name, args)
                message = "".join(c if c.isprintable() else " " for c in text[:600])
                if len(text) > 600:
                    message = message[:599] + "…"
                code = "ok"
            except ToolError as error:
                message = str(error)
                code = "cancelled" if job.cancel.is_set() else "failed"
            except TimeoutError:
                message, code = "Yerel işlem zaman aşımına uğradı.", "timeout"
            except FileNotFoundError:
                message, code = "Laptopta bu araç veya gerekli kaynak yok.", "missing"
            except (OSError, ValueError, TypeError, KeyError, IndexError, AttributeError,
                    OverflowError, RecursionError, ImportError, RuntimeError):
                message, code = "Yerel işlem başarısız. Oturumu ve izinleri kontrol edin.", "failed"
            log.write(json.dumps(dict(row, result=code), ensure_ascii=False) + "\n")
        return dict(ok=code == "ok", message=message, code=code)
    except OSError:
        return dict(ok=False, message="İşlem günlüğü yazılamadı. Sonucu kontrol edin.", code="failed")
    finally:
        LOCK.release()
