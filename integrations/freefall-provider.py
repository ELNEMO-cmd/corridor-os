#!/usr/bin/env python3
"""Authenticated loopback vision adapter for a laptop's SSH tunnel.

Reuses Freefall's configured provider on ev-sunucu. The model returns only
command lines; Home still owns every screen/terminal action and approval.
No credentials are copied to the laptop. Never bind this to a public IP.
"""
import argparse
import asyncio
import base64
import hmac
import io
import json
from pathlib import Path
import queue
import threading
import time
import select
import socket
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from freefall.config import Config, load_config
from freefall.providers import get_provider
from freefall.types import Frame, Message
from freefall.brain.stream_guard import StreamGuard
from PIL import Image


def decode_messages(items):
    if not isinstance(items, list) or not 1 <= len(items) <= 32:
        raise ValueError
    messages, images = [], []
    for msg in items:
        if not isinstance(msg, dict) or msg.get("role") not in {"system", "user", "assistant"}:
            raise ValueError
        content = msg.get("content")
        if isinstance(content, str):
            if len(content) > 32000:
                raise ValueError
            messages.append(Message(msg["role"], content))
            continue
        if not isinstance(content, list) or len(content) > 8:
            raise ValueError
        texts = []
        for part in content:
            if part.get("type") == "text":
                texts.append(str(part["text"])[:32000])
            elif part.get("type") == "image_url":
                url = part["image_url"]["url"]
                prefix = "data:image/jpeg;base64,"
                if not isinstance(url, str) or not url.startswith(prefix) or len(url) > 2000000 or len(images) >= 2:
                    raise ValueError
                raw = base64.b64decode(url[len(prefix):], validate=True)
                with Image.open(io.BytesIO(raw)) as image:
                    if image.format != "JPEG" or image.width * image.height > 2000000:
                        raise ValueError
                    images.append(Frame(raw, image.width, image.height, time.monotonic()))
            else:
                raise ValueError
        messages.append(Message(msg["role"], "\n".join(texts)))
    return messages, images


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.0"

    def log_message(self, *_):
        pass

    def do_GET(self):
        if self.path != "/health" or not self.authorized():
            return self.send_error(403)
        self.send_response(200)
        self.end_headers()
        self.wfile.write(b'{"ok":true}')

    def authorized(self):
        return hmac.compare_digest(self.headers.get("Authorization", ""), "Bearer " + self.server.token)

    def do_POST(self):
        if self.path != "/v1/chat/completions" or not self.authorized():
            return self.send_error(403)
        if not self.server.gate.acquire(False):
            return self.send_error(429)
        future = None
        try:
            self.connection.settimeout(180)
            size = int(self.headers.get("Content-Length", 0))
            if not 0 < size <= 4000000:
                raise ValueError
            req = json.loads(self.rfile.read(size))
            if req.get("stream") is not True:
                raise ValueError
            messages, images = decode_messages(req["messages"])
            events = queue.Queue()  # total text is bounded to 24k by StreamGuard

            async def stream():
                try:
                    async with asyncio.timeout(170):
                        guard = StreamGuard()
                        async for text in self.server.provider.stream(messages, images=images, max_tokens=1600):
                            delta = guard.feed(text)
                            if guard.diverged or len(guard.text) > 24000:
                                raise ValueError
                            if delta:
                                events.put_nowait(("text", delta))
                        if guard.missing or guard.diverged:
                            raise ValueError
                except Exception:
                    events.put_nowait(("error", "Vision model bağlantısı kurulamadı."))
                finally:
                    events.put_nowait(("end", ""))

            future = asyncio.run_coroutine_threadsafe(stream(), self.server.loop)
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.end_headers()
            while True:
                try:
                    event, text = events.get(timeout=.1)
                except queue.Empty:
                    if select.select([self.connection], [], [], 0)[0]:
                        if not self.connection.recv(1, socket.MSG_PEEK | socket.MSG_DONTWAIT):
                            return  # cancelled laptop: stop the model turn too
                    continue
                if event == "end":
                    msg = dict(choices=[dict(index=0, delta={}, finish_reason="stop")])
                    self.wfile.write(b"data: " + json.dumps(msg).encode() + b"\n\ndata: [DONE]\n\n")
                    return
                if event == "error":
                    # A dropped stream cannot become a successful partial
                    # plan. The client must receive a provider error.
                    self.wfile.write(b'data: {"error":{"message":"Vision provider unavailable"}}\n\n')
                    return
                msg = dict(choices=[dict(index=0, delta=dict(content=text), finish_reason=None)])
                self.wfile.write(b"data: " + json.dumps(msg).encode() + b"\n\n")
                self.wfile.flush()
        except (OSError, ValueError, KeyError, TypeError, queue.Empty):
            # Deliberately no payload, image, terminal output or credential log.
            return
        finally:
            if future and not future.done():
                future.cancel()
            self.server.gate.release()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--provider", default="chatgpt:")
    parser.add_argument("--port", type=int, default=18796)
    parser.add_argument("--token-file", type=Path, required=True)
    args = parser.parse_args()
    token = args.token_file.read_text().strip()
    if len(token) != 64 or any(c not in "0123456789abcdef" for c in token):
        raise SystemExit("Token dosyası 64 hex karakter olmalı.")
    config_path = Path.home() / ".config/freefall/config.toml"
    config = load_config(config_path) if config_path.is_file() else Config()
    server = ThreadingHTTPServer(("127.0.0.1", args.port), Handler)
    server.daemon_threads = True
    server.token = token
    server.provider = get_provider(args.provider, config)
    server.gate = threading.Lock()
    server.loop = asyncio.new_event_loop()
    threading.Thread(target=server.loop.run_forever, daemon=True).start()
    try:
        server.serve_forever()
    finally:
        server.server_close()
        from freefall.providers.chatgpt import close_all
        asyncio.run_coroutine_threadsafe(close_all(), server.loop).result(timeout=5)
        server.loop.call_soon_threadsafe(server.loop.stop)


if __name__ == "__main__":
    main()
