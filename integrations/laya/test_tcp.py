import concurrent.futures
import contextlib
import io
import json
import secrets
import socket
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import patch

from asistan.__main__ import main
from asistan.daemon import LIMIT, TcpSunucu, kodla
from asistan.oturum import Oturum
from asistan.tcp import adres, anahtar_oku


class TcpTest(unittest.TestCase):
    def setUp(self):
        self.token = secrets.token_hex(32)
        self.oturum = Oturum(lambda _: dict(tool="dosya_sil", confidence=.91))
        self.server = TcpSunucu(("127.0.0.1", 0), self.oturum, self.token.encode(), LIMIT)
        t = threading.Thread(target=self.server.serve_forever, args=(.01,))
        t.start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(t.join)
        self.addCleanup(self.server.shutdown)

    def baglan(self):
        return socket.create_connection(self.server.server_address, timeout=3)

    def oku(self, req):
        with self.baglan() as s, s.makefile("rb") as f:
            s.sendall(req if isinstance(req, bytes) else kodla(req))
            return [json.loads(line) for line in f]

    def test_kimlik(self):
        for req in ({"op": "health"}, {"token": 4}, {"token": self.token[:-1] + "!"},
                    {"token": "Türkçe"}, {"text": "a.pdf sil"}):
            self.assertEqual(self.oku(req), [{"status": "rejected", "error": "unauthorized"}])
        self.assertFalse(self.oturum.bekleyen)
        self.assertTrue(self.oku(dict(op="health", token=self.token))[0]["ok"])
        self.assertEqual(self.oku({"op": "health"})[0]["error"], "unauthorized")

    def test_boyut(self):
        line = kodla(dict(op="health", token=self.token))
        self.assertTrue(self.oku(line.rjust(LIMIT))[0]["ok"])
        for line in (line.rjust(LIMIT + 1), b"x" * (LIMIT + 1), b"{\n", b"\xff\n"):
            self.assertEqual(self.oku(line)[0]["error"], "invalid_request")

    def test_ayri_baglantida_onay(self):
        durum, kart = self.oku(dict(text="taslak.pdf dosyasını sil", token=self.token))
        self.assertEqual(durum, {"status": "thinking"})
        self.assertEqual(kart["status"], "confirm")
        req = dict(op="confirm", id=kart["id"], approve=True, token=self.token)
        self.assertEqual(self.oku(dict(req, dry_run=False))[0]["status"], "rejected")
        r = self.oku(req)[0]
        self.assertTrue(r["dry_run"])
        self.assertEqual(r["status"], "done")
        self.assertEqual(self.oku(req)[0]["status"], "rejected")
        self.assertFalse(self.oturum.gercek)

    def test_es_zamanli(self):
        def sor(i):
            return self.oku(dict(text=f"test{i}.pdf dosyasını sil", token=self.token))[1]
        with self.baglan(), concurrent.futures.ThreadPoolExecutor(8) as pool:
            kartlar = list(pool.map(sor, range(8)))
        self.assertEqual(len({r["id"] for r in kartlar}), 8)
        self.assertTrue(all(r["status"] == "confirm" for r in kartlar))

    def test_hiz_siniri(self):
        self.server.dakika_siniri = 2
        for _ in range(2):
            self.assertEqual(self.oku({})[0]["error"], "unauthorized")
        with self.baglan() as s:
            self.assertEqual(s.recv(1), b"")
        with patch("asistan.tcp.time.monotonic", return_value=self.server.zamanlar[-1] + 61):
            self.assertEqual(self.oku({})[0]["error"], "unauthorized")

    def test_token_dosyasi(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "token"
            p.write_text(self.token + "\n")
            p.chmod(0o644)
            with self.assertRaises(ValueError):
                anahtar_oku(p)
            p.chmod(0o600)
            self.assertEqual(anahtar_oku(p), self.token.encode())
            link = p.with_name("link")
            link.symlink_to(p)
            with self.assertRaises(OSError):
                anahtar_oku(link)
            p.write_text("")
            with self.assertRaises(ValueError):
                anahtar_oku(p)

    def test_yalniz_belirli_ip_ve_kuru_kip(self):
        self.assertEqual(adres("[::1]:7000"), ("::1", 7000))
        for deger in ("0.0.0.0:7000", "[::]:123", ":3", "*:4", "localhost:123",
                      "127.0.0.1:0", "127.0.0.1:65536"):
            with self.assertRaises(ValueError):
                adres(deger)
        with self.assertRaises(ValueError):
            TcpSunucu(("127.0.0.1", 0), Oturum(None, True), self.token.encode(), LIMIT)
        for ek in ([], ["--token-file", "yok", "--calistir"]):
            with patch("sys.argv", ["asistan", "--daemon", "--tcp", "127.0.0.1:7000", *ek]), \
                    contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
                main()
