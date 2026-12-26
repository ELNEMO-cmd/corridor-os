#!/usr/bin/env python3
"""Host-side UI Automation bridge for the Windows door (prototype).

Runs as root on the laptop. The guest runs uiad.ps1 in the interactive session
(scheduled task, user corridor) which answers C:\\corridor-uia\\req.txt with a
UIA dump in resp.txt. This daemon exposes it on /run/corridor-uia/uia.sock.
Protocol: one JSON line in, one JSON line out.
  {"op":"find","label":"RESET PROGRAM","title":"CPU Simulator"}
  -> {"ok":true,"gw":1920,"gh":1200,"matches":[{"name":..,"cx":..,"cy":..,"w":..,"h":..,"type":..}]}
  {"op":"dump","title":"CPU Simulator"} -> {"ok":true,"gw":..,"gh":..,"elements":[...]}
  {"op":"input","id":"unique-id","cmd":"click 933 960"}
  -> {"id":"unique-id","ok":true,"status":"completed","detail":"ok"}
  {"op":"input_result","id":"unique-id"} reads the result WITHOUT sending input.
  {"op":"observe","x":933,"y":960} reads fresh focus/Value/Text using UIA.
"""
import base64, grp, json, os, random, re, socket, sys, time, uuid, unicodedata

QGA = "/run/corridor/windows.qga"
SOCK = "/run/corridor-uia/uia.sock"
REQ_TMP = "C:\\corridor-uia\\req.tmp"
REQ = "C:\\corridor-uia\\req.txt"
RESP = "C:\\corridor-uia\\resp.txt"
INP = "C:\\corridor-uia\\inp.txt"
INP_OUT = "C:\\corridor-uia\\inp.out"


def q(cmd, args=None, t=15):
    s = socket.socket(socket.AF_UNIX); s.settimeout(t); s.connect(QGA)
    buf = b""

    def line():
        nonlocal buf
        while b"\n" not in buf:
            chunk = s.recv(1 << 20)
            if not chunk:
                raise RuntimeError("QGA EOF")
            buf += chunk
        raw, _, buf = buf.partition(b"\n")
        return raw

    try:
        # Drop stale replies left by an earlier, timed-out client (see bridge.QGA.call).
        token = random.randint(1, 2**31 - 1)
        s.sendall(json.dumps({"execute": "guest-sync", "arguments": {"id": token}}).encode() + b"\n")
        while True:
            try:
                if json.loads(line().lstrip(b"\xff")).get("return") == token:
                    break
            except ValueError:
                pass
        s.sendall(json.dumps({"execute": cmd, **({"arguments": args} if args else {})}).encode() + b"\n")
        return json.loads(line())
    finally:
        s.close()


def put(path, data, deadline=None):
    # The daemon claims req.txt as soon as it exists.
    target = REQ_TMP if path == REQ else path
    h = input_call(deadline, "guest-file-open", {"path": target, "mode": "wb"})["return"]
    try:
        written = input_call(deadline, "guest-file-write", {"handle": h, "buf-b64": base64.b64encode(data).decode()})["return"]
        if written.get("count") != len(data):
            raise RuntimeError("short mailbox write")
    finally:
        close_handle(h)
    if path == REQ:
        _, code = run_mailbox_command(f"move /y {REQ_TMP} {REQ}", deadline)
        if code != 0:
            raise RuntimeError("mailbox move failed")


def get(path):
    r = q("guest-file-open", {"path": path, "mode": "rb"})
    if "error" in r: return None
    h = r["return"]; out = b""
    try:
        while True:
            c = q("guest-file-read", {"handle": h, "count": 1 << 20})["return"]
            out += base64.b64decode(c["buf-b64"])
            if c["eof"]: break
    finally:
        close_handle(h)
    return out.decode("utf-8-sig", "replace")


def rm(path, timeout=5):
    """Delete a mailbox file and WAIT until the guest command has finished.

    guest-exec only starts the command: returning before it exits let dump() read
    the previous request's resp.txt (live test: empty tree in 93 ms) or let a late
    `del` remove the fresh answer. Not finishing in time is an error, never ignored.
    """
    r, code = run_mailbox_command("del /q " + path, time.monotonic() + timeout)
    if code != 0:
        probe = q("guest-file-open", {"path": path, "mode": "rb"})
        if "error" not in probe:
            close_handle(probe["return"])
            raise RuntimeError("mailbox delete failed")
    return r


