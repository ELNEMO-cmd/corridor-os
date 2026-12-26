"""Output-scoped wlr virtual pointer. Ordinary Wayland user permissions.

Uses the public wlr-virtual-pointer-unstable-v1 protocol, version 2. Binding
the exact captured wl_output avoids guessed scaling and multi-monitor offsets.
"""
import ctypes as C
from ctypes.util import find_library
import time

from freefall_keyboard import Interface, IP, Message


def execute(cmd, frame):
    wl = C.CDLL(find_library("wayland-client"))
    p, u, i = C.c_void_p, C.c_uint32, C.c_int32

    def api(name, result, *args):
        fn = getattr(wl, name)
        fn.restype, fn.argtypes = result, list(args)
        return fn

    marshal = api("wl_proxy_marshal_flags", p, p, u, IP, u, u)
    connect = api("wl_display_connect", p, C.c_char_p)
    disconnect = api("wl_display_disconnect", None, p)
    roundtrip = api("wl_display_roundtrip", C.c_int, p)
    listen = api("wl_proxy_add_listener", C.c_int, p, C.POINTER(p), p)
    destroy_proxy = api("wl_proxy_destroy", None, p)
    seat_interface = Interface.in_dll(wl, "wl_seat_interface")
    output_interface = Interface.in_dll(wl, "wl_output_interface")
    registry_interface = Interface.in_dll(wl, "wl_registry_interface")
    methods = (Message * 9)(*[Message(name.encode(), sig.encode(), None) for name, sig in (
        ("motion", "uff"), ("motion_absolute", "uuuuu"), ("button", "uuu"), ("axis", "uuf"),
        ("frame", ""), ("axis_source", "u"), ("axis_stop", "uu"), ("axis_discrete", "uufi"), ("destroy", ""))])
    pointer_interface = Interface(b"zwlr_virtual_pointer_v1", 2, 9, methods, 0, None)
    create_types = (IP * 2)(C.pointer(seat_interface), C.pointer(pointer_interface))
    output_types = (IP * 3)(C.pointer(seat_interface), C.pointer(output_interface), C.pointer(pointer_interface))
    manager_methods = (Message * 3)(Message(b"create_virtual_pointer", b"?on", create_types),
        Message(b"destroy", b"", None), Message(b"create_virtual_pointer_with_output", b"2?o?on", output_types))
    manager_interface = Interface(b"zwlr_virtual_pointer_manager_v1", 2, 3, manager_methods, 0, None)
    display = connect(None)
    if not display:
        raise RuntimeError("Wayland işaretçi bağlantısı kurulamadı.")
    registry = seat = manager = pointer = None
    outputs = []
    keep = []
    names = {}
    down = set()
    try:
        registry = marshal(display, 1, C.byref(registry_interface), 1, 0, p())
        found = {}

        def listen_output(proxy):
            signatures = [
                (p, p, i, i, i, i, i, C.c_char_p, C.c_char_p, i),
                (p, p, u, i, i, i), (p, p), (p, p, i),
                (p, p, C.c_char_p), (p, p, C.c_char_p)]
            callbacks = []
            for idx, signature in enumerate(signatures):
                fn = (lambda data, output, name: names.__setitem__(output, name.decode())) if idx == 4 else (lambda *_: None)
                callbacks.append(C.CFUNCTYPE(None, *signature)(fn))
            listener = (p * 6)(*[C.cast(cb, p) for cb in callbacks])
            keep.extend([callbacks, listener])
            if listen(proxy, listener, None) < 0:
                raise RuntimeError("Ekran protokolü okunamadı.")

        def global_(data, reg, name, interface, version):
            if interface == b"wl_seat" and "seat" not in found:
                found["seat"] = marshal(reg, 0, C.byref(seat_interface), 1, 0,
                                         u(name), C.c_char_p(interface), u(1), p())
            elif interface == b"zwlr_virtual_pointer_manager_v1" and version >= 2:
                found["manager"] = marshal(reg, 0, C.byref(manager_interface), 2, 0,
                                            u(name), C.c_char_p(interface), u(2), p())
            elif interface == b"wl_output" and version >= 4:
                output = marshal(reg, 0, C.byref(output_interface), 4, 0,
                                 u(name), C.c_char_p(interface), u(4), p())
                outputs.append(output)
                listen_output(output)

        callbacks = [C.CFUNCTYPE(None, p, p, u, C.c_char_p, u)(global_),
                     C.CFUNCTYPE(None, p, p, u)(lambda *_: None)]
        listener = (p * 2)(*[C.cast(cb, p) for cb in callbacks])
        keep.extend([callbacks, listener])
        listen(registry, listener, None)
        roundtrip(display)
        roundtrip(display)
        seat, manager = found.get("seat"), found.get("manager")
        selected = next((proxy for proxy, name in names.items() if name == frame.label), None)
        if not seat or not manager or not selected:
            raise RuntimeError("Yakalanan ekran için sanal işaretçi oluşturulamadı.")
        pointer = marshal(manager, 2, C.byref(pointer_interface), 2, 0, p(seat), p(selected), p())
        roundtrip(display)
        time.sleep(.1)

        def send(op, *args):
            marshal(pointer, op, None, 2, 0, *args)

        def stamp():
            return u(int(time.monotonic() * 1000) & 0xffffffff)

        def motion(x, y):
            if not (0 <= x < frame.width and 0 <= y < frame.height):
                raise ValueError("İşaretçi ekranın dışında.")
            send(1, stamp(), u(round(x)), u(round(y)), u(frame.width), u(frame.height))
            send(4)
            roundtrip(display)

        def button(code, pressed):
            (down.add if pressed else down.discard)(code)
            send(2, stamp(), u(code), u(int(pressed)))
            send(4)
            roundtrip(display)

        a = cmd.args
        guest = getattr(cmd, "guest", None)
        if guest:
            # Konuk (Looking Glass + virtio-mouse): mutlak olay iletilmez. İmleci (0,0)'a
            # sıfırla, sabit kazançla göreli git. Windows işaretçi ivmesi KAPALI olmalı.
            pos = [0.0, 0.0]

            def rel(dx, dy):
                send(0, stamp(), i(round(dx * 256)), i(round(dy * 256)))
                send(4)
                roundtrip(display)
                time.sleep(.004)

            def guest_motion(x, y, reset=True):
                if not (0 <= x < frame.width and 0 <= y < frame.height):
                    raise ValueError("İşaretçi ekranın dışında.")
                if reset:
                    for _ in range(int(guest["h"] / guest["gain"] / 100) + 2):
                        rel(-100, -100)
                    for _ in range(int((guest["w"] - guest["h"]) / guest["gain"] / 100) + 2):
                        rel(-100, 0)
                    pos[:] = [0.0, 0.0]
                ux = (x * guest["w"] / frame.width - pos[0]) / guest["gain"]
                uy = (y * guest["h"] / frame.height - pos[1]) / guest["gain"]
                steps = max(1, int(max(abs(ux), abs(uy)) / 100) + 1)
                sx = sy = 0
                for n in range(1, steps + 1):
                    tx, ty = round(ux * n / steps), round(uy * n / steps)
                    rel(tx - sx, ty - sy)
                    sx, sy = tx, ty
                pos[0] += sx * guest["gain"]
                pos[1] += sy * guest["gain"]
                time.sleep(.05)

            motion = guest_motion
            if cmd.verb == "drag":
                guest_motion(a["x1"], a["y1"])
                button(272, True)
                time.sleep(.05)
                for n in range(1, 13):
                    guest_motion(a["x1"] + (a["x2"]-a["x1"])*n/12, a["y1"] + (a["y2"]-a["y1"])*n/12, reset=False)
                    time.sleep(.02)
                button(272, False)
                return
        if cmd.verb == "drag" and not guest:
            motion(a["x1"], a["y1"])
            button(272, True)
            for n in range(1, 13):
                motion(a["x1"] + (a["x2"]-a["x1"])*n/12, a["y1"] + (a["y2"]-a["y1"])*n/12)
                time.sleep(.02)
            button(272, False)
        else:
            motion(a["x"], a["y"])
            if cmd.verb in {"click", "double"}:
                code = {"left": 272, "right": 273, "middle": 274}[a.get("button", "left")]
                for _ in range(2 if cmd.verb == "double" else a["count"]):
                    button(code, True)
                    time.sleep(.04)
                    button(code, False)
                    time.sleep(.08)
            elif cmd.verb == "scroll":
                send(5, u(0))  # wheel axis source
                for axis, delta in ((0, a["dy"]), (1, a["dx"])):
                    if delta:
                        send(3, stamp(), u(axis), i(round(min(800, max(-800, delta))*256)))
                send(4)
                roundtrip(display)
    finally:
        if pointer:
            for code in down:
                marshal(pointer, 2, None, 2, 0, u(0), u(code), u(0))
            marshal(pointer, 4, None, 2, 0)
            roundtrip(display)
            marshal(pointer, 8, None, 2, 1)
            roundtrip(display)
        if manager:
            marshal(manager, 1, None, 2, 1)
        for proxy in outputs + [seat, registry]:
            if proxy:
                destroy_proxy(proxy)
        disconnect(display)
