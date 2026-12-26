"""Corridor sanal masaüstleri: sway üzerinden pencere taşıma ve yerleşim."""
from contextlib import contextmanager
from dataclasses import dataclass
import json
import math
import os
import re
import socket
import struct
import threading
import time

MODES = {"yan": "Yan yana", "alt": "Alt alta", "sekme": "Sekmeli", "izgara": "Izgara"}
PROTECTED = {"org.corridor.home", "corridor-zorin", "corridor-windows"}
NUMBER = re.compile(r"[1-9][0-9]{0,5}")
PENDING = {}
TOGGLE, MOVE = "nop corridor-masaustu", "nop corridor-masaustu-tasi "
HEADER = struct.Struct("<6sII")
LOCK = threading.RLock()


class CoreError(Exception):
    """Kullanıcıya gösterilebilir Türkçe mesaj."""


@dataclass(frozen=True)
class Window:
    id: int
    app_id: str
    title: str
    rect: tuple
    focused: bool = False
    floating: bool = False
    fullscreen: bool = False
    preview: str = ""


@dataclass(frozen=True)
class Desktop:
    number: int
    mode: str
    windows: tuple
    focused: bool = False


@dataclass(frozen=True)
class State:
    desktops: tuple
    focused: str


# --- sway IPC -------------------------------------------------------------

def _recv(sock, size):
    data = b""
    while len(data) < size:
        chunk = sock.recv(size - len(data))
        if not chunk:
            raise OSError("sway kapandı")
        data += chunk
    return data


def _send(sock, kind, body=""):
    raw = body.encode()
    sock.sendall(HEADER.pack(b"i3-ipc", len(raw), kind) + raw)


def _read(sock):
    _, size, kind = HEADER.unpack(_recv(sock, HEADER.size))
    return kind, json.loads(_recv(sock, size))


def _connect(timeout=3):
    sock = socket.socket(socket.AF_UNIX)
    sock.settimeout(timeout)
    try:
        sock.connect(os.environ["SWAYSOCK"])
    except (KeyError, OSError):
        sock.close()
        raise CoreError("Masaüstü yöneticisine ulaşılamadı.") from None
    return sock


def _ask(kind, body=""):
    with _connect() as sock:
        try:
            _send(sock, kind, body)
            return _read(sock)[1]
        except (OSError, ValueError):
            raise CoreError("Masaüstü yöneticisi yanıt vermedi.") from None


def _run(*commands, error="İşlem yapılamadı; pencere kapanmış olabilir."):
    for command in commands:
        if not all(r.get("success") for r in _ask(0, command)):
            raise CoreError(error)


# --- tree → state ---------------------------------------------------------

def _is_window(node):
    return node.get("pid") and not node.get("nodes") and node.get("type") in ("con", "floating_con")


def _app(node):
    return node.get("app_id") or (node.get("window_properties") or {}).get("class") or ""


def _leaves(node, box, out):
    """Tiled windows with boxes from the tree itself: hidden workspaces may report stale rects."""
    kids = node.get("nodes") or []
    if not kids:
        if _is_window(node):
            out.append((node, box))
        return
    x, y, w, h = box
    layout = node.get("layout")
    shares = [max(k.get("percent") or 0, 0) for k in kids]
    total = sum(shares)
    shares = [s / total for s in shares] if total and all(shares) else [1 / len(kids)] * len(kids)
    at = 0.0
    for kid, share in zip(kids, shares):
        if layout == "splith":
            _leaves(kid, (x + w * at, y, w * share, h), out)
        elif layout == "splitv":
            _leaves(kid, (x, y + h * at, w, h * share), out)
        else:
            _leaves(kid, box, out)
        at += share


def _unwrap(node):
    while len(node.get("nodes") or []) == 1 and (node["nodes"][0].get("nodes")):
        node = node["nodes"][0]
    return node


def _mode(workspace):
    root = _unwrap(workspace)
    kids = [_unwrap(k) for k in root.get("nodes") or []]
    layout = root.get("layout")
    if all(not k.get("nodes") for k in kids):
        return {"splith": "yan", "splitv": "alt", "tabbed": "sekme", "stacked": "sekme"}.get(layout, "karisik")
    if layout == "splith" and all(not k.get("nodes") or k.get("layout") == "splitv"
                                  and all(not g.get("nodes") for g in k["nodes"]) for k in kids):
        return "izgara"
    return "karisik"