def run_mailbox_command(command, deadline):
    if deadline is None:
        deadline = time.monotonic() + 5
    r = input_call(deadline, "guest-exec", {"path": "C:\\Windows\\System32\\cmd.exe", "arg": ["/c", command]})
    pid = r.get("return", {}).get("pid")
    if pid is None:
        raise RuntimeError("mailbox command not started")
    while True:
        st = input_call(deadline, "guest-exec-status", {"pid": pid}).get("return", {})
        if st.get("exited"):
            return r, st.get("exitcode")
        time.sleep(0.03)


def dump(title, timeout=15):
    title = re.sub(r"[^\w .:()-]", "", title or "")[:60]
    rm(RESP)
    # Never write an empty request: a 0-byte req.txt is answered with "ERR ... null-valued
    # expression" by deployed uiad versions (live Windows test). One space trims to "".
    put(REQ, (title or " ").encode())
    t0 = time.time()
    while time.time() - t0 < timeout:
        r = get(RESP)
        if r: return r
        time.sleep(0.05)
    raise TimeoutError("uiad cevap vermedi")


def parse(text):
    wins, els, gw, gh = [], [], 1920, 1200
    cur = None
    for line in text.splitlines():
        p = line.split("|")
        if p[0] == "WIN" and len(p) >= 3:
            try: rect = [int(float(v)) for v in p[-1].split(",")]
            except ValueError: continue
            if p[1] == "Program Manager": gw, gh = rect[2], rect[3]
            cur = p[1]; wins.append(dict(name=p[1], rect=rect))
        elif p[0] == "EL" and len(p) >= 4:
            try: x, y, w, h = [int(float(v)) for v in p[-2].split(",")]
            except ValueError: continue
            if w <= 0 or h <= 0 or x < -10000 or y < -10000: continue
            els.append(dict(name="|".join(p[1:-2]), cx=x + w // 2, cy=y + h // 2, w=w, h=h, type=p[-1].replace("ControlType.", ""), win=cur))
    return gw, gh, wins, els


def norm(s):
    folded = unicodedata.normalize("NFKC", s.casefold()).replace("\u0307", "")
    return re.sub(r"[\W_]+", " ", folded).strip()


def valid_input(cmd):
    if not isinstance(cmd, str):
        return False
    if cmd.startswith("text "):
        text = cmd[5:]
        return 0 < len(text) <= 2000 and not any(
            (ord(c) < 32 and c not in "\r\n\t") or 127 <= ord(c) <= 159
            or 0xD800 <= ord(c) <= 0xDFFF for c in text)
    if any(ord(c) < 32 or 127 <= ord(c) <= 159 for c in cmd):
        return False
    match = re.fullmatch(r"(?:click|dclick) ([0-9]{1,4}) ([0-9]{1,4})", cmd)
    if match:
        return all(int(v) <= 4000 for v in match.groups())
    match = re.fullmatch(r"pointer ([0-9]{1,4}) ([0-9]{1,4}) (left|right|middle) ([1-3])", cmd)
    if match:
        return all(int(v) <= 4000 for v in match.groups()[:2])
    match = re.fullmatch(r"(scroll|drag) ([0-9]{1,4}) ([0-9]{1,4}) (-?[0-9]{1,4}) (-?[0-9]{1,4})", cmd)
    if match:
        op, x, y, a, b = match.groups()
        return int(x) <= 4000 and int(y) <= 4000 and (all(abs(int(v)) <= 1200 for v in (a,b)) if op == "scroll" else all(0 <= int(v) <= 4000 for v in (a,b)))
    return cmd.startswith("keys ") and 0 < len(cmd[5:]) <= 200


# IDs stay reserved even when publication/acknowledgement is uncertain.
INPUTS = {}
PENDING = None
PROTO = 4  # bump with any incompatible change to the socket protocol; assistant-rs/src/uia.rs must match
PENDING_AT = 0.0


def valid_id(value):
    return isinstance(value, str) and re.fullmatch(r"[a-zA-Z0-9-]{1,80}", value) is not None


def input_budget(cmd):
    # Legacy chords retain their budget; Unicode packets need no per-character sleeps.
    unit_delay = 0.12 if cmd.startswith("keys ") else 0.002 if cmd.startswith("text ") else 0
    return 5 + (len(cmd[5:].encode("utf-16-le")) // 2 * unit_delay if unit_delay else 0)


def input_reply(request_id, status, detail):
    return dict(id=request_id, ok=status == "completed", status=status, detail=detail)


def close_handle(handle):
    """Close a QGA file handle with its own short budget.

    Cleanup used the caller's deadline; once it had expired input_call() raised before
    sending the close, the handle stayed open inside qemu-ga and req.txt remained locked
    ("used by another process") until qemu-ga restarted: every later Windows request
    failed (seen live). Closing has no UI side effect, so it may outlive the deadline.
    """
    try:
        q("guest-file-close", {"handle": handle}, t=5)
    except Exception:
        pass


def input_call(deadline, command, args):
    if deadline is None:
        return q(command, args)
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        raise TimeoutError()
    return q(command, args, t=remaining)


def read_input_result(request_id, deadline):
    path = "C:\\corridor-uia\\result-" + request_id + ".json"
    reply = input_call(deadline, "guest-file-open", {"path": path, "mode": "rb"})
    if "return" not in reply:
        return input_reply(request_id, "uncertain", "girdi sonucu belirsiz; yeniden gönderilmedi")
    handle = reply["return"]
    try:
        reply = input_call(deadline, "guest-file-read", {"handle": handle, "count": 4096})
        try:
            answer = json.loads(base64.b64decode(reply["return"]["buf-b64"]).decode("utf-8-sig"))
        except (ValueError, UnicodeError):
            answer = {}  # A partially written 'started' claim remains uncertain.
    finally:
        close_handle(handle)
    if isinstance(answer, dict) and answer.get("id") == request_id and answer.get("status") in ("completed", "failed"):
        status = answer["status"]
        return input_reply(request_id, status, "ok" if status == "completed" else "konuk girdiyi reddetti")
    return input_reply(request_id, "uncertain", "girdi sonucu belirsiz; yeniden gönderilmedi")


def input_result(request_id, timeout=2):
    global PENDING, PENDING_AT
    if not valid_id(request_id):
        return input_reply(None, "failed", "geçersiz istek kimliği")
    if INPUTS.get(request_id, {}).get("status") in ("completed", "failed"):
        return INPUTS[request_id]
    try:
        result = read_input_result(request_id, time.monotonic() + timeout)
    except Exception:
        result = input_reply(request_id, "uncertain", "girdi sonucu belirsiz; yeniden gönderilmedi")
    INPUTS[request_id] = result
    if PENDING == request_id and result["status"] in ("completed", "failed"):
        PENDING = None
    return result


def guest_input(cmd, request_id):
    global PENDING, PENDING_AT
    if not valid_id(request_id) or not valid_input(cmd):
        return input_reply(request_id, "failed", "geçersiz girdi komutu veya kimliği")
    if request_id in INPUTS:
        return input_result(request_id)  # Read only: never publish the same ID again.
    if PENDING is not None and time.monotonic() - PENDING_AT > 45:
        PENDING = None  # guest is serial and IDs are never replayed: a stale uncertain input must not block new ones
    if PENDING is not None:
        input_result(PENDING)
        if PENDING is not None:
            return input_reply(request_id, "uncertain", "önceki girdi belirsiz; yeni girdi gönderilmedi")
    deadline = time.monotonic() + input_budget(cmd)
    # Reserve BEFORE any QGA call: even a lost write response cannot cause a retry.
    INPUTS[request_id] = input_reply(request_id, "uncertain", "girdi sonucu belirsiz; yeniden gönderilmedi")
    PENDING = request_id
    PENDING_AT = time.monotonic()
    try:
        # A durable guest claim survives a host bridge restart.
        previous = read_input_result(request_id, deadline)
        if previous["status"] != "uncertain":
            INPUTS[request_id] = previous
            PENDING = None
            return previous
        # Any existing result, including 'started', forbids replay.
        path = "C:\\corridor-uia\\result-" + request_id + ".json"
        existing = input_call(deadline, "guest-file-open", {"path": path, "mode": "rb"})
        if "return" in existing:
            close_handle(existing["return"])
            return INPUTS[request_id]
        # Do not overwrite another request left in the mailbox after a restart.
        existing = input_call(deadline, "guest-file-open", {"path": INP, "mode": "rb"})
        if "return" in existing:
            close_handle(existing["return"])
            return INPUTS[request_id]
        handle = input_call(deadline, "guest-file-open", {"path": INP, "mode": "wb"})["return"]
        try:
            data = json.dumps(dict(id=request_id, cmd=cmd), ensure_ascii=False).encode("utf-8")
            written = input_call(deadline, "guest-file-write", {"handle": handle, "buf-b64": base64.b64encode(data).decode()})["return"]
            if written.get("count") != len(data):
                raise RuntimeError("eksik yazım")
        finally:
            close_handle(handle)
        while time.monotonic() < deadline:
            result = read_input_result(request_id, deadline)
            if result["status"] in ("completed", "failed"):
                INPUTS[request_id] = result
                PENDING = None
                return result
            time.sleep(min(0.05, max(0, deadline - time.monotonic())))
    except Exception:
        pass  # No command text or guest exception can leak into the reply.
    return INPUTS[request_id]


def observe(req):
    timeout_ms = req.get("timeout_ms", 3000)
    if type(timeout_ms) is not int or not 1 <= timeout_ms <= 3000:
        return dict(ok=False)
    request_id = uuid.uuid4().hex
    deadline = time.monotonic() + timeout_ms / 1000
    payload = dict(id=request_id)
    if "x" in req and "y" in req:
        x, y = req["x"], req["y"]
        if type(x) is not int or type(y) is not int or not (0 <= x <= 4000 and 0 <= y <= 4000):
            return dict(ok=False)
        payload.update(x=x, y=y)
    path = "C:\\corridor-uia\\observe-" + request_id + ".json"
    try:
        put(REQ, ("OBSERVE:" + json.dumps(payload)).encode(), deadline)
        while time.monotonic() < deadline:
            result = input_call(deadline, "guest-file-open", {"path": path, "mode": "rb"})
            if "return" in result:
                handle = result["return"]
                try:
                    result = input_call(deadline, "guest-file-read", {"handle": handle, "count": 262144})["return"]
                    answer = json.loads(base64.b64decode(result["buf-b64"]).decode("utf-8-sig"))
                finally:
                    close_handle(handle)
                if isinstance(answer, dict) and answer.get("id") == request_id and answer.get("ok") is True:
                    if answer.get("is_password") is True:
                        for key in ("value", "text", "selection_start", "selection_end"):
                            answer[key] = None
                    # Snapshot text is transient; do not retain successful observations.
                    try:
                        input_call(deadline, "guest-exec", {"path": "C:\\Windows\\System32\\cmd.exe",
                                   "arg": ["/c", "del /q " + path]})
                    except Exception:
                        pass
                    return answer
                return dict(ok=False)
            time.sleep(min(0.05, max(0, deadline - time.monotonic())))
    except Exception:
        pass
    return dict(ok=False)


def screenshot(req):
    """Capture inside the existing interactive uiad session, without host focus."""
    request_id = uuid.uuid4().hex
    path = "C:\\corridor-uia\\screen-" + request_id + ".png"
    deadline = time.monotonic() + 12
    handle = None
    try:
        put(REQ, ("SCREENSHOT:" + request_id).encode(), deadline)
        while time.monotonic() < deadline:
            reply = input_call(deadline, "guest-file-open", {"path": path, "mode": "rb"})
            if "return" in reply:
                handle = reply["return"]
                out = bytearray()
                while True:
                    chunk = input_call(deadline, "guest-file-read", {"handle": handle, "count": 192 * 1024})["return"]
                    out.extend(base64.b64decode(chunk["buf-b64"], validate=True))
                    if len(out) > 16 * 1024 * 1024:
                        raise ValueError("screenshot limit")
                    if chunk.get("eof"):
                        break
                return dict(ok=True, png=base64.b64encode(out).decode())
            time.sleep(.05)
    except Exception:
        return dict(ok=False)
    finally:
        if handle is not None:
            try:
                close_handle(handle)
            except Exception:
                pass
        try:
            input_call(deadline, "guest-exec", {"path": "C:\\Windows\\System32\\cmd.exe", "arg": ["/c", "del /q " + path]})
        except Exception:
            pass
    return dict(ok=False)


def handle(req):
    if req.get("op") == "screenshot":
        return screenshot(req)
    if req.get("op") == "observe":
        return observe(req)
    if req.get("op") == "input":
        return guest_input(req.get("cmd"), req.get("id"))
    if req.get("op") == "input_result":
        return input_result(req.get("id"))
    if req.get("op") == "fit":
        # Move windows that stick out of the guest screen back into view.
        gw = int(req.get("gw", 1920))
        rm(RESP); put(REQ, ("FIT:%d" % gw).encode())
        t0 = time.time()
        while time.time() - t0 < 10:
            r = get(RESP)
            if r: return dict(ok=True, moved=r.count("MOVED"), detail=r.strip()[:300])
            time.sleep(0.05)
        return dict(ok=False, error="zaman aşımı")
    if req.get("op") == "restore":
        title = re.sub(r"[^\w .:()-]", "", req.get("title", ""))[:60]
        rm(RESP); put(REQ, ("RESTORE:" + title).encode())
        t0 = time.time()
        while time.time() - t0 < 10:
            r = get(RESP)
            if r: return dict(ok="RESTORED" in r, detail=r.strip()[:200])
            time.sleep(0.05)
        return dict(ok=False, error="zaman aşımı")
    task = req.get("task", "") if isinstance(req.get("task", ""), str) else ""
    title = req.get("title", "")
    gw, gh, wins, els = parse(dump(title))
    if not title and task:
        # Generic: pick the window whose name shares the most words with the task, then limit to it.
        words = set(norm(task).split())
        def score(w):
            if w["name"] in ("Program Manager", "Taskbar"): return 0
            return sum(1 for t in set(norm(w["name"]).split()) if len(t) >= 4 and t in words)
        best = max(wins, key=score, default=None)
        if best and score(best) > 0:
            els = [e for e in els if e["win"] == best["name"]]
            inferred = best["name"]
        else:
            inferred = None
    else:
        inferred = None
    if req.get("op") == "dump":
        return dict(ok=True, gw=gw, gh=gh, windows=wins, elements=els[:400])
    els = [e for e in els if e.get("enabled", True) and not e.get("offscreen", False)
           and 0 <= e["cx"] < gw and 0 <= e["cy"] < gh]
    label = norm(req.get("label", ""))
    if label and task and not any(label == norm(e["name"]) or (len(label) >= 3 and label in norm(e["name"])) for e in els):
        label = ""  # label was a wrapper phrase (e.g. the uppercase prefix), not a control: match from the task text
    if not label and task:
        # No explicit label: the longest control name that occurs as whole words in the task.
        text = " " + norm(task) + " "
        skip_types = {"Window", "TitleBar", "Pane", "Document"}
        wtok = set(norm(inferred or "").split()) | set(norm(title).split())
        cand = [e for e in els if len(norm(e["name"])) >= 3 and (" " + norm(e["name"]) + " ") in text
                and e["type"] not in ("Window", "TitleBar") and norm(e["name"]) not in wtok]
        cand.sort(key=lambda e: (e["type"] == "Text", -len(norm(e["name"]))))
        return dict(ok=True, gw=gw, gh=gh, exact=len(cand) == 1, inferred=inferred, matches=cand[:5])
    if not label: return dict(ok=False, error="label gerekli")
    exact = [e for e in els if norm(e["name"]) == label]
    near = [e for e in els if label and (label in norm(e["name"]) or norm(e["name"]) in label) and len(norm(e["name"])) >= 3] if not exact else []
    return dict(ok=True, gw=gw, gh=gh, exact=len(exact) == 1, matches=(exact or near)[:5])


def watchdog():
    """Keep the guest daemons alive (inpd/uiad die on taskkill or session change)."""
    ps = ("foreach($p in @(@('inp.ps1','inpd'),@('uiad.ps1','uiad'))){"
          r"""$script=[regex]::Escape('C:\Users\corridor\'+$p[0]);"""
          r"""$pattern='(?:^|\s)-File\s+(?:"'+$script+'"|'+$script+')(?:\s|$)';"""
          "if(-not (Get-CimInstance Win32_Process -Filter \"Name='powershell.exe'\" | ? {$_.ProcessId -ne $PID -and $_.CommandLine -match $pattern})){"
          "schtasks /run /tn $p[1] | Out-Null}}")
    while True:
        time.sleep(45)
        try:
            q("guest-exec", {"path": "C:\\Windows\\System32\\WindowsPowerShell\\v1.0\\powershell.exe",
                             "arg": ["-NoProfile", "-Command", ps]}, t=5)
        except Exception:
            pass


def main():
    import threading
    threading.Thread(target=watchdog, daemon=True).start()
    os.makedirs(os.path.dirname(SOCK), exist_ok=True)
    if os.path.exists(SOCK): os.unlink(SOCK)
    srv = socket.socket(socket.AF_UNIX); srv.bind(SOCK)
    os.chmod(SOCK, 0o660); os.chown(SOCK, 0, grp.getgrnam("corridor").gr_gid)
    os.chmod(os.path.dirname(SOCK), 0o750); os.chown(os.path.dirname(SOCK), 0, grp.getgrnam("corridor").gr_gid)
    srv.listen(4)
    while True:
        c, _ = srv.accept()
        try:
            c.settimeout(25)
            with c.makefile() as stream:
                line = stream.readline(32768)
            try: out = handle(json.loads(line))
            except Exception as e: out = dict(ok=False, error=str(e)[:120])
            if isinstance(out, dict): out["proto"] = PROTO
            c.sendall((json.dumps(out, ensure_ascii=False) + "\n").encode())
        except (OSError, UnicodeDecodeError):
            pass
        finally: c.close()


if __name__ == "__main__": main()
