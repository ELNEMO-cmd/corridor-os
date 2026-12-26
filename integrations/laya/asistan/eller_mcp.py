"""Goose stdio MCP. No execution, network endpoint or laptop token here."""
import json
import socket
import sys

if __package__:
    from .backend import Backend, RelayBackend
else:  # Existing direct-script MCP launcher.
    from backend import Backend, RelayBackend


def line(obj):
    return (json.dumps(obj, ensure_ascii=False, allow_nan=False) + "\n").encode()


def relay(path, req):
    with socket.socket(socket.AF_UNIX) as s:
        s.settimeout(310 if req.get("op") == "call" and req.get("tool") in
                     ("ekran_gorevi", "terminal_calistir") else 19)
        s.connect(path)
        s.sendall(line(req))
        with s.makefile("rb") as f:
            data = f.readline(32769)
            if not data.endswith(b"\n") or len(data) > 32768:
                raise ValueError
            return json.loads(data)


def dispatch(path, method, params, *, backend: Backend | None = None):
    if backend is None:
        backend = RelayBackend(path, relay)
    if method == "initialize":
        version = params.get("protocolVersion")
        return dict(protocolVersion=version if version in ("2024-11-05", "2025-03-26", "2025-06-18",
                    "2025-11-25") else "2025-11-25", capabilities={"tools": {}},
                    serverInfo=dict(name="eller", version="1.0"))
    if method == "ping":
        return {}
    if method == "tools/list":
        return backend.request({"op": "list"})
    if method == "tools/call":
        try:
            r = backend.request(dict(op="call", tool=params["name"], args=params.get("arguments", {})))
        except (OSError, ValueError):
            r = dict(code="missing", data="Laptop bağlı değil veya yanıt vermedi.")
        return dict(isError=r["code"] != "ok", content=[dict(type="text", text=json.dumps(r, ensure_ascii=False))])
    raise LookupError


def main(path):
    while raw := sys.stdin.buffer.readline(65537):
        if len(raw) > 65536 or not raw.endswith(b"\n"):
            return
        response = dict(jsonrpc="2.0", id=None)
        try:
            req = json.loads(raw)
            if not isinstance(req, dict) or req.get("jsonrpc") != "2.0":
                raise ValueError
            if "id" not in req:
                continue
            response["id"] = req["id"]
            response["result"] = dispatch(path, req["method"], req.get("params", {}))
        except OSError:
            response["error"] = dict(code=-32000, message="Laptop bağlantısı yok.")
        except (ValueError, KeyError, TypeError, RecursionError, AttributeError):
            response["error"] = dict(code=-32602, message="Geçersiz istek.")
        except LookupError:
            response["error"] = dict(code=-32601, message="Desteklenmeyen yöntem.")
        sys.stdout.buffer.write(line(response))
        sys.stdout.buffer.flush()


if __name__ == "__main__":
    main(sys.argv[1])
