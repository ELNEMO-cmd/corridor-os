import json
import os
import subprocess as sp
import tarfile
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import yedek as y


class Backup(unittest.TestCase):
    def setUp(self):
        t = tempfile.TemporaryDirectory(); self.addCleanup(t.cleanup); self.t = Path(t.name)
        self.local, self.far = self.t / "ev", self.t / "sunucu"; self.far.mkdir()
        self.repo = self.local / "depo"; self.repo.mkdir(parents=True)
        for k, v in dict(HOME=self.local, LOCAL=self.local, REPOS=["depo"], FILES=[(self.local / "ayar", ["*"])], KEYS=[self.t / "anahtar"], STATE=self.t / "durum.json").items(): self.enterContext(patch.object(y, k, v))
        (self.t / "anahtar").write_text("cok-gizli-anahtar-123"); (self.local / "ayar").mkdir(); (self.local / "ayar/a.toml").write_text("renk = 1"); (self.local / "ayar/x.key").write_text("alinmaz")
        self.git("init", "-qb", "ana"); self.save("a.txt", "bir"); self.git("branch", "yan"); self.save("a.txt", "iki")

    def git(self, *a, at=None): return sp.run(["git", "-C", str(at or self.repo), "-c", "user.name=t", "-c", "user.email=t@t", *a], check=True, capture_output=True, text=True).stdout

    def save(self, name, words): (self.repo / name).write_text(words); self.git("add", "-A"); self.git("commit", "-qm", words[:20])

    def talk(self, script, seconds=9): return sp.run(["bash", "-s"], input=script, capture_output=True, text=True, env={**os.environ, "HOME": str(self.far)}).stdout.strip()

    def ship(self, talk=None):
        digest, _ = y.build(self.t / "y.tgz")
        with patch.object(y, "PIECE", 700): return y.send(self.t / "y.tgz", digest, talk or self.talk)

    def test_there_and_back(self):
        (self.repo / "a.txt").write_text("kaydedilmedi")
        name = self.ship(); kept = list((self.far / "corridor-yedek").glob("*.tar.gz")); self.assertEqual([p.name for p in kept], [name + ".tar.gz"])
        with tarfile.open(kept[0]) as tar: tar.extractall(self.t / "geri", filter="data")
        self.git("clone", "-q", str(self.t / "geri/depolar/depo.bundle"), str(self.t / "yeni"), at=self.t)
        self.assertEqual((self.t / "yeni/a.txt").read_text(), "iki"); self.assertIn("origin/yan", self.git("branch", "-r", at=self.t / "yeni"))
        self.git("apply", str(self.t / "geri/depolar/depo.diff"), at=self.t / "yeni"); self.assertEqual((self.t / "yeni/a.txt").read_text(), "kaydedilmedi")
        self.assertEqual((self.t / "geri/ev/ayar/a.toml").read_text(), "renk = 1"); self.assertFalse((self.t / "geri/ev/ayar/x.key").exists())

    def test_secrets_stop_everything(self):
        self.save("b.txt", "x cok-gizli-anahtar-123 y"); (self.repo / "b.txt").unlink(); self.git("add", "-A"); self.git("commit", "-qm", "sildim")
        with self.assertRaisesRegex(y.Hata, "geçmişi içinde gizli") as e: y.build(self.t / "y.tgz")
        self.assertNotIn("cok-gizli", str(e.exception))
        (self.repo / ".git").rename(self.t / "eski"); self.git("init", "-qb", "ana"); self.save("a.txt", "temiz"); (self.local / "ayar/not.txt").write_text("ghp_" + "a" * 36)
        with self.assertRaisesRegex(y.Hata, "not.txt içinde gizli"): y.build(self.t / "y.tgz")

    def test_damage_never_replaces_a_good_copy(self):
        self.ship(); good = {p: p.read_bytes() for p in (self.far / "corridor-yedek").glob("*.tar.gz")}
        cut = iter(range(99))
        def lossy(script, seconds=9): return self.talk(script.replace("base64 -d >>", "head -c 50 | base64 -d >>") if next(cut) == 2 else script)
        with self.assertRaisesRegex(y.Hata, "yarıda bozuldu"): self.ship(lossy)
        def flipped(script, seconds=9):
            if "MAKBUZ" in script or "python3 -I" in script:
                part = max((self.far / "corridor-yedek/gelen").glob("*.tar.gz")); b = bytearray(part.read_bytes()); b[99] ^= 1; part.write_bytes(b)
            return self.talk(script)
        with self.assertRaisesRegex(y.Hata, "doğrulayamadı"): self.ship(flipped)
        self.assertEqual({p: p.read_bytes() for p in (self.far / "corridor-yedek").glob("*.tar.gz")}, good)

    def test_a_lost_repository_stops_the_copy_and_is_told(self):
        self.ship(); (self.repo / ".git").rename(self.t / "eski")
        with patch.object(y, "zorin_up", return_value=True), patch.object(y, "tell") as tell, patch.object(y, "send") as send, patch("sys.stderr"):
            y.main(""); send.assert_not_called(); tell.assert_called_once(); self.assertIn("depo deposu eksik", y.state()["hata"])
        self.assertEqual(len(list((self.far / "corridor-yedek").glob("*.tar.gz"))), 1)

    def test_when(self):
        with patch.object(y, "zorin_up", return_value=False), patch.object(y, "tell") as tell, patch.object(y, "build") as build, patch("sys.stderr"):
            self.assertEqual(y.main(""), 0); tell.assert_not_called(); self.assertIn("Zorin", y.state()["hata"])
            y.note(son=y.time.time() - 4 * 86400); y.main(""); y.main(""); tell.assert_called_once()
            y.note(son=y.time.time() - 3600, hata=""); y.main(""); self.assertEqual(y.state()["hata"], ""); build.assert_not_called()


if __name__ == "__main__":
    unittest.main()
