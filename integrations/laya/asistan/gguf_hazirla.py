"""Strands v1 kodlarını tek JSON tokenına eşle. Yalnız geçici BF16 GGUF'u değiştir."""
import os
import sys
from pathlib import Path

os.environ["CUDA_VISIBLE_DEVICES"] = ""
sys.path.insert(0, str(Path.home() / "llama/ndk-build/src/gguf-py"))
import gguf
import numpy as np
from safetensors import deserialize


def aktar(gguf_yol, readout):
    r = gguf.GGUFReader(gguf_yol, "r+")
    w = dict(deserialize(Path(readout).read_bytes()))["weight"]
    assert w["dtype"] == "BF16" and w["shape"] == [255, 1536]
    mat = np.frombuffer(w["data"], np.uint8).reshape(255, 3072)
    assert not any(t.name == "output.weight" for t in r.tensors)
    emb = next(t for t in r.tensors if t.name == "token_embd.weight")
    assert emb.tensor_type == gguf.GGMLQuantizationType.BF16
    tokens = r.fields["tokenizer.ggml.tokens"]
    types = r.fields["tokenizer.ggml.token_type"]
    # Gemma'nın bağlı giriş/çıkış matrisinin son 15 kullanılmayan satırı.
    # Girişte A..O harfleri değişmez. Çıkıştaki her kod tek, tam bir JSON dizesi.
    for i, harf in enumerate("ABCDEFGHIJKLMNO"):
        idx = 262129 + i
        assert tokens.contents(idx) == f"<unused{6212+i}>"
        kod = f'"decision_{harf}"'.encode()
        tokens.parts[tokens.data[idx]][:] = np.frombuffer(kod, np.uint8)
        types.parts[types.data[idx]][0] = gguf.TokenType.NORMAL
        emb.data.view(np.uint8).reshape(262144, 3072)[idx] = mat[i]
    r.data.flush()


if __name__ == "__main__":
    aktar(*sys.argv[1:])
