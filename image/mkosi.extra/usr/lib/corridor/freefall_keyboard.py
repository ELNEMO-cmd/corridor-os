"""Wayland virtual keyboard using a normal XKB map and physical key codes.

wtype's synthetic maps are suitable for Unicode text, but can assign 'a'
the physical Escape code. GTK/Chromium shortcuts then use the wrong key.
This implements zwp_virtual_keyboard_v1 with libwayland and libxkbcommon;
no uinput, daemon, root privileges or additional Python package is needed.
Protocol: https://github.com/atx/wtype/blob/master/protocol/virtual-keyboard-unstable-v1.xml
"""
import ctypes as C
from ctypes.util import find_library
import os
import time


class Interface(C.Structure):
    pass


IP = C.POINTER(Interface)


class Message(C.Structure):
    _fields_ = [("name", C.c_char_p), ("signature", C.c_char_p), ("types", C.POINTER(IP))]


Interface._fields_ = [("name", C.c_char_p), ("version", C.c_int), ("method_count", C.c_int),
                     ("methods", C.POINTER(Message)), ("event_count", C.c_int), ("events", C.POINTER(Message))]


def press(keys, text=None):
    wl = C.CDLL(find_library("wayland-client"))
    xkb = C.CDLL(find_library("xkbcommon"))
    ptr = C.c_void_p
    u = C.c_uint32

    def api(lib, name, result, *args):
        fn = getattr(lib, name)
        fn.restype, fn.argtypes = result, list(args)
        return fn

    connect = api(wl, "wl_display_connect", ptr, C.c_char_p)
    disconnect = api(wl, "wl_display_disconnect", None, ptr)
    roundtrip = api(wl, "wl_display_roundtrip", C.c_int, ptr)
    marshal = api(wl, "wl_proxy_marshal_flags", ptr, ptr, u, IP, u, u)
    listen = api(wl, "wl_proxy_add_listener", C.c_int, ptr, C.POINTER(ptr), ptr)
    destroy_proxy = api(wl, "wl_proxy_destroy", None, ptr)
    ctx_new = api(xkb, "xkb_context_new", ptr, C.c_int)
    ctx_unref = api(xkb, "xkb_context_unref", None, ptr)
    map_new = api(xkb, "xkb_keymap_new_from_names", ptr, ptr, ptr, C.c_int)
    map_unref = api(xkb, "xkb_keymap_unref", None, ptr)
    map_string = api(xkb, "xkb_keymap_get_as_string", ptr, ptr, C.c_int)
    sym_from = api(xkb, "xkb_keysym_from_name", u, C.c_char_p, C.c_int)
    max_code = api(xkb, "xkb_keymap_max_keycode", u, ptr)
    symbols = api(xkb, "xkb_keymap_key_get_syms_by_level", C.c_int, ptr, u, u, u, C.POINTER(C.POINTER(u)))
    mod_index = api(xkb, "xkb_keymap_mod_get_index", u, ptr, C.c_char_p)
    libc = C.CDLL(None)
    free = api(libc, "free", None, ptr)

    # Wire descriptions are the four requests from the public protocol.
    keyboard_requests = (Message * 4)(Message(b"keymap", b"uhu", None), Message(b"key", b"uuu", None),
                                      Message(b"modifiers", b"uuuu", None), Message(b"destroy", b"", None))
    keyboard_interface = Interface(b"zwp_virtual_keyboard_v1", 1, 4, keyboard_requests, 0, None)
    seat_interface = Interface.in_dll(wl, "wl_seat_interface")
    registry_interface = Interface.in_dll(wl, "wl_registry_interface")
    manager_types = (IP * 2)(C.pointer(seat_interface), C.pointer(keyboard_interface))
    manager_requests = (Message * 1)(Message(b"create_virtual_keyboard", b"on", manager_types))
    manager_interface = Interface(b"zwp_virtual_keyboard_manager_v1", 1, 1, manager_requests, 0, None)
    display = connect(None)
    if not display:
        raise RuntimeError("Wayland klavye bağlantısı kurulamadı.")
    registry = seat = manager = keyboard = context = keymap = None
    fd = None
    try:
        registry = marshal(display, 1, C.byref(registry_interface), 1, 0, ptr())
        found = {}
        GLOBAL = C.CFUNCTYPE(None, ptr, ptr, u, C.c_char_p, u)
        REMOVE = C.CFUNCTYPE(None, ptr, ptr, u)

        def global_(data, reg, name, interface, version):
            if interface == b"wl_seat" and "seat" not in found:
                found["seat"] = marshal(reg, 0, C.byref(seat_interface), 1, 0,
                                         u(name), C.c_char_p(b"wl_seat"), u(1), ptr())
            elif interface == b"zwp_virtual_keyboard_manager_v1":
                found["manager"] = marshal(reg, 0, C.byref(manager_interface), 1, 0,
                                            u(name), C.c_char_p(interface), u(1), ptr())

        callbacks = (GLOBAL(global_), REMOVE(lambda *_: None))
        listener = (ptr * 2)(*[C.cast(cb, ptr) for cb in callbacks])
        if listen(registry, listener, None) < 0 or roundtrip(display) < 0:
            raise RuntimeError("Wayland klavye protokolü okunamadı.")
        seat, manager = found.get("seat"), found.get("manager")
        if not seat or not manager:
            raise RuntimeError("Sway sanal klavye protokolü yok.")
        keyboard = marshal(manager, 0, C.byref(keyboard_interface), 1, 0, ptr(seat), ptr())
        context = ctx_new(0)

        class Names(C.Structure):
            _fields_ = [(k, C.c_char_p) for k in ("rules", "model", "layout", "variant", "options")]

        names = Names(None, None, b"us", None, b"")
        keymap = map_new(context, C.byref(names), 0)
        if not keymap:
            raise RuntimeError("XKB klavye haritası oluşturulamadı.")
        raw_ptr = map_string(keymap, 1)
        raw = C.string_at(raw_ptr) + b"\0"
        free(raw_ptr)
        fd = os.memfd_create("corridor-keymap", os.MFD_CLOEXEC)
        os.write(fd, raw)
        marshal(keyboard, 0, None, 1, 0, u(1), C.c_int(fd), u(len(raw)))
        roundtrip(display)
        time.sleep(.1)
        if text is not None:
            _type_text(text, keymap, keyboard, marshal, roundtrip, u, sym_from, max_code, symbols, mod_index, display)
            return
        modifiers = {"control": b"Control", "shift": b"Shift", "alt": b"Mod1", "option": b"Mod1", "cmd": b"Mod4"}
        depressed = 0
        keycodes = []
        for key in keys:
            if key in modifiers:
                index = mod_index(keymap, modifiers[key])
                if index >= 32:
                    raise ValueError("Klavye değiştiricisi bulunamadı.")
                depressed |= 1 << index
                continue
            names = {"return": "Return", "escape": "Escape", "space": "space", "tab": "Tab",
                     "delete": "Delete", "backspace": "BackSpace", "home": "Home", "end": "End",
                     "pageup": "Page_Up", "pagedown": "Page_Down", "left": "Left", "right": "Right",
                     "up": "Up", "down": "Down", "plus": "plus"}
            sym = sym_from(names.get(key, key).encode(), 1)
            match = None
            for level in (0, 1):
                for code in range(8, max_code(keymap) + 1):
                    syms = C.POINTER(u)()
                    n = symbols(keymap, code, 0, level, C.byref(syms))
                    if n > 0 and sym and syms[0] == sym:
                        match = (code - 8, level)
                        break
                if match:
                    break
            if match is None:
                raise ValueError("Kısayol tuşu bulunamadı: " + key)
            code, level = match
            if level:
                depressed |= 1 << mod_index(keymap, b"Shift")
            keycodes.append(code)
        marshal(keyboard, 2, None, 1, 0, u(depressed), u(0), u(0), u(0))
        for code in keycodes:
            stamp = u(int(time.monotonic() * 1000) & 0xffffffff)
            marshal(keyboard, 1, None, 1, 0, stamp, u(code), u(1))
            marshal(keyboard, 1, None, 1, 0, stamp, u(code), u(0))
        roundtrip(display)
    finally:
        if keyboard:
            marshal(keyboard, 2, None, 1, 0, u(0), u(0), u(0), u(0))
            roundtrip(display)
            marshal(keyboard, 3, None, 1, 1)
            roundtrip(display)
        if fd is not None:
            os.close(fd)
        if keymap:
            map_unref(keymap)
        if context:
            ctx_unref(context)
        for proxy in (manager, seat, registry):
            if proxy:
                destroy_proxy(proxy)
        disconnect(display)


