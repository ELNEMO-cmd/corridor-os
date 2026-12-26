"""Tek kullanımlık, kısa ömürlü onaylar. İstemciden plan kabul edilmez."""

import copy
import secrets
import subprocess
import threading
import time
import zipfile

from .calistir import KAPALI, Araclar
from .karar import karar
from .kural import uyusmaz
from .model import ARAC
from .parca import bol
from .sema import ONAY, YAZMA, cikar, gecerli
from .desktop import DESKTOPS, guest_screen
from .model_choice import valid_choice, api_config, ambiguous_shutdown


def cevap(status, msg, kimlik=None):
    return {
        "id": kimlik or secrets.token_hex(16),
        "status": status,
        "message": msg,
        "tool": "",
        "category": "",
        "args": {},
        "confidence": 0.0,
        "dangerous": False,
        "needs_confirm": False,
        "plan": [],
        "result": None,
        "alternatives": [],
    }


def ozet(plan):
    return " → ".join(
        p["tool"].replace("_", " ")
        + (
            " · " + ", ".join(f"{k}={v}" for k, v in p["args"].items())
            if p["args"]
            else ""
        )
        for p in plan
    )


class Oturum:
    def __init__(self, tahmin, gercek=False, araclar=None, ttl=90, yavas=None):
        self.yavas = yavas
        self.tahmin = tahmin
        self.gercek = gercek
        self.araclar = araclar or Araclar()
        self.ttl = ttl
        self.bekleyen = {}
        self.sonuclar = {}
        self.kilit = threading.Lock()
        self.izler = {}

    def istemci_plani(self, req, *, trace=True):
        """TCP ve Jarvis için yalnız plan üret. Yetki istekten okunmaz."""
        if self.gercek:
            raise ValueError("TCP üzerinden sunucuda işlem yapılamaz.")
        if isinstance(req, dict) and req.get("op") == "tool_result":
            return self.sonuc_al(req)
        r = self.iste(req, istemci=True, trace=trace)
        if r["status"] in ("confirm", "done"):
            r.update(exec="client", report=1)
            with self.kilit:
                if len(self.sonuclar) >= 128:
                    self.sonuclar.pop(next(iter(self.sonuclar)))
                self.sonuclar[r["id"]] = (time.monotonic() + self.ttl, [p["tool"] for p in r["plan"]])
        return dict(r, dry_run=True)

    def sonuc_al(self, req):
        """One ordered, bounded receipt. No text, clipboard or command output."""
        uid, rows = req.get("id"), req.get("steps")
        errors = ("invalid", "busy", "failed", "cancelled", "timeout", "missing")
        reject = dict(status="rejected", dry_run=True, error="invalid_result")
        with self.kilit:
            if (set(req) != {"op", "id", "steps"} or not isinstance(uid, str)
                    or uid not in self.sonuclar or type(rows) is not list):
                return reject
            end, names = self.sonuclar[uid]
            if time.monotonic() >= end or not 1 <= len(rows) <= len(names):
                return reject
            for i, row in enumerate(rows):
                if (type(row) is not dict or set(row) != {"tool", "code"} or row["tool"] != names[i]
                        or row["code"] not in ("ok", *errors)
                        or (row["code"] != "ok" and i != len(rows) - 1)):
                    return reject
            if len(rows) < len(names) and rows[-1]["code"] == "ok":
                return reject
            del self.sonuclar[uid]
            self.bekleyen.pop(uid, None)
            trace = self.izler.pop(uid, None)
            if trace:
                from .izler import kaydet
                text, tier, plan, started = trace
                kaydet(text, tier, plan, {"steps": rows, "dry_run": False, "istek_id": uid},
                       time.monotonic() - started, phase="receipt")
            return dict(status="idle", id=uid, ok=True, dry_run=True)

    def iste(self, req, *, istemci=False, trace=True):
        started = time.monotonic()
        result = self._iste(req, istemci=istemci)
        if trace and isinstance(req, dict) and req.get("op", "ask") == "ask":
            from .goose_loop import route
            from .izler import kaydet
            choice = route(req, result, details=True)
            selected = None if choice["route"] == "deny" else "T0"
            kaydet(req.get("text", ""), selected, result.get("plan", []),
                   dict(status=result.get("status"), dry_run=not self.gercek, suggested_tier=choice["tier"], istek_id=result.get("id")),
                   time.monotonic() - started, phase="execution" if self.gercek else "plan")
            if istemci and result.get("status") in ("done", "confirm"):
                from .izler import temiz
                with self.kilit:
                    if len(self.izler) >= 128:
                        self.izler.pop(next(iter(self.izler)))
                    self.izler[result["id"]] = (temiz(req.get("text", "")), selected,
                                               temiz(result.get("plan", [])), started)
        return result

    def _iste(self, req, *, istemci=False):
        with self.kilit:
            simdi = time.monotonic()
            self.bekleyen = {k: v for k, v in self.bekleyen.items() if v[0] > simdi}
            self.sonuclar = {k: v for k, v in self.sonuclar.items() if v[0] > simdi}
            if not isinstance(req, dict):
                return cevap("rejected", "JSON nesnesi gerekli.")
            op = req.get("op", "ask")
            if op == "health":
                return {
                    "ok": self.tahmin is not None,
                    "api_configured": api_config() is not None,
                    "status": "idle" if self.tahmin else "offline",
                    "dry_run": not self.gercek,
                }
            if self.tahmin is None:
                return cevap("offline", "Laya yüklenemedi.")
            if op == "poll" and set(req) == {"op"}:
                return {
                    "status": "idle",
                    "events": self.araclar.olaylar() if self.gercek else [],
                }
            if op == "ask":
                s = req.get("text")
                ctx = req.get("context", {})
                if (
                    set(req) - {"op", "text", "context", "source", "desktop", "model"}
                    or not valid_choice(req)
                    or req.get("model", "auto") not in ("auto", "t0")
                    or req.get("desktop", "ultra") not in DESKTOPS
                    or not isinstance(s, str)
                    or not s.strip()
                    or len(s) > 4000
                    or not s.isprintable()
                    or not isinstance(ctx, dict)
                    or len(ctx) > 1
                    or any(
                        k not in ("kapi", "uygulama", "yol") or not isinstance(v, str)
                        for k, v in ctx.items()
                    )
                    or req.get("source", "typed") not in ("typed", "heard")
                ):
                    return cevap("rejected", "Geçersiz metin veya bağlam.")
                if req.get("model") == "t0" and ambiguous_shutdown(s):
                    return cevap("rejected", "Belirsiz kapatma isteği; hedefi açıkça belirtin.")
                try:
                    r = karar(s, self.tahmin, ctx, gercek=self.gercek or istemci, yavas=self.yavas, istemci=istemci)
                except (RuntimeError, ValueError, KeyError, OSError, OverflowError):
                    return cevap("offline", "Karar üretilemedi, işlem yapılmadı.")
                r.update(id=secrets.token_hex(16), dry_run=not self.gercek)
                if guest_screen(req, r):
                    return cevap("rejected", "Konuk işlemi için ekran hattı gerekli.", r["id"])
                if istemci and r.get("tool") in ("kapi_baslat", "kapi_gec") and len(r.get("plan", [])) == 1:
                    r.update(status="done", needs_confirm=False)
                if r["status"] == "done":
                    return self.bitir(r)
                if (
                    self.gercek
                    and r["status"] == "confirm"
                    and any(p["tool"] in KAPALI for p in r["plan"])
                ):
                    return cevap(
                        "rejected",
                        "Bu plan gerçek modda kapalı bir araç içeriyor.",
                        r["id"],
                    )
                if r["status"] == "confirm":
                    r["message"] = (
                        "Çalıştırılsın mı? "
                        if self.gercek
                        else "Yalnız önizleme. Onaylıyor musun? "
                    ) + ozet(r["plan"])
                return self.sakla(s, r)
            uid = req.get("id")
            if not isinstance(uid, str) or uid not in self.bekleyen:
                return cevap(
                    "rejected",
                    "İstek yok, süresi doldu veya daha önce işlendi.",
                    uid if isinstance(uid, str) else None,
                )
            _, s, r = self.bekleyen[uid]
            if (
                op == "confirm"
                and r["status"] == "confirm"
                and set(req) == {"op", "id", "approve"}
                and type(req["approve"]) == bool
            ):
                del self.bekleyen[uid]
                if not req["approve"]:
                    self.sonuclar.pop(uid, None)
                    return cevap("rejected", "İptal edildi.", uid)
                return self.bitir(r, True)
            if (
                op == "choose"
                and r["status"] == "unsure"
                and set(req) == {"op", "id", "tool"}
            ):
                t = req["tool"]
                if t in [a["tool"] for a in r["alternatives"]]:
                    del self.bekleyen[uid]
                    if (
                        len(bol(s)) != 1
                        or not r.get("laya")
                        or r["laya"]["tool"] != t
                        or uyusmaz(t, s)
                        or not gecerli(t, a := cikar(t, s, 3))
                    ):
                        return cevap(
                            "rejected",
                            "Hedefi ve işlemi açıkça belirterek tekrar yaz.",
                            uid,
                        )
                    r.update(
                        tool=t,
                        args=a,
                        category=ARAC[t],
                        plan=[{"tool": t, "args": a}],
                        alternatives=[],
                        dangerous=t in ONAY,
                        needs_confirm=True,
                        status="confirm",
                    )
                    r["message"] = (
                        "Seçimi çalıştır? " if self.gercek else "Seçimi önizle? "
                    ) + ozet(r["plan"])
                    return self.sakla(s, r)
            return cevap("rejected", "Bu karar istekle eşleşmiyor.", uid)

    def sakla(self, s, r):
        if r["status"] in ("confirm", "unsure"):
            if len(self.bekleyen) >= 128:
                self.bekleyen.pop(next(iter(self.bekleyen)))
            self.bekleyen[r["id"]] = (time.monotonic() + self.ttl, s, copy.deepcopy(r))
        return r

    def bitir(self, r, onay=False):
        plan = r["plan"]
        if not plan or any(not gecerli(p["tool"], p["args"]) for p in plan):
            return cevap("rejected", "Geçersiz plan.", r["id"])
        koruma = YAZMA if self.gercek else ONAY
        if not onay and (len(plan) > 1 or any(p["tool"] in koruma for p in plan)):
            return cevap("rejected", "Onay gerekli.", r["id"])
        r.update(
            status="done",
            needs_confirm=False,
            message="Tamamlandı."
            if self.gercek
            else "Kuru deneme. Hiçbir araç çalıştırılmadı.",
        )
        if not self.gercek:
            r["result"] = "Önizleme · " + ozet(plan)
            return r
        if any(p["tool"] in KAPALI for p in plan):
            return cevap(
                "rejected",
                "Planda gerçek modda kapalı bir araç var. Hiçbir adım çalışmadı.",
                r["id"],
            )
        sonuc = []
        try:
            for p in plan:
                sonuc.append(self.araclar.calistir(p["tool"], p["args"]))
        except (
            OSError,
            ValueError,
            KeyError,
            TypeError,
            subprocess.SubprocessError,
            zipfile.BadZipFile,
            RuntimeError,
        ) as e:
            hata = str(e) if type(e) == ValueError else type(e).__name__
            r.update(
                status="rejected",
                message=f"{len(sonuc) + 1}. adım başarısız ({hata}). Önceki adımlar geri alınmadı.",
            )
        r["result"] = "\n".join(sonuc)[:3600] or None
        return r