def _workspaces(node):
    if node.get("type") == "workspace":
        yield node
        return
    for child in node.get("nodes") or []:
        yield from _workspaces(child)


def parse(tree, spaces):
    focused = next((w["name"] for w in spaces if w.get("focused")), "")
    desktops = []
    for ws in _workspaces(tree):
        if not NUMBER.fullmatch(ws.get("name") or ""):
            continue
        area = ws["rect"]
        found = []
        _leaves(ws, (0.0, 0.0, 1.0, 1.0), found)
        rows = [(n, box, False) for n, box in found]
        for node in ws.get("floating_nodes") or []:
            inner = []
            _leaves(node, (0.0, 0.0, 1.0, 1.0), inner)
            r = node["rect"]
            box = ((r["x"] - area["x"]) / max(area["width"], 1), (r["y"] - area["y"]) / max(area["height"], 1),
                   r["width"] / max(area["width"], 1), r["height"] / max(area["height"], 1))
            rows += [(n, box, True) for n, _ in inner]
        windows = tuple(Window(n["id"], _app(n), n.get("name") or _app(n) or "Window",
                               tuple(round(min(max(v, 0.0), 1.0), 4) for v in box),
                               bool(n.get("focused")), floating, bool(n.get("fullscreen_mode")),
                               n.get("foreign_toplevel_identifier") or "")
                        for n, box, floating in rows if _app(n).casefold() not in PROTECTED)
        desktops.append(Desktop(int(ws["name"]), "floating" if any(w.floating for w in windows) else _mode(ws), windows, ws["name"] == focused))
    return State(tuple(sorted(desktops, key=lambda d: d.number)), focused)


def read_state():
    return parse(_ask(4), _ask(1))


def free_number(state):
    used = {d.number for d in state.desktops}
    return next(n for n in range(1, len(used) + 2) if n not in used)


# --- actions --------------------------------------------------------------

def _desktop(state, number):
    for d in state.desktops:
        if d.number == number:
            return d
    raise CoreError(f"{number}. masaüstü artık yok.")


def _window(state, win_id, number):
    for w in _desktop(state, number).windows:
        if w.id == win_id:
            return w
    raise CoreError("Pencere artık bu masaüstünde değil.")


@contextmanager
def _keep_view():
    """Sway may follow a moved window while an overlay has the keyboard; stay on the visible desktop."""
    with LOCK:
        name = next((w["name"] for w in _ask(1) if w.get("focused")), None)
        try:
            yield
        finally:
            if name and name != next((w["name"] for w in _ask(1) if w.get("focused")), None):
                _ask(0, "workspace --no-auto-back-and-forth " + json.dumps(name))


def _number(value):
    if type(value) is not int or not NUMBER.fullmatch(str(value)):
        raise CoreError("Geçersiz masaüstü numarası.")
    return value


def _crit(win_id, number):
    # Bind every action to the window and its desktop, in case something moved meanwhile.
    return f'[con_id={int(win_id)} workspace="^{int(number)}$"]'


def move_window(win_id, source, target):
    _number(target)
    with _keep_view():
        state = read_state()
        win = _window(state, win_id, _number(source))
        if source == target:
            return
        if win.fullscreen:
            _run(_crit(win_id, source) + " fullscreen disable")
        _run(f"{_crit(win_id, source)} move --no-auto-back-and-forth container to workspace number {target}")


