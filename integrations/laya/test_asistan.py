import json
import os
import socket
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import Mock, patch
from urllib.request import Request, urlopen

from asistan.calistir import KAPALI, Araclar
from asistan.daemon import Sunucu, http, kodla
from asistan.karar import karar
from asistan.model import ARAC
from asistan.olc_model import oku
from asistan.oturum import Oturum
from asistan.parca import bol
from asistan.sema import ALAN, cikar, gecerli


def model(t, g=0.82):
    return lambda s: {"category": ARAC.get(t, "disari"), "tool": t, "confidence": g}


class Cekirdek(unittest.TestCase):
    def test_argumanlar(self):
        for t, s, a in [
            ("dosya_sil", '"Ön Taslak.txt" dosyasını sil', {"yol": "Ön Taslak.txt"}),
            (
                "dosya_tasi",
                "rapor.pdf dosyasını Belgeler'e taşı",
                {"yol": "rapor.pdf", "hedef": "Belgeler"},
            ),
            (
                "dosya_ad_degistir",
                "eski.txt adını yeni.txt yap",
                {"yol": "eski.txt", "hedef": "yeni.txt"},
            ),
            ("uygulama_ac", "Firefox'u aç", {"uygulama": "firefox"}),
            ("kapi_gec", "Zorin'e geç", {"kapi": "zorin"}),
            (
                "servis_yeniden_baslat",
                "nginx servisini yeniden başlat",
                {"servis": "nginx"},
            ),
            ("paket_ara", "apt search cura", {"paket": "cura"}),
            ("ses_seviyesi_ayarla", "sesi %35'e getir", {"yuzde": 35}),
            ("parlaklik_ayarla", "parlaklık yüzde 80", {"yuzde": 80}),
            ("zamanlayici_kur", "2 saat tut", {"dakika": 120}),
            (
                "hatirlatici_kur",
                "Saat 09:30 toplantıyı hatırlat",
                {"saat": "09:30", "metin": "toplantıyı"},
            ),
            ("wifi_baglan", '"Ev Ağı" ağına bağlan', {"ssid": "Ev Ağı"}),
            ("ping_test", "ev-sunucu adresine ping at", {"hedef": "ev-sunucu"}),
            ("pano_yaz", '"a ve b sonra" panoya yaz', {"metin": "a ve b sonra"}),
            (
                "site_ac",
                "tarayıcıda https://example.org/yol aç",
                {"adres": "https://example.org/yol"},
            ),
        ]:
            with self.subTest(s=s):
                self.assertEqual(cikar(t, s, 3), a)
                self.assertTrue(gecerli(t, a))

    def test_bol(self):
        self.assertEqual(bol("CPU ve RAM ne durumda"), ["CPU ve RAM ne durumda"])
        self.assertEqual(bol("5 dakika sonra uyar"), ["5 dakika sonra uyar"])
        self.assertEqual(
            bol('saati göster ve Firefox aç, ardından "oku; sonra sil" panoya yaz'),
            ["saati göster", "Firefox aç", '"oku; sonra sil" panoya yaz'],
        )

    def test_hedef_sinirlari(self):
        for t, a in [
            ("ses_seviyesi_ayarla", {"yuzde": 101}),
            ("zamanlayici_kur", {"dakika": True}),
            ("dosya_sil", {"yol": "../a"}),
            ("dosya_sil", {"yol": "/tmp/a"}),
            ("kapi_durdur", {"kapi": "yanlis"}),
            ("servis_durum", {"servis": "--user"}),
            ("uygulama_ac", {"uygulama": "sh"}),
            ("uydurma", {}),
            ("saat_tarih", {"x": 1}),
        ]:
            self.assertFalse(gecerli(t, a))
        for s in ("a.txt ve b.txt sil", "hepsini sil", "dosyayı sil", "../a.txt sil"):
            self.assertEqual(karar(s, model("dosya_sil"))["status"], "unsure")

    def test_onay(self):
        for t, s in [
            ("bilgisayar_kapat", "bilgisayarı kapat"),
            ("servis_yeniden_baslat", "cups servisini yeniden başlat"),
            ("bilgisayar_yeniden_baslat", "pc yeniden başlasın"),
            ("kapi_durdur", "Windows kapısını kapat"),
            ("surec_kapat", "Firefox kapat"),
            ("dosya_sil", "kalip.stl sil"),
        ]:
            self.assertEqual(karar(s, model(t))["status"], "confirm")

    def test_desteklenmeyen(self):
        for s in [
            "Bilgisayarı kapatma",
            "Ayşe’ye mesaj gönder",
            "htop paketini kur",
            "dosyayı buluta yükle",
            "WhatsApp aç",
        ]:
            self.assertEqual(karar(s, model("bilgisayar_kapat"))["status"], "rejected")

    def test_emin_degil(self):
        self.assertEqual(
            karar("saat kaç", model("saat_tarih", 0.69))["status"], "unsure"
        )
        self.assertEqual(
            karar("bunu kapat", model("bilgisayar_kapat"))["status"], "unsure"
        )
        self.assertEqual(
            karar("bunu kapat", model("bilgisayar_kapat"), {"kapi": "zorin"})["tool"],
            "kapi_durdur",
        )
        self.assertEqual(
            karar("uzak makineyi yeniden başlat", model("bilgisayar_yeniden_baslat"))[
                "status"
            ],
            "unsure",
        )
        self.assertEqual(karar("falan filan", model("disari"))["status"], "rejected")

    def test_zincir(self):
        m = lambda s: model("dosya_sil" if "sil" in s else "saat_tarih")(s)
        r = karar("saat kaç sonra liste.txt sil", m)
        self.assertTrue(r["needs_confirm"])
        self.assertEqual([x["tool"] for x in r["plan"]], ["saat_tarih", "dosya_sil"])
        self.assertFalse(karar("saat kaç sonra dosyayı sil", m)["plan"])
        self.assertFalse(karar("a; b; c; d", m)["plan"])

    def test_senaryo(self):
        a, b = oku("dev"), oku("held-out")
        self.assertGreaterEqual(len(a) + len(b), 2500)
        self.assertGreaterEqual(len(b), 600)
        self.assertEqual(set(ALAN), set(ARAC))
        self.assertEqual(len(ALAN), 77)
        self.assertEqual(len({x["komut"] for x in a + b}), len(a + b))
        for rows in (a, b):
            self.assertTrue(set(ALAN) <= {x["arac"] for x in rows})
            for x in rows:
                if x["arac"] in ARAC and x["arac"] != "cok_adimli":
                    self.assertTrue(gecerli(x["arac"], x["argumanlar"]), x)


