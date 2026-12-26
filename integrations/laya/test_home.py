"""Gerçek TCP, sahte model ve laptop. Ağ yalnız loopback."""
import json
import os
from pathlib import Path
import secrets
import socket
import sys
import tempfile
import threading
import unittest
from unittest.mock import Mock, patch

from asistan.oturum import Oturum
from asistan.tcp import TcpSunucu

LIB = Path(os.getenv("PANEL_LIB", str(Path(__file__).resolve().parents[2] / "image/mkosi.extra/usr/lib/corridor")))


class Home(unittest.TestCase):
    def setUp(self):
        self.araclar = Mock()
        self.o = Oturum(lambda s: dict(tool="saat_tarih", confidence=.51), araclar=self.araclar)

    def tearDown(self):
        self.araclar.calistir.assert_not_called()

    def test_typed_heard_and_chain(self):
        cases = {
            "tarayıcı aç": ("uygulama_ac", {"uygulama": "brave"}),
            "Tarayıcıyı kapat!": ("pencere_kapat", {"uygulama": "brave"}),
            "Terminali aç.": ("uygulama_ac", {"uygulama": "alacritty"}),
            "Brave'i öne getir": ("pencere_odakla", {"uygulama": "brave"}),
            "YouTube aç": ("site_ac", {"adres": "www.youtube.com"}),
            "Gmail’i aç": ("site_ac", {"adres": "mail.google.com"}),
            "github.com'a git": ("site_ac", {"adres": "github.com"}),
            "https://github.com/Test aç": ("site_ac", {"adres": "https://github.com/Test"}),
            "internette Türk kahvesi ara": ("web_ara", {"sorgu": "Türk kahvesi"}),
            "Sesi kıs.": ("ses_degistir", {"yon": "azalt"}),
            "sesi aç": ("ses_kapat_ac", {"sessiz": False}),
            "sessize al": ("ses_kapat_ac", {"sessiz": True}),
            "sesi yüzde 40 yap": ("ses_seviyesi_ayarla", {"yuzde": 40}),
            "ses seviyesi kaç": ("ses_durum", {}),
            "masaüstü 3'e geç": ("calisma_alani_gec", {"alan": 3}),
            "sonraki pencereye geç": ("pencere_degistir", {"yon": "ileri"}),
            "Windows'u durdur": ("kapi_durdur", {"kapi": "windows"}),
            "Zorin'e geç": ("kapi_gec", {"kapi": "zorin"}),
            "Zorin kapısını başlat": ("kapi_baslat", {"kapi": "zorin"}),
            "Windows'u yeniden başlat": ("kapi_yeniden_baslat", {"kapi": "windows"}),
            "Zorin açık mı": ("kapi_durum", {"kapi": "zorin"}),
            "Sistem özeti": ("sistem_ozet", {}),
            "Ağ durumu": ("ag_durum", {}),
            "Pil durumu": ("pil_bilgi", {}),
            "saat kaç?": ("saat_tarih", {}),
            '"Çığ ŞÖĞÜ" panoya kopyala': ("pano_yaz", {"metin": "Çığ ŞÖĞÜ"}),
            "panoya Merhaba dünya yaz": ("pano_yaz", {"metin": "Merhaba dünya"}),
            "tam ekrandan çık": ("pencere_tam_ekran", {"etkin": False}),
            "pencereyi tam ekran yap": ("pencere_tam_ekran", {"etkin": True}),
            "panoyu oku": ("pano_oku", {}),
            "geri al": ("geri_al", {}),
        }
        for text, (tool, args) in cases.items():
            for source in ("typed", "heard"):
                with self.subTest(text=text, source=source):
                    card = self.o.istemci_plani(dict(text=text, source=source))
                    self.assertEqual(card["plan"], [dict(tool=tool, args=args)])
                    self.assertTrue(card["dry_run"])
                    self.assertEqual(card["exec"], "client")
        r = self.o.istemci_plani(dict(text="tarayıcıyı aç sonra sesi kıs sonra saat kaç"))
        self.assertEqual([p["tool"] for p in r["plan"]], ["uygulama_ac", "ses_degistir", "saat_tarih"])

    def test_rejections(self):
        for text in ("youtube müzik çal", "sesi 101 yap", "gmail aç sonra şarkı oynat",
                     "a; b; c; d", "ssh ile bağlan", "paket kur", "Zorin'i kapatma"):
            self.assertNotIn("exec", self.o.istemci_plani(dict(text=text)))
        self.assertNotIn("exec", self.o.iste(dict(text="Saat kaç?")))
        self.assertNotIn("exec", self.o.istemci_plani(dict(text="Saat kaç?", execute=True)))
        with self.assertRaises(ValueError):
            Oturum(Mock(), True).istemci_plani(dict(text="Saat kaç?"))

    def test_one_use_expiry_order(self):
        card = self.o.istemci_plani(dict(text="saat kaç sonra sesi kıs"))
        row = dict(tool="saat_tarih", code="ok")
        req = dict(op="tool_result", id=card["id"])
        for bad in ([], [row], [dict(row, code="unknown")], [dict(row, code="failed"), row],
                    [dict(row, code="failed", message="sır")], [row, row]):
            self.assertEqual(self.o.istemci_plani(dict(req, steps=bad))["status"], "rejected")
        req.update(steps=[dict(row, code="failed")])
        self.assertTrue(self.o.istemci_plani(req)["ok"])
        self.assertEqual(self.o.istemci_plani(req)["status"], "rejected")
        self.assertEqual(self.o.istemci_plani(dict(op="confirm", id=card["id"], approve=True))["status"],
                         "rejected")
        self.o.ttl = 0
        req["id"] = self.o.istemci_plani(dict(text="saat kaç"))["id"]
        self.assertEqual(self.o.istemci_plani(req)["status"], "rejected")

    @unittest.skipUnless((LIB / "home_tools.py").is_file(), "PANEL_LIB gerekli")
    def test_roundtrip(self):
        with patch.object(sys, "path", [str(LIB), *sys.path]):
            import home_assistant
            import home_tools
        with tempfile.TemporaryDirectory() as d:
            token = Path(d) / "token"
            token.touch(mode=0o600)
            token.write_text(secrets.token_hex(32))
            with TcpSunucu(("127.0.0.1", 0), self.o, token.read_bytes(), 8192) as server:
                thread = threading.Thread(target=server.serve_forever, args=(.01,))
                thread.start()
                try:
                    ep = home_assistant.Endpoint(*server.server_address, token, execute=True)
                    def call(op, **payload):
                        return home_assistant.request(ep, "/" + op, payload, 3)
                    card = call("ask", text="YouTube aç sonra sesi kıs")
                    with patch.object(home_tools, "run_tool", return_value=dict(
                            ok=True, code="ok", message="SIR")) as laptop:
                        local, rows = home_assistant.execute_plan(card, threading.Event())
                    self.assertEqual(local["status"], "done")
                    self.assertEqual([r.args[0] for r in laptop.call_args_list], ["site_ac", "ses_degistir"])
                    self.assertNotIn("SIR", json.dumps(rows))
                    self.assertTrue(call("tool_result", id=card["id"], steps=rows)["ok"])
                    self.assertNotIn(card["id"], self.o.bekleyen)
                    with socket.create_connection(server.server_address, 2) as sock:
                        sock.sendall(b'{"op":"tool_result"}\n')
                        self.assertEqual(json.loads(sock.recv(1024))["error"], "unauthorized")
                finally:
                    server.shutdown()
                    thread.join()


if __name__ == "__main__":
    unittest.main()
