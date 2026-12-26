#!/usr/bin/env python3
"""Rule-based Ajan contract fixture. It never invokes system tools."""

import argparse
import json
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from uuid import uuid4

TOOLS = {
    "gpu_bilgi": "GPU yükü %42 (sahte veri).",
    "hava_bilgi": "Hava açık (sahte veri).",
    "dosya_sil": "Silme simülasyonu tamamlandı.",
}


def reply(status, message, tool="", score=1.0, request_id=None, result=None, **extra):
    return {
        "id": request_id or uuid4().hex, "tool": tool, "args": {}, "category": "mock",
        "confidence": score, "status": status, "message": message,
        "needs_confirm": status == "confirm", "dangerous": tool == "dosya_sil",
        "result": result, **extra,
    }


def outcome(tool, request_id=None, approved=False):
    if tool == "dosya_sil" and not approved:
        return reply("confirm", "Dosyayı silme simülasyonunu onaylıyor musunuz?", tool,
                     request_id=request_id)
    return reply("done", "", tool, request_id=request_id, result=TOOLS[tool])


class MockAgent:
    def __init__(self, delay=21):
        self.delay = delay
        self.pending = {}
        self.lock = threading.Lock()

    def ask(self, text):
        text = text.lower()
        if "zaman aşımı" in text:
            time.sleep(self.delay)
        if "hata" in text:
            return reply("error", "Örnek servis hatası.")
        if "annemi ara" in text:
            return reply("rejected", "Telefon aramaları yerel araç kapsamı dışında.", "disari")
        if "çok adım" in text:
            return reply("escalate", "Komut birden fazla adım gerektiriyor.")
        if "sil" in text:
            return outcome("dosya_sil")
        if "gpu" in text:
            return outcome("gpu_bilgi")
        return reply("unsure", "Hangi aracı kullanayım?", "gpu_bilgi", .55, alternatives=[
            {"tool": "gpu_bilgi", "confidence": .55},
            {"tool": "hava_bilgi", "confidence": .32},
            {"tool": "dosya_sil", "confidence": .13},
        ])

    def remember(self, response):
        if response["status"] in ("confirm", "unsure"):
            if len(self.pending) >= 128:
                self.pending.pop(next(iter(self.pending)))
            self.pending[response["id"]] = response
        return response

    def decide(self, path, data):
        request_id = data["id"]
        with self.lock:
            current = self.pending.get(request_id)
            if path == "/confirm" and current and current["status"] == "confirm":
                self.pending.pop(request_id)
                if data["approve"]:
                    return outcome(current["tool"], request_id, approved=True)
                return reply("rejected", "Kullanıcı işlemi iptal etti.", current["tool"],
                             request_id=request_id)
            if path == "/choose" and current and current["status"] == "unsure":
                tool = data["tool"]
                if tool in {item["tool"] for item in current["alternatives"]}:
                    self.pending.pop(request_id)
                    return self.remember(outcome(tool, request_id))
        return reply("error", "Bekleyen işlem veya seçenek bulunamadı.", request_id=request_id)


class MockServer(ThreadingHTTPServer):
    def __init__(self, address, delay=21):
        super().__init__(address, Handler)
        self.agent = MockAgent(delay)


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *_):
        pass

    def respond(self, status, data):
        wire = json.dumps(data, ensure_ascii=False).encode("utf-8")
        try:
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(wire)))
            self.end_headers()
            self.wfile.write(wire)
        except (BrokenPipeError, ConnectionResetError):
            pass

    def do_GET(self):
        if self.path == "/health":
            self.respond(200, {"ok": True, "model": "ajan-mock", "tools": len(TOOLS)})
        else:
            self.respond(404, {"error": "Bilinmeyen uç nokta."})

    def do_POST(self):
        fields = {"/ask": {"text": str}, "/confirm": {"id": str, "approve": bool},
                  "/choose": {"id": str, "tool": str}}
        if self.path not in fields:
            self.respond(404, {"error": "Bilinmeyen uç nokta."})
            return
        try:
            size = int(self.headers.get("Content-Length", "0"))
            if not 0 < size <= 1 << 20:
                raise ValueError
            data = json.loads(self.rfile.read(size))
            if not isinstance(data, dict) or any(
                type(data.get(key)) is not kind for key, kind in fields[self.path].items()
            ):
                raise ValueError
        except ValueError:
            self.respond(400, {"error": "Geçersiz istek."})
            return
        if self.path == "/ask":
            response = self.server.agent.ask(data["text"])
            with self.server.agent.lock:
                self.server.agent.remember(response)
        else:
            response = self.server.agent.decide(self.path, data)
        self.respond(200, response)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument("--delay", type=float, default=21, help="Timeout fixture delay in seconds")
    options = parser.parse_args()
    with MockServer(("127.0.0.1", options.port), options.delay) as server:
        server.serve_forever()
