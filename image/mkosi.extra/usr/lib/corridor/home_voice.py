"""Opt-in microphone transport for Home. Only the standard library, no playback."""

import ipaddress
import json
import os
import select
import socket
import subprocess
import threading
import time
import wave
from contextlib import contextmanager, suppress

from home_assistant import MAX_RESPONSE, AssistantError, read_token, validate_card

FRAME = 1280
NETWORKS = tuple(
    map(
        ipaddress.ip_network,
        (
            "10.0.0.0/8",
            "172.16.0.0/12",
            "192.168.0.0/16",
            "100.64.0.0/10",
            "fc00::/7",
            "127.0.0.0/8",
            "::1/128",
        ),
    )
)


@contextmanager
def microphone():
    with subprocess.Popen(
        [
            "parecord",
            "--format=s16le",
            "--rate=16000",
            "--channels=1",
            "--raw",
            "--latency-msec=40",
        ],
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        bufsize=0,
    ) as proc:

        def read():
            buf = bytearray()
            while len(buf) < FRAME:
                if not select.select([proc.stdout], [], [], 2)[0]:
                    raise TimeoutError
                chunk = os.read(proc.stdout.fileno(), FRAME - len(buf))
                if not chunk:
                    raise EOFError
                buf.extend(chunk)
            return bytes(buf)

        try:
            yield read, proc.terminate
        finally:
            proc.terminate()
            try:
                proc.wait(timeout=0.5)
            except subprocess.TimeoutExpired:
                proc.kill()


@contextmanager
def wave_source(path):
    """Read-only WAV test source, paced like parecord. Never open a device."""
    with wave.open(path if hasattr(path, "read") else str(path), "rb") as wav:
        if wav.getparams()[:3] != (1, 2, 16000) or wav.getcomptype() != "NONE":
            raise ValueError
        deadline = time.monotonic()

        def read():
            nonlocal deadline
            data = wav.readframes(FRAME // 2)
            if not data:
                raise EOFError
            deadline += 0.04
            time.sleep(max(0, deadline - time.monotonic()))
            return data.ljust(FRAME, b"\0")

        yield read, lambda: None


def receive(reader):
    line = reader.readline(MAX_RESPONSE + 1)
    if not line:
        raise EOFError
    if len(line) > MAX_RESPONSE or not line.endswith(b"\n"):
        raise ValueError
    data = json.loads(line.decode())
    if not isinstance(data, dict):
        raise ValueError
    return data


def check(data, state, dictate=False):
    event = data.get("event")
    if data.get("dry_run") is not True:
        raise ValueError
    if event == "ack" and type(data.get("frames")) is int:
        return state
    if event in ("wake", "level") and state == ("idle" if event == "wake" else "listening"):
        level = data.get("level")
        if type(level) in (float, int) and 0 <= level <= 1:
            return "listening"
    if event == "thinking" and state == "listening":
        return "thinking"
    if (event, state) in (("text", "thinking"), ("partial", "listening"), ("dictation", "thinking")):
        text = data.get("text")
        if isinstance(text, str) and 0 < len(text) <= 4000 and text.isprintable():
            if event == "dictation":
                if not dictate:
                    raise ValueError
                return "idle"
            if event == "text" and dictate:
                raise ValueError
            return "text" if event == "text" else state
    if event == "idle" and state in ("listening", "thinking"):
        return "idle"
    if event == "decision" and state == "text":
        card = data.get("card")
        if (
            isinstance(card, dict)
            and card.get("dry_run") is True
            and card.get("status") in ("done", "rejected", "confirm", "unsure")
        ):
            validate_card(card)
            return "idle"
    raise ValueError


class Stream:
    def __init__(self, endpoint, notify, source=microphone, wake=True, dictate=False):
        self.endpoint, self.notify, self.source, self.wake = endpoint, notify, source, wake
        self.dictate = dictate
        self.lock = threading.Lock()
        self.stopped = threading.Event()
        self.sock = self.terminate = None
        self.frames = 0

    def start(self):
        threading.Thread(target=self.run, daemon=True).start()

    def disconnect(self):
        with self.lock:
            if self.terminate:
                with suppress(OSError):
                    self.terminate()
            if self.sock:
                with suppress(OSError):
                    self.sock.shutdown(socket.SHUT_RDWR)

    def stop(self):
        self.stopped.set()
        self.disconnect()

    def run(self):
        delay = 1
        while not self.stopped.is_set():
            start = time.monotonic()
            try:
                self.session()
            except (AssistantError, ValueError, RecursionError, FileNotFoundError):
                self.notify({"event": "disabled"})
                return
            except (OSError, EOFError):
                pass
            finally:
                with self.lock:
                    self.sock = self.terminate = None
            if self.stopped.is_set():
                return
            if time.monotonic() - start > 15:
                delay = 1
            self.notify({"event": "retry"})
            self.stopped.wait(delay)
            delay = min(60, delay * 2)

    def session(self):
        ep = self.endpoint
        if not any(ipaddress.ip_address(ep.host) in network for network in NETWORKS):
            raise ValueError
        hello = {
            "op": "audio",
            "v": 1,
            "format": "s16le",
            "rate": 16000,
            "channels": 1,
            "token": read_token(ep.token_file),
        }
        if not self.wake or self.dictate:
            hello["wake"] = False
        if self.dictate:
            hello["dictate"] = True
        with (
            socket.create_connection((ep.host, ep.port), timeout=5) as sock,
            sock.makefile("rb") as reader,
        ):
            with self.lock:
                if self.stopped.is_set():
                    return
                self.sock = sock
            sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
            sock.sendall((json.dumps(hello) + "\n").encode())
            ready = receive(reader)
            if ready.get("error") == "audio_busy":
                raise ConnectionError
            if (
                ready.get("dry_run") is not True
                or type(ready.get("v")) is not int
                or ready
                != {
                    "event": "ready",
                    "status": "idle",
                    "v": 1,
                    "frame_bytes": FRAME,
                    "dry_run": True,
                }
            ):
                raise ValueError
            # Only an authenticated, compatible dry-run session may start capture.
            with self.lock:
                if self.stopped.is_set():
                    return
                capture = self.source()
                read, self.terminate = capture.__enter__()
            try:
                self.notify({"event": "connected"})
                sender = threading.Thread(target=self.send, args=(sock, read), daemon=True)
                sender.start()
                try:
                    state = "idle"
                    while not self.stopped.is_set():
                        data = receive(reader)
                        state = check(data, state, self.dictate)
                        if data["event"] != "ack":
                            self.notify(data)
                finally:
                    self.disconnect()
                    sender.join()
            finally:
                capture.__exit__(None, None, None)

    def send(self, sock, read):
        try:
            while not self.stopped.is_set():
                frame = read()
                if len(frame) != FRAME or self.stopped.is_set():
                    break
                sock.sendall(frame)
                self.frames += 1
        except (OSError, EOFError):
            pass
        finally:
            with suppress(OSError):
                sock.shutdown(socket.SHUT_RDWR)
