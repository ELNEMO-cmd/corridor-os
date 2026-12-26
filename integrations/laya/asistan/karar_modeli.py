"""Her iki arka uç için ortak, yalnızca metin alan karar arayüzü."""
from typing import Protocol, TypedDict


class Tahmin(TypedDict):
    category: str
    tool: str
    confidence: float
    category_confidence: float
    tool_confidence: float


class KararModeli(Protocol):
    def __call__(self, s: str) -> Tahmin: ...