def rectangles(area, count, mode):
    x, y, width, height = (area[k] for k in ("x", "y", "width", "height"))
    cols = {"yan": count, "alt": 1}.get(mode, math.ceil(math.sqrt(count)))
    rows = math.ceil(count / cols)
    for i in range(count):
        if mode == "sekme":
            step = min(32, height // (2 * count))
            yield x, y + step*i, width, height - step*(count-1)
            continue
        r, c = divmod(i, cols)
        n = min(cols, count - r*cols)
        left, top = width*c//n, height*r//rows
        yield x+left, y+top, width*(c+1)//n-left, height*(r+1)//rows-top


def set_mode(desktop, mode):
    if mode not in MODES:
        raise CoreError("Bilinmeyen duruş.")
    with _keep_view():
        d = _desktop(read_state(), _number(desktop))
        if not d.focused:
            PENDING[desktop] = mode
            return
        PENDING.pop(desktop, None)
        if not d.windows:
            return
        for w in d.windows:
            crit = _crit(w.id, desktop)
            if w.fullscreen:
                _run(crit + " fullscreen disable")
            if not w.floating:
                _run(crit + " floating enable")
        ws = next((s for s in _workspaces(_ask(4)) if s.get("name") == str(desktop)), None)
        if not ws:
            raise CoreError("Masaüstü kapandı.")
        nodes = {n["id"]: n for n in ws["floating_nodes"]}
        for w, (x, y, width, height) in zip(d.windows, rectangles(ws["rect"], len(d.windows), mode)):
            if w.id not in nodes or not any(s.get("focused") and s["name"] == str(desktop) for s in _ask(1)):
                raise CoreError("Masaüstü değişti.")
            node = nodes[w.id]
            client = node.get("window_rect") or node["rect"]
            dw = node["rect"]["width"] - client["width"]
            dh = node["rect"]["height"] - client["height"]
            crit = _crit(w.id, desktop)
            _run(f"{crit} resize set width {max(1,width-dw)} px height {max(1,height-dh)} px, "
                 f"move absolute position {x} px {y} px")


def _apply_pending():
    with LOCK:
        if PENDING:
            spaces = _ask(1)
            for n in list(PENDING):
                space = next((s for s in spaces if s["name"] == str(n)), None)
                if not space:
                    del PENDING[n]
                elif space.get("focused"):
                    set_mode(n, PENDING[n])


def go(desktop):
    with LOCK:
        _run(f"workspace --no-auto-back-and-forth number {_number(desktop)}", "mode default")
        _apply_pending()


def focus_window(win_id, desktop):
    with LOCK:
        _window(read_state(), win_id, _number(desktop))
        go(desktop)
        _run(f"{_crit(win_id, desktop)} focus")


def close_window(win_id, desktop):
    with LOCK:
        _window(read_state(), win_id, _number(desktop))
        _run(f"{_crit(win_id, desktop)} kill")


# --- keys and events ------------------------------------------------------

def bindings():
    """Runtime shortcuts; sway.conf in the image is read-only."""
    keys = {"Mod4+Tab": TOGGLE}
    for n in range(1, 10):
        keys[f"Mod4+{n}"] = f"workspace --no-auto-back-and-forth number {n}"
        keys[f"Mod4+Shift+{n}"] = f"{MOVE}{n}"
    return keys


def bind():
    """Runtime bindings go to the active mode, so wait until no door has the keyboard."""
    if _ask(12).get("name") != "default":
        return False
    for key, command in bindings().items():
        _ask(0, f"bindsym --no-repeat {key} {command}")
    return True


def move_focused(target):
    with LOCK:
        state = read_state()
        for d in state.desktops:
            if d.focused:
                for w in d.windows:
                    if w.focused:
                        return move_window(w.id, d.number, target)


def _listen(callback):
    while True:
        try:
            with _connect(None) as sock:
                bound = bind()
                _send(sock, 2, '["window","workspace","binding","tick","mode"]')
                _read(sock)
                callback("change")
                while True:
                    kind, event = _read(sock)
                    kind &= 0x7FFFFFFF
                    if not bound or kind == 0 and event.get("change") == "reload":
                        bound = bind()
                    if kind == 5:
                        command = (event.get("binding") or {}).get("command") or ""
                    elif kind == 7:
                        command = event.get("payload") or ""
                    else:
                        if kind == 0:
                            _apply_pending()
                        callback("change")
                        continue
                    if command == TOGGLE:
                        callback("toggle")
                    elif command.startswith(MOVE) and NUMBER.fullmatch(command[len(MOVE):]):
                        try:
                            move_focused(int(command[len(MOVE):]))
                        except CoreError:
                            pass
        except (CoreError, OSError, ValueError):
            time.sleep(1)


def subscribe(callback):
    thread = threading.Thread(target=_listen, args=(callback,), daemon=True)
    thread.start()
    return thread
