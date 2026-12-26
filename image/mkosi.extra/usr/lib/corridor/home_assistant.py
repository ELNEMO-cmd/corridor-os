"""Authenticated Laya plans and receipts. Execution is strictly local. No GTK dependencies."""

import json
import os
import re
import select
import socket
import threading
import stat
import time
import tomllib
from dataclasses import dataclass
from pathlib import Path

import home_tools
import home_eller
import home_freefall
from home_agent_context import DESKTOPS, HOST_TOOLS


SYSTEM_CONFIG = Path("/etc/corridor/assistant.toml")
MAX_RESPONSE = 65536


class AssistantError(Exception):
    """Only fixed, non-sensitive messages may reach the card."""


@dataclass(frozen=True)
class Endpoint:
    host: str
    port: int
    token_file: Path
    execute: bool = False
    agent: bool = False
    freefall: home_freefall.Settings | None = None


def configuration():
    local = Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config")
    state = Path(os.environ.get("XDG_STATE_HOME") or Path.home() / ".local/state")
    # The persistent kiosk home survives image upgrades. /etc/corridor
    # may also be private to root when boot credentials are installed.
    for path in (local / "corridor/assistant.toml", SYSTEM_CONFIG):
        try:
            with path.open("rb") as f:
                config = tomllib.load(f)
        except FileNotFoundError:
            continue
        except (ValueError, OSError):
            return None
        host, port = config.get("host"), config.get("port")
        token = config.get("token_file", str(state / "corridor/assistant.token"))
        if (config.get("enabled") is not True or type(port) is not int or not 1 <= port <= 65535
                or not isinstance(host, str) or not 1 <= len(host) <= 253
                or not host.isascii() or not all(c.isalnum() or c in ".:-_" for c in host)
                or not isinstance(token, str) or not token.startswith("/") or "\0" in token):
            return None
        try:
            hands = home_freefall.configuration(config)
        except ValueError:
            return None
        return Endpoint(host, port, Path(token), config.get("execute") is True,
                        config.get("agent") is True, hands)
    return None


def save_execute(enabled):
    """Edit only an unambiguous top-level flag, leaving host, comments and token path intact."""
    from home_preferences import atomic_text

    path = Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config") / "corridor/assistant.toml"
    if type(enabled) is not bool or not path.is_file() or path.is_symlink() or configuration() is None:
        raise ValueError
    original = path.read_text(encoding="utf-8")
    config = tomllib.loads(original)
    line = "execute = " + ("true" if enabled else "false")
    if "execute" in config:
        changed = re.sub(r"(?m)^[ \t]*execute[ \t]*=[ \t]*(?:true|false)\b", line, original, count=1)
    else:
        changed = line + "\n" + original
    if tomllib.loads(changed) != dict(config, execute=enabled):
        raise ValueError
    atomic_text(path, changed)
    return configuration()


def read_token(path):
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        with os.fdopen(fd, "rb") as f:
            info = os.fstat(fd)
            if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid()
                    or stat.S_IMODE(info.st_mode) != 0o600):
                raise ValueError
            token = f.read(258).removesuffix(b"\n")
        if not 32 <= len(token) <= 256 or not all(33 <= c <= 126 for c in token):
            raise ValueError
        return token.decode("ascii")
    except (ValueError, OSError):
        raise AssistantError("Token dosyasını ve 0600 iznini kontrol edin.") from None


def response_lines(sock, deadline, cancel=None, stop_file=None):
    pending = bytearray()
    while True:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise TimeoutError
        if cancel is not None:
            if stop_file is not None and stop_file.exists():
                cancel.set()
            if cancel.is_set():
                raise ConnectionAbortedError
            if not select.select([sock], [], [], min(.1, remaining))[0]:
                continue
        sock.settimeout(remaining)
        chunk = sock.recv(min(4096, MAX_RESPONSE + 1 - len(pending)))
        if not chunk:
            raise ConnectionError
        pending.extend(chunk)
        while (end := pending.find(b"\n")) >= 0:
            if end >= MAX_RESPONSE:
                raise ValueError
            data = json.loads(pending[:end].decode("utf-8"))
            del pending[:end + 1]
            if not isinstance(data, dict):
                raise ValueError
            yield data
        if len(pending) >= MAX_RESPONSE:
            raise ValueError


def risky(card):
    """True when a card must wait for the user's button. The server sends "confirm" for every
    state-changing step (mute, open a site); only stopping things or a server-flagged step waits."""
    plan = card.get("plan") if isinstance(card.get("plan"), list) else []
    names = [card.get("tool")] + [s.get("tool") for s in plan if isinstance(s, dict)]
    return card.get("dangerous") is True or any(n in home_tools.REQUIRE_CONFIRM for n in names if isinstance(n, str))