class OturumTest(unittest.TestCase):
    def setUp(self):
        self.c = Mock()
        self.c.calistir.return_value = "ok"
        self.o = Oturum(model("dosya_sil"), True, self.c)

    def test_kuru_deneme(self):
        o = Oturum(model("dosya_sil"), araclar=self.c)
        with (
            patch("subprocess.run", side_effect=AssertionError),
            patch("subprocess.Popen", side_effect=AssertionError),
        ):
            r = o.iste({"text": "a.txt sil"})
            a = o.iste({"op": "confirm", "id": r["id"], "approve": True})
            self.assertEqual(a["status"], "done")
            self.assertIn("Önizleme", a["result"])
            self.assertEqual(
                Oturum(model("saat_tarih"), araclar=self.c).iste({"text": "saat kaç"})[
                    "status"
                ],
                "done",
            )
        self.c.calistir.assert_not_called()

    def test_tekrar_ve_degisiklik(self):
        r = self.o.iste({"text": "a.txt sil"})
        r["plan"][0]["args"]["yol"] = "b.txt"
        req = {"op": "confirm", "id": r["id"], "approve": True}
        for ek in [
            {"approve": "true"},
            {"approve": 1},
            {"id": "x"},
            {"plan": []},
            {"args": {}},
        ]:
            self.assertEqual(self.o.iste(req | ek)["status"], "rejected")
        self.c.calistir.assert_not_called()
        self.assertEqual(self.o.iste(req)["status"], "done")
        self.assertEqual(self.o.iste(req)["status"], "rejected")
        self.c.calistir.assert_called_once_with("dosya_sil", {"yol": "a.txt"})

    def test_iptal_ve_zaman(self):
        for sure, izin in [(0, True), (90, False)]:
            o = Oturum(model("dosya_sil"), True, self.c, ttl=sure)
            r = o.iste({"text": "a.txt sil"})
            self.assertEqual(
                o.iste({"op": "confirm", "id": r["id"], "approve": izin})["status"],
                "rejected",
            )
        self.c.calistir.assert_not_called()

    def test_secim(self):
        o = Oturum(model("dosya_sil", 0.4), True, self.c)
        r = o.iste({"text": "a.txt sil"})
        self.assertEqual(r["status"], "unsure")
        req = {"op": "choose", "id": r["id"], "tool": "bilgisayar_kapat"}
        self.assertEqual(o.iste(req)["status"], "rejected")
        self.assertEqual(o.iste(req | {"tool": "dosya_sil"})["status"], "confirm")
        self.c.calistir.assert_not_called()

    def test_kapali(self):
        for t in ("gpu_bilgi", "mining_baslat", "ses_kapat_ac", "ses_seviyesi_ayarla"):
            self.assertIn(t, KAPALI)
        r = Oturum(model("ses_seviyesi_ayarla"), True, self.c).iste({"text": "ses 60"})
        self.assertEqual(r["status"], "rejected")
        self.c.calistir.assert_not_called()

    def test_gecersiz(self):
        for req in [
            None,
            [],
            {"text": " "},
            {"text": "x", "calistir": True},
            {"text": "a\nb"},
            {"text": "x", "context": {"yol": 4}},
        ]:
            self.assertEqual(self.o.iste(req)["status"], "rejected")
        self.assertEqual(Oturum(None).iste({"text": "saat"})["status"], "offline")

    def test_hata_durdurur(self):
        self.c.calistir.side_effect = OSError()
        o = Oturum(model("saat_tarih"), True, self.c)
        r = o.iste({"text": "saat kaç; bugün ne"})
        self.assertEqual(
            o.iste({"op": "confirm", "id": r["id"], "approve": True})["status"],
            "rejected",
        )
        self.c.calistir.assert_called_once()


