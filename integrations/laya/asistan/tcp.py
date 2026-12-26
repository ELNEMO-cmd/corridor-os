"""Güvenilir ağ için, bağlantı başına bir kimlik doğrulamalı kuru deneme."""

import hmac
import ipaddress
import json
import os
import socket
import socketserver
import stat
import threading
import time
from collections import deque


def tek_ip(host):
    ip = ipaddress.ip_address(host)
    if ip.is_unspecified or ip.is_multicast or getattr(ip, "ipv4_mapped", None):
        raise ValueError("Tek bir yerel IP gerekli.")
    return ip


def adres(deger):
    host, _, port = deger.rpartition(":")
    if host.startswith("[") and host.endswith("]"):
        host = host[1:-1]
    elif ":" in host:
        raise ValueError("IPv6 adresini köşeli ayraç içine alın.")
    ip = tek_ip(host)
    if not port.isdecimal() or not 1 <= int(port) <= 65535:
        raise ValueError("Geçersiz port.")
    return str(ip), int(port)


def anahtar_oku(path):
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as f:
        st = os.fstat(fd)
        if (not stat.S_ISREG(st.st_mode) or st.st_uid != os.getuid()
                or stat.S_IMODE(st.st_mode) != 0o600):
            raise ValueError("Token dosyası kullanıcıya ait ve 0600 olmalı.")
        token = f.read(258).removesuffix(b"\n")
    if not 32 <= len(token) <= 256 or not all(33 <= c <= 126 for c in token):
        raise ValueError("Geçersiz token biçimi.")
    return token


class TcpHat(socketserver.BaseRequestHandler):
    def satir(self, timeout=5):
        # Yavaş, kesintisiz veri de bir iş parçacığını süresiz tutamasın.
        son = time.monotonic() + timeout
        veri = bytearray()
        while len(veri) <= self.server.limit:
            kalan = son - time.monotonic()
            if kalan <= 0:
                raise TimeoutError
            self.request.settimeout(kalan)
            parca = self.request.recv(self.server.limit + 1 - len(veri))
            if not parca:
                break
            veri.extend(parca)
            if b"\n" in parca:
                if len(veri) <= self.server.limit and veri.endswith(b"\n"):
                    return veri.decode()
                break
        raise ValueError

    def gonder(self, yanit):
        if not hasattr(self, "_send_lock"):
            self._send_lock = threading.Lock()
        with self._send_lock:
            self._gonder(yanit)

    def _gonder(self, yanit):
        self.request.settimeout(5)
        self.request.sendall((json.dumps(yanit, ensure_ascii=False, allow_nan=False)
                              + "\n").encode())

    def handle(self):
        try:
            try:
                req = json.loads(self.satir())
            except (ValueError, RecursionError):
                self.gonder({"status": "rejected", "error": "invalid_request"})
                return
            token = req.pop("token", None) if isinstance(req, dict) else None
            if (not isinstance(token, str) or not token.isascii()
                    or not hmac.compare_digest(token.encode("ascii"), self.server.token)):
                self.gonder({"status": "rejected", "error": "unauthorized"})
                return
            if req.get("op") == "partial":
                from .goose_loop import route
                decision = route(req, details=True, partial=True)
                return self.gonder(dict(status="partial", dry_run=True, routing=decision))
            if req.get("op") == "audio":
                if self.server.ses is None:
                    return self.gonder(dict(status="rejected", error="audio_disabled"))
                return self.server.ses.baslat(self, req)
            if req.get("op", "ask") == "ask":
                self.gonder({"status": "thinking"})
                if req.pop("agent", None) is True and self.server.goose:
                    from .goose_loop import handle
                    hands = req.pop("hands", None)
                    if hands is not None and (type(hands) is not int or hands != 2):
                        return self.gonder(dict(status="rejected", error="invalid_request"))
                    return self.gonder(handle(self, req, hands=hands == 2))
            self.gonder(self.server.oturum.istemci_plani(req))
        except (OSError, UnicodeError):
            return


class TcpSunucu(socketserver.ThreadingTCPServer):
    daemon_threads = True
    allow_reuse_address = True
    request_queue_size = 16
    dakika_siniri = 60

    def __init__(self, hedef, oturum, token, limit, ses=None, goose=False):
        self.goose = goose
        self.ses = ses
        if oturum.gercek:
            raise ValueError("TCP yalnız kuru denemeye açıktır.")
        ip = tek_ip(hedef[0])
        self.address_family = socket.AF_INET6 if ip.version == 6 else socket.AF_INET
        self.oturum, self.token, self.limit = oturum, token, limit
        self.kapasite = threading.BoundedSemaphore(12)
        self.zamanlar = deque()
        super().__init__(hedef, TcpHat)

    def verify_request(self, request, client_address):
        # Tek kabul döngüsü, kimliksiz denemeler dahil tüm bağlantılar.
        simdi = time.monotonic()
        while self.zamanlar and self.zamanlar[0] <= simdi - 60:
            self.zamanlar.popleft()
        if len(self.zamanlar) >= self.dakika_siniri:
            return False
        self.zamanlar.append(simdi)
        return self.kapasite.acquire(blocking=False)

    def process_request_thread(self, request, client_address):
        try:
            super().process_request_thread(request, client_address)
        finally:
            self.kapasite.release()