def needs_approval(card):
    plan = card.get("plan") if card.get("exec") == "client" else []
    if not isinstance(plan, list) or any(
            not isinstance(step, dict) or not isinstance(step.get("tool"), str) for step in plan):
        raise ValueError
    return (card.get("dangerous") is True or card.get("needs_confirm") is True
            or (isinstance(card.get("tool"), str) and card["tool"] in home_tools.REQUIRE_CONFIRM)
            or any(step["tool"] in home_tools.REQUIRE_CONFIRM for step in plan))


def request(endpoint, path, payload, timeout, *, cancel=None, progress=lambda _: None, desktop=None,
            confirm=lambda *_: False, ask_user=lambda *_: None):
    if not isinstance(path, str) or (payload is not None and not isinstance(payload, dict)):
        raise ValueError
    op = path.removeprefix("/")
    if op not in ("ask", "health", "partial", "confirm", "choose", "tool_result"):
        raise ValueError
    if op in ("confirm", "choose", "tool_result"):
        field = {"confirm": "approve", "choose": "tool", "tool_result": "steps"}[op]
        if (not payload or set(payload) != {"id", field} or not isinstance(payload["id"], str)
                or not payload["id"] or (op == "confirm" and type(payload["approve"]) is not bool)
                or (op == "choose" and not isinstance(payload["tool"], str))):
            raise ValueError
    if op == "tool_result":
        rows = payload["steps"]
        if (not isinstance(rows, list) or not 1 <= len(rows) <= 3 or any(
                not isinstance(row, dict) or set(row) != {"tool", "code"}
                or not isinstance(row["tool"], str) or row["tool"] not in home_tools.SCHEMA
                or row["code"] not in ("ok", "invalid", "busy", "failed", "cancelled", "timeout", "missing")
                for row in rows)):
            raise ValueError
    if op == "partial" and (set(payload or {}) - {"text"} or payload and not isinstance(payload.get("text"), str)):
        raise ValueError
    req = dict(payload or {}, op=op, token=read_token(endpoint.token_file))
    agent = op == "ask" and endpoint.agent is True and endpoint.execute is True
    req.pop("agent", None)
    if op == "ask":
        if req.get("source", "typed") not in ("typed", "heard"):
            raise ValueError
        model = req.get("model", "auto")
        if not isinstance(model, str) or model not in ("auto", "t0", "t1", "t2", "t3", "t4"):
            raise ValueError("Geçersiz model.")
        if req.get("source") == "heard" and model != "auto":
            raise ValueError("Sesli komut otomatik yönlendirilir.")
        if model not in ("auto", "t0") and not agent:
            raise AssistantError("Model seçimi için ajan yürütmesi etkin olmalı.")
        if req.get("desktop", "ultra") not in DESKTOPS:
            raise ValueError("Geçersiz masaüstü.")
        req.setdefault("source", "typed")
        if agent:
            req["agent"] = True
            cancel = cancel or threading.Event()
            if endpoint.freefall:
                req["hands"] = 2
    line = (json.dumps(req, ensure_ascii=False) + "\n").encode()
    if len(line) > 8192:
        raise ValueError
    deadline = time.monotonic() + timeout
    stop_file = None
    if agent and endpoint.freefall:
        stop_file = home_freefall.runtime() / "stop"
        stop_file.unlink(missing_ok=True)
    with socket.create_connection((endpoint.host, endpoint.port), timeout=min(timeout, 5)) as sock:
        sock.sendall(line)
        replies = response_lines(sock, deadline, cancel, stop_file)
        data = next(replies)
        if data.get("error") == "unauthorized":
            raise AssistantError("Kimlik doğrulanamadı. Token dosyasını kontrol edin.")
        if op == "ask":
            if data.get("status") != "thinking":
                raise ValueError
            data = next(replies)
            if agent and data.get("status") == "agent":
                return home_eller.run(sock, replies, data, req["text"], cancel, progress, desktop, deadline,
                                      hands=endpoint.freefall, confirm=confirm, ask_user=ask_user,
                                      active_desktop=req.get("desktop", "ultra"))
    if data.get("dry_run") is not True:
        raise AssistantError("Sunucu kuru denemeyi doğrulamadı.")
    if data.get("status") == "offline":
        raise AssistantError("Laya çevrimdışı. Modeli kontrol edin.")
    if op == "partial":
        routing = data.get("routing", {})
        if (data.get("status") != "partial" or not isinstance(routing, dict) or routing.get("speculative") is not True
                or {"plan", "tool", "exec", "execute", "agent", "hands"} & data.keys()
                or routing.get("tier") not in (None, "T0", "T1", "T2", "T3")
                or routing.get("route") not in ("laya", "goose", "deny")):
            raise ValueError
        return data
    if op == "tool_result":
        if data.get("ok") is not True or data != dict(status="idle", id=payload["id"], ok=True, dry_run=True):
            raise ValueError
        return data
    if op == "health":
        if data.get("ok") is not True or data.get("status") != "idle":
            raise ValueError
    elif data.get("status") not in ("done", "rejected", "confirm", "unsure"):
        raise ValueError
    elif op in ("choose", "confirm") and data.get("id") != payload["id"]:
        raise ValueError
    elif op == "choose" and data["status"] != "rejected" and (
            data["status"] != "confirm" or data.get("tool") != payload["tool"]):
        raise ValueError
    elif op == "confirm" and data["status"] != "rejected" and (
            data["status"] != "done" or payload["approve"] is not True):
        raise ValueError
    if op != "health":
        validate_card(data)
    if op == "ask" and data["status"] == "done" and needs_approval(data):
        raise ValueError("Onay gerekiyor.")
    if op == "ask" and req.get("desktop") in ("windows", "zorin") and not isinstance(data.get("plan", []), list):
        raise ValueError
    if op == "ask" and req.get("desktop") in ("windows", "zorin") and any(
            not isinstance(step, dict) or not isinstance(step.get("tool"), str) or step["tool"] not in HOST_TOOLS for step in data.get("plan", [])):
        raise AssistantError("Konuk işlemi için ekran hattı gerekli; host planı uygulanmadı.")
    return data