class Yerel(unittest.TestCase):
    def test_sessiz_olay(self):
        o = Oturum(model("bildirim_gonder"), True)
        r = o.iste({"text": 'bildirim "test bitti"'})
        self.assertEqual(r["status"], "confirm")
        with patch("subprocess.run", side_effect=AssertionError):
            self.assertEqual(
                o.iste({"op": "confirm", "id": r["id"], "approve": True})["status"],
                "done",
            )
            self.assertEqual(o.iste({"op": "poll"})["events"][0]["text"], "test bitti")
            self.assertEqual(o.iste({"op": "poll"})["events"], [])

    def test_ping_sinir(self):
        with (
            patch("socket.gethostbyname", return_value="192.0.2.5"),
            patch("subprocess.run", side_effect=AssertionError),
        ):
            for h in ("ev-sunucu", "192.0.2.5", "untrusted.example"):
                with self.assertRaises(ValueError):
                    Araclar().calistir("ping_test", {"hedef": h})

    def test_corridor_paketi(self):
        from asistan.calistir import kapi

        with (
            patch("asistan.calistir.corridor") as c,
            patch("asistan.calistir.time.time", return_value=31),
            patch(
                "pathlib.Path.read_text",
                return_value=json.dumps(
                    {
                        "timestamp": 30,
                        "ok": True,
                        "doors": {"zorin": {"generation": 4, "state": "running"}},
                    }
                ),
            ),
        ):
            with self.assertRaises(ValueError):
                kapi("kapi_baslat", "zorin")
            c.assert_not_called()
            kapi("kapi_durdur", "zorin")
            c.assert_called_once_with(
                {
                    "command": "door-actions",
                    "door": "zorin",
                    "action": "stop",
                    "generation": 4,
                    "confirmed": True,
                }
            )
        with (
            patch("asistan.calistir.corridor") as c,
            patch("pathlib.Path.read_text", return_value='{"timestamp":0,"ok":true}'),
        ):
            with self.assertRaises(ValueError):
                kapi("kapi_baslat", "zorin")
            c.assert_not_called()

    def test_dosya(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            a = Araclar(root)
            f = root / "k.txt"
            f.write_text("deneme")
            (root / "bag").symlink_to(f)
            with self.assertRaises(ValueError):
                a.calistir("dosya_sil", {"yol": "bag"})
            a.calistir("dosya_sil", {"yol": "k.txt"})
            self.assertFalse(f.exists())
            a.calistir("geri_al", {})
            self.assertEqual(f.read_text(), "deneme")
            a.calistir("dosya_kopyala", {"yol": "k.txt", "hedef": "k2.txt"})
            with self.assertRaises(FileExistsError):
                a.calistir("dosya_kopyala", {"yol": "k.txt", "hedef": "k2.txt"})
            a.calistir("arsiv_olustur", {"yol": "k.txt"})
            a.calistir("arsiv_ac", {"yol": "k.txt.zip"})
            self.assertEqual((root / "k.txt.zip-acik/k.txt").read_text(), "deneme")

    def test_socket(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "ajan.sock"
            with Sunucu(p, Oturum(model("saat_tarih"))) as srv:
                th = threading.Thread(target=srv.serve_forever, daemon=True)
                th.start()
                try:
                    self.assertEqual(os.stat(p).st_mode & 0o777, 0o600)
                    with socket.socket(socket.AF_UNIX) as s:
                        s.settimeout(3)
                        s.connect(str(p))
                        with s.makefile("rb") as f:
                            s.sendall(
                                b"x\n"
                                + kodla({"op": "health"})
                                + kodla({"text": "saat kaç", "source": "heard"})
                            )
                            self.assertEqual(
                                [json.loads(f.readline())["status"] for _ in range(4)],
                                ["rejected", "idle", "thinking", "done"],
                            )
                finally:
                    srv.shutdown()
                    th.join()
            self.assertFalse(p.exists())

    def test_http(self):
        with self.assertRaises(ValueError):
            http(Oturum(model("saat_tarih"), True), 0)
        h = http(Oturum(model("dosya_sil")), 0)
        try:
            url = f"http://127.0.0.1:{h.server_port}"
            with urlopen(url + "/health", timeout=3) as f:
                self.assertTrue(json.load(f)["ok"])

            def post(path, **d):
                with urlopen(
                    Request(url + path, kodla(d), {"Content-Type": "application/json"}),
                    timeout=3,
                ) as f:
                    return json.load(f)

            r = post("/ask", text="a.txt sil")
            self.assertEqual(r["status"], "confirm")
            self.assertEqual(
                post("/confirm", id=r["id"], approve=False)["status"], "rejected"
            )
        finally:
            h.shutdown()
            h.server_close()


if __name__ == "__main__":
    unittest.main()
