import json
import os
import socket
import socketserver
import stat
import struct
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from .oturum import cevap
from .tcp import TcpSunucu

LIMIT = 8192


def kodla(r):
    return (json.dumps(r, ensure_ascii=False, allow_nan=False) + "\n").encode()


class Hat(socketserver.StreamRequestHandler):
    def handle(self):
        uid = struct.unpack(
            "3i", self.request.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, 12)
        )[1]
        if uid != os.getuid():
            return
        self.request.settimeout(30)
        while True:
            try:
                line = self.rfile.readline(LIMIT + 1)
                if not line:
                    return
                if len(line) > LIMIT or not line.endswith(b"\n"):
                    self.wfile.write(kodla(cevap("rejected", "Geçersiz satır boyu.")))
                    return
                try:
                    req = json.loads(line.decode())
                except (ValueError, RecursionError):
                    req = None
                if isinstance(req, dict) and req.get("op", "ask") == "ask":
                    self.wfile.write(kodla({"status": "thinking"}))
                self.wfile.write(kodla(self.server.oturum.iste(req)))
            except (OSError, TimeoutError):
                return


class Sunucu(socketserver.ThreadingUnixStreamServer):
    daemon_threads = True

    def __init__(self, path, oturum):
        path = Path(path).absolute()
        path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        st = path.parent.lstat()
        if (
            st.st_uid != os.getuid()
            or not stat.S_ISDIR(st.st_mode)
            or st.st_mode & 0o077
        ):
            raise ValueError(
                "Soketin üst dizini yalnız kullanıcıya ait ve 0700 olmalı."
            )
        self.oturum = oturum
        super().__init__(str(path), Hat)
        os.chmod(path, 0o600)
        self.inode = path.stat().st_ino

    def server_close(self):
        super().server_close()
        p = Path(self.server_address)
        if hasattr(self, "inode") and p.is_socket() and p.lstat().st_ino == self.inode:
            p.unlink()


class Kopru(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def yanit(self, r):
        data = kodla(r)
        self.send_response(200)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        if self.path != "/health":
            return self.send_error(404)
        self.yanit(self.server.oturum.iste({"op": "health"}))

    def do_POST(self):
        if self.path not in ("/ask", "/confirm", "/choose"):
            return self.send_error(404)
        if (
            self.headers.get_content_type() != "application/json"
            or self.headers.get("Origin")
            or self.headers.get("Host") != f"127.0.0.1:{self.server.server_port}"
        ):
            return self.send_error(403)
        try:
            n = int(self.headers.get("Content-Length", "0"))
            if not 0 < n <= LIMIT:
                raise ValueError()
            d = json.loads(self.rfile.read(n).decode())
            if not isinstance(d, dict):
                return self.send_error(400)
        except (ValueError, RecursionError):
            return self.send_error(400)
        r = self.server.oturum.iste(dict(d, op=self.path[1:]))
        self.yanit(r)


def http(oturum, port):
    if oturum.gercek:
        raise ValueError("HTTP yalnız kuru denemeye açıktır.")
    h = ThreadingHTTPServer(("127.0.0.1", port), Kopru)
    h.oturum = oturum
    threading.Thread(target=h.serve_forever, daemon=True).start()
    return h


def varsayilan():
    return (
        Path(os.getenv("XDG_RUNTIME_DIR", Path.home() / ".local/run"))
        / "laya-asistan/ajan.sock"
    )


def sun(oturum, path, port, tcp=None, ses=None, goose=False):
    with Sunucu(path, oturum) as srv:
        h = http(oturum, port) if port else None
        t = None
        try:
            if tcp:
                hedef, token = tcp
                t = TcpSunucu(hedef, oturum, token, LIMIT, ses, goose)
                threading.Thread(target=t.serve_forever, daemon=True).start()
            srv.serve_forever()
        except KeyboardInterrupt:
            pass
        finally:
            if t:
                t.shutdown()
                t.server_close()
            if h:
                h.shutdown()
                h.server_close()