def validate_card(data):
    # Bound the number of widgets and reject invalid GTK text before dispatch.
    def text(value, limit):
        return isinstance(value, str) and 0 < len(value) <= limit and value.isprintable()

    def tool(value):
        return text(value, 80) and value.isascii() and value.isidentifier()

    if (not isinstance(data, dict) or data.get("status") not in ("done", "rejected", "confirm", "unsure")
            or not text(data.get("id"), 128) or not text(data.get("message"), 2048)
            or (data.get("result") is not None and not text(data["result"], 4096))
            or data.get("needs_confirm") is not (data["status"] == "confirm")):
        raise ValueError
    if data["status"] == "unsure":
        options = data.get("alternatives")
        if (not isinstance(options, list) or not 1 <= len(options) <= 3
                or not all(isinstance(item, dict) and tool(item.get("tool")) for item in options)):
            raise ValueError
    if data["status"] == "confirm" or (data["status"] == "done" and data.get("exec") == "client"):
        plan = data.get("plan")
        if (not tool(data.get("tool")) or not isinstance(plan, list) or not 1 <= len(plan) <= 3
                or (data["status"] == "confirm" and data.get("result") is not None)):
            raise ValueError
        for step in plan:
            if (not isinstance(step, dict) or set(step) != {"tool", "args"} or not tool(step.get("tool"))
                    or not isinstance(step.get("args"), dict)
                    or not all(tool(k) and (type(v) in (int, bool, float) or text(v, 500))
                               for k, v in step["args"].items())):
                raise ValueError
        if data["tool"] == "cok_adimli":
            if len(plan) < 2 or data.get("args") != {"adimlar": plan}:
                raise ValueError
        elif plan != [{"tool": data["tool"], "args": data.get("args")}]:
            raise ValueError


def execute_plan(card, cancel, desktop=None):
    """Consume only a validated server plan. Return a local card and a data-free receipt."""

    def result(status, message, text=None):
        return dict(status=status, message=message, result=text, local=True)

    if (card.get("dry_run") is not True or card.get("exec") != "client"
            or card.get("status") not in ("confirm", "done")
            or (card.get("status") == "confirm" and risky(card))):
        return result("rejected", "Sunucu bir laptop planı göndermedi."), []
    try:
        validate_card(card)
        for i, step in enumerate(card["plan"], 1):
            home_tools.validate(step["tool"], step["args"])
    except home_tools.ToolError as error:
        return result("rejected", f"{i}. adım · {error} Hiçbir adım çalışmadı."), []
    except (ValueError, KeyError, TypeError):
        return result("rejected", "Geçersiz laptop planı."), []

    end = time.monotonic() + home_tools.PLAN_SECONDS
    rows, messages = [], []
    for i, step in enumerate(card["plan"], 1):
        output = home_tools.run_tool(step["tool"], step["args"], cancel=cancel, deadline=end, desktop=desktop)
        rows.append(dict(tool=step["tool"], code=output["code"]))
        messages.append((f"{i}. " if len(card["plan"]) > 1 else "") + output["message"])
        if not output["ok"]:
            return result("cancelled" if output["code"] == "cancelled" else "rejected",
                          f"{i}. adımda durdu." if i > 1 else "Çalıştırılamadı.", "\n".join(messages)), rows
    return result("done", "Çalıştırıldı", "\n".join(messages)), rows
