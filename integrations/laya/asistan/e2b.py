"""Strands v1 GGUF. Yalnız bu süreç tarafından açılan özel Unix soketine bağlanır."""
import http.client
import json
import math
import os
import socket
import subprocess
import tempfile
import time
from pathlib import Path

from .karar_modeli import KararModeli, Tahmin
from .model import K, KAT

DIZIN = Path.home() / "llama/llama-b12969-cuda"
GGUF = Path(__file__).resolve().parents[1] / "modeller/strands-e2b-v1-Q5_K_M.gguf"
KOD = tuple("decision_" + c for c in "ABCDEFGHIJKLMNO")
SLOT = {k: i for i, k in enumerate(KAT, 1) if k != "disari"}


def komut(yol, isci):
    return [str(DIZIN / "llama-server"), "-m", str(GGUF), "-ngl", "0",
            "--device", "none", "--no-kv-offload", "--no-op-offload",
            "--offline", "--host", str(yol), "-t", str(isci), "-tb", str(isci),
            "-np", "14", "-c", "14336", "--cache-ram", "0", "--swa-full",
            "--cache-prompt", "--no-webui", "--threads-http", "2"]


class Yerel(http.client.HTTPConnection):
    def __init__(self, path, timeout):
        super().__init__("localhost", timeout=timeout)
        self.path = path

    def connect(self):
        self.sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.sock.settimeout(self.timeout)
        self.sock.connect(str(self.path))


class E2B(KararModeli):
    def __init__(self, isci=12, log=None, uzun=False, kisa=False):
        self.kisa = kisa
        self.isci, self.log, self.uzun = isci, log, uzun
        self.proc = self.tmp = None
        self.iz = []

    def baslat(self):
        if self.proc is not None and self.proc.poll() is None:
            return
        self.kapat()
        self.tmp = tempfile.TemporaryDirectory()
        self.yol = Path(self.tmp.name) / "e2b.sock"
        env = {k: v for k, v in os.environ.items() if not k.startswith("LLAMA_ARG_")}
        env.update(CUDA_VISIBLE_DEVICES="", LD_LIBRARY_PATH=str(DIZIN))
        hedef = self.log if self.log else subprocess.DEVNULL
        self.proc = subprocess.Popen(komut(self.yol, self.isci), env=env, stdout=hedef,
                                     stderr=hedef, stdin=subprocess.DEVNULL)
        bitis = time.monotonic() + 45
        while self.proc.poll() is None and time.monotonic() < bitis:
            try:
                if self.http("/health", None, 1).get("status") == "ok":
                    return
            except (OSError, http.client.HTTPException):
                pass
            time.sleep(.1)
        self.kapat()
        raise OSError("CPU llama-server başlatılamadı")

    def kapat(self):
        if self.proc is not None:
            self.proc.terminate()
            try:
                self.proc.wait(timeout=4)
            except subprocess.TimeoutExpired:
                self.proc.kill()
                self.proc.wait()
            self.proc = None
        if self.tmp is not None:
            self.tmp.cleanup()
            self.tmp = None

    def http(self, path, data, timeout):
        c = Yerel(self.yol, timeout)
        try:
            c.request("POST" if data else "GET", path,
                      json.dumps(data).encode() if data else None,
                      {"Content-Type": "application/json"})
            r = c.getresponse()
            if r.status != 200:
                raise OSError(f"llama-server HTTP {r.status}")
            return json.loads(r.read(131072))
        finally:
            c.close()

    def sor(self, s, kat=None):
        opts = KAT[kat]["araclar"] if kat else {k: v["aciklama"] for k, v in KAT.items()}
        q = K["arac_soru" if kat else "kategori_soru"]
        liste = "".join(f"{chr(65+i)}. {k} — {v}\n" for i, (k, v) in enumerate(opts.items()))
        if self.kisa:
            liste = "".join(f"{chr(65+i)}. {k}\n" for i, k in enumerate(opts))
            q = "Araç?" if kat else "Komutun kategorisi?"
        state = "<state>\n" + s.replace("<", "＜").replace(">", "＞") + "\n</state>\n"
        soru = f'<question type="choice">\nSelect exactly one option.\n{q}\n<options>\n{liste}</options>\n'
        prompt = "<|turn>user\n" + (state + soru if self.uzun else soru + state)
        prompt += "Answer with the code of one option.\n</question><turn|>\n<|turn>model\n"
        codes = KOD[:len(opts)]
        body = dict(prompt=prompt, id_slot=SLOT[kat] if kat else 0,
                    cache_prompt=not self.uzun, n_predict=1, temperature=0,
                    n_probs=len(opts), repeat_penalty=1.0,
                    json_schema={"type": "string", "enum": codes},
                    logit_bias=[[262129+i, 80.0] for i in range(len(opts))])
        r = self.http("/completion", body, 25)
        self.iz.append(r["timings"])
        code = json.loads(r["content"])
        i = codes.index(code)
        probs = r["completion_probabilities"][0]
        if probs["id"] != 262129+i or r.get("truncated"):
            raise ValueError("Geçersiz E2B kodu")
        p = math.exp(probs["logprob"])
        if not 0 <= p <= 1:
            raise ValueError("Geçersiz E2B olasılığı")
        return list(opts)[i], p

    def __call__(self, s: str) -> Tahmin:
        self.baslat()
        self.iz = []
        k, g = self.sor(s)
        a, h = ("disari", 1.0) if k == "disari" else self.sor(s, k)
        return Tahmin(category=k, tool=a, confidence=g*h, category_confidence=g, tool_confidence=h)
