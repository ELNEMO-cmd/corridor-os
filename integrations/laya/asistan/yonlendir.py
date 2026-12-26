"""Laya ilk kararı verir. E2B yalnızca seçilen girdilerde ikinci görüştür."""
import http.client
import math
from functools import lru_cache

from .karar_modeli import KararModeli
from .model import ARAC


class YavasYol:
    def __init__(self, model: KararModeli, esik=.70, belirsiz=True, disari=True,
                 zincir=False, kapasite=256, uzlasma=None):
        self.uzlasma = uzlasma
        self.esik, self.belirsiz = esik, belirsiz
        self.disari, self.zincir = disari, zincir
        self._model = lru_cache(maxsize=kapasite)(lambda s: self._dogrula(model(s)))

    @staticmethod
    def _dogrula(p):
        t = p["tool"]
        if (t not in ARAC and t != "disari") or p["category"] != ARAC.get(t, "disari"):
            raise ValueError("Araç veya kategori geçersiz.")
        for k in ("confidence", "category_confidence", "tool_confidence"):
            if type(p[k]) not in (int, float) or not math.isfinite(p[k]) or not 0 <= p[k] <= 1:
                raise ValueError("Geçersiz güven.")
        if not math.isclose(p["confidence"], p["category_confidence"] * p["tool_confidence"]):
            raise ValueError("Güven bileşenleri uyuşmuyor.")
        return p.copy()

    def gerekli(self, ilk, zincir):
        ham = ilk["laya"]
        if ilk["status"] == "rejected" and ham["tool"] != "disari":
            return False
        return (ham["confidence"] < self.esik or
                (self.belirsiz and ilk["status"] == "unsure") or
                (self.disari and ham["tool"] == "disari") or
                (self.zincir and zincir))

    def sor(self, s):
        try:
            return self._model(s).copy()
        except (OSError, RuntimeError, http.client.HTTPException, ValueError,
                TypeError, IndexError, KeyError, OverflowError):
            return None

    def ortak(self, ilk, ikinci):
        ham = ilk["laya"]
        return (self.uzlasma is not None and ilk["status"] == "unsure" and
                .40 <= ham["confidence"] < .70 and ham["tool"] == ikinci["tool"] and
                ikinci["confidence"] >= self.uzlasma)

    def kabul(self, ilk, aday):
        # İptal, kapsam, bağlam, argüman ve uyuşmazlık kuralları adayda da çalışır.
        if aday["status"] == "unsure" or ilk["status"] == "confirm":
            return False
        if aday["status"] == "rejected":
            return (ilk["status"] == "unsure" and aday["confidence"] >= .70)
        return (ilk["status"] in ("unsure", "rejected") and
                (aday["confidence"] >= .70 or self.ortak(ilk, aday["laya"])))