_PUNCT = {" ": "space", "\n": "Return", "\t": "Tab", "!": "exclam", "@": "at", "#": "numbersign", "$": "dollar",
          "%": "percent", "^": "asciicircum", "&": "ampersand", "*": "asterisk", "(": "parenleft", ")": "parenright",
          "-": "minus", "_": "underscore", "=": "equal", "+": "plus", "[": "bracketleft", "]": "bracketright",
          "{": "braceleft", "}": "braceright", ";": "semicolon", ":": "colon", "'": "apostrophe", '"': "quotedbl",
          ",": "comma", ".": "period", "/": "slash", "?": "question", "<": "less", ">": "greater",
          "\\": "backslash", "|": "bar", "`": "grave", "~": "asciitilde"}


def _type_text(text, keymap, keyboard, marshal, roundtrip, u, sym_from, max_code, symbols, mod_index, display):
    """Her karakter fiziksel tuş koduyla yazılır (konuk/Looking Glass için); yalnız ASCII."""
    if not text.isascii():
        raise ValueError("Konuk içinde yalnız ASCII metin yazılabilir.")
    for ch in text:
        name = _PUNCT.get(ch, ch)
        sym = sym_from(name.encode(), 1)
        match = None
        for level in (0, 1):
            for code in range(8, max_code(keymap) + 1):
                syms = C.POINTER(u)()
                n = symbols(keymap, code, 0, level, C.byref(syms))
                if n > 0 and sym and syms[0] == sym:
                    match = (code - 8, level)
                    break
            if match:
                break
        if match is None:
            raise ValueError("Karakter yazılamadı: " + repr(ch))
        code, level = match
        marshal(keyboard, 2, None, 1, 0, u((1 << mod_index(keymap, b"Shift")) if level else 0), u(0), u(0), u(0))
        stamp = u(int(time.monotonic() * 1000) & 0xffffffff)
        marshal(keyboard, 1, None, 1, 0, stamp, u(code), u(1))
        roundtrip(display)
        time.sleep(.012)
        marshal(keyboard, 1, None, 1, 0, u(int(time.monotonic() * 1000) & 0xffffffff), u(code), u(0))
        roundtrip(display)
        time.sleep(.025)
