"""Laya v3, çevrimdışı iki aşamalı CPU çıkarımı."""

import json
import os
import sys
from pathlib import Path
from .karar_modeli import KararModeli, Tahmin

K = json.loads(Path(__file__).with_name("katalog.json").read_text())
KAT = K["kategoriler"]
ARAC = {a: k for k, v in KAT.items() for a in v["araclar"]}
MODEL = Path.home() / "models/laya-tr-arac3"


def ortam(modul, isci=16):
    os.environ.update(
        CUDA_VISIBLE_DEVICES="",
        HF_HUB_OFFLINE="1",
        TOKENIZERS_PARALLELISM="false",
        OMP_NUM_THREADS=str(isci),
        MKL_NUM_THREADS=str(isci),
    )
    venv = Path.home() / ".venvs/laya"
    if Path(sys.prefix) != venv:
        py = str(venv / "bin/python")
        os.execv(py, [py, "-B", "-m", modul, *sys.argv[1:]])


def sorular():
    def soru(ad, secenek):
        return {ad: dict(type="choice", instructions=K[ad + "_soru"], criteria=secenek)}

    return {None: soru("kategori", {k: v["aciklama"] for k, v in KAT.items()}),
            **{k: soru("arac", v["araclar"]) for k, v in KAT.items() if v["araclar"]}}


class Laya(KararModeli):
    """Laya 0.4.31. Önbellekte yalnızca metinden çıkan ham tahmin tutulur."""

    def __init__(self, yol=MODEL, isci=16, int8=False, kapasite=256):
        from functools import lru_cache

        os.environ.update(CUDA_VISIBLE_DEVICES="", HF_HUB_OFFLINE="1",
                          TOKENIZERS_PARALLELISM="false")
        import laya
        import torch
        from laya.common import build_head

        torch.set_num_threads(isci)
        self.m = m = laya.load(str(yol), device="cpu")
        # İki yerel checkpoint de tabloyu F16 saklar. load() onu FP32'ye
        # genişletir. Yalnız seçilen satırları genişletmek aynı değerleri verir.
        from safetensors import safe_open
        with safe_open(str(Path(yol) / "model.safetensors"), "pt", device="cpu") as f:
            tablo = f.get_tensor("encoder.embeddings.tok_embeddings.weight")
        if tablo.dtype == torch.float16:
            emb = m.model.encoder.embeddings.tok_embeddings
            emb.weight = torch.nn.Parameter(tablo, requires_grad=False)
            emb.register_forward_hook(lambda mod, args, out: out.float())
        if int8:
            torch.ao.quantization.quantize_dynamic(
                m.model.encoder, {torch.nn.Linear}, dtype=torch.qint8, inplace=True)
        self.inference = torch.inference_mode
        self.sorular = sorular()
        self.baslik = {}
        if m.parallel_options:
            raise ValueError("V3 sıralı seçenek düzeni gerekli.")
        for kat, soru in self.sorular.items():
            ad = next(iter(soru))
            q = m._to_internal(soru[ad])
            ids, markers, _ = build_head(m.tok, q, m.cfg["head_max_len"],
                                         option_order=q.get("option_order"))
            if len(markers) != len(q["crit"]):
                raise ValueError("Seçenekler sığmadı.")
            self.baslik[kat] = (ad, {ad: q}, ids, markers)
        self._tek = lru_cache(maxsize=kapasite)(lambda s: self.toplu([s])[0])

    def token(self, s):
        from laya.common import encode_text, serialize_state

        tok = self.m.tok
        return encode_text(tok, serialize_state(s).replace(tok.mask_token, " "),
                           add_special_tokens=False)["input_ids"]

    def sor(self, tokens, kat):
        from laya.common import collate_items, QTYPES

        m = self.m
        ad, internal, ids, markers = self.baslik[kat]
        if any(len(ids) + len(t) + 1 > m.cfg["max_len"] for t in tokens):
            raise ValueError("Komut çok uzun.")
        batch = [[dict(ids=ids + t + [m.tok.sep_token_id], markers=markers,
                       qtype=QTYPES["choice"])] for t in tokens]
        logits, act = m._forward(collate_items(batch, m.tok.pad_token_id))
        for i, items in enumerate(batch):
            a = m._decode_answers(logits, act, items, [ad], internal, i)[ad]
            yield a["choice"], float(a["answer_confidence"])

    def toplu(self, metinler):
        """Bir küçük grubu kategoriye göre ayırır. Sıra ve tekrarlar korunur."""
        if not metinler:
            return []
        tekil = list(dict.fromkeys(metinler))
        with self.inference():
            tokens = [self.token(s) for s in tekil]
            ilk = list(self.sor(tokens, None))
            grup = {}
            sonuc = [None] * len(ilk)
            for i, (k, g) in enumerate(ilk):
                grup.setdefault(k, []).append(i)
            for k, idx in grup.items():
                secimler = ([("disari", 1.0)] * len(idx) if k == "disari" else
                            self.sor([tokens[i] for i in idx], k))
                for i, (a, h) in zip(idx, secimler, strict=True):
                    g = ilk[i][1]
                    sonuc[i] = Tahmin(category=k, tool=a, confidence=g*h,
                                       category_confidence=g, tool_confidence=h)
            if len(tekil) == len(metinler):
                return sonuc
            kayit = dict(zip(tekil, sonuc, strict=True))
            return [kayit[s].copy() for s in metinler]

    def __call__(self, s: str) -> Tahmin:
        return self._tek(s).copy()

    def isit(self):
        self.toplu(["Saat kaç?"])
