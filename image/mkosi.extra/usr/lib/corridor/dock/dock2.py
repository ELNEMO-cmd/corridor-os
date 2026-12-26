#!/usr/bin/env python3
"""Corridor'un numaralı çalışma alanları için dock ve pencere seçici."""
import argparse
from dataclasses import dataclass, replace
import json
import os
from pathlib import Path
import re
import signal
import subprocess
import sys
import time

NUMBER = re.compile(r"[1-9][0-9]*")
PROTECTED = {"org.corridor.home", "corridor-zorin", "corridor-windows"}
PINS = {"alacritty": ("Terminal", "--host-terminal"),
        "brave-browser": ("Brave", "--host-browser")}
ALIASES = {"com.brave.browser": "brave-browser", "brave-browser-stable": "brave-browser",
           "brave": "brave-browser", "org.alacritty.alacritty": "alacritty"}
LAUNCHER = "/usr/lib/corridor/app-launcher"
APPS_MENU = Path(__file__).with_name("apps.sh")  # same library in the dock's colours
BINDINGS = {"Mod1+Tab": "nop corridor-dock2-next",
            "Mod1+Shift+Tab": "nop corridor-dock2-prev"}
DIRECTIONS = dict(zip(BINDINGS.values(), (1, -1)))
MENU_ICONS = {"new": "list-add", "left": "sidebar-show", "right": "sidebar-show-right",
              "full": "view-fullscreen", "close": "window-close"}


def normalize(name):
    key = name.strip().casefold().removesuffix(".desktop")
    return ALIASES.get(key, key)


@dataclass(frozen=True)
class App:
    key: str
    label: str
    icon: str = ""
    desktop: str = ""


class Catalog:
    """Prefer exact desktop IDs over ambiguous StartupWMClass entries."""

    def __init__(self, entries=()):
        self.apps = {}
        self.classes = {}
        for desktop, name, icon, wmclass in sorted(entries):
            key = normalize(desktop)
            if key not in self.apps or desktop.casefold() == key + ".desktop":
                self.apps[key] = App(key, name, icon or "", desktop)
            if wmclass:
                self.classes.setdefault(normalize(wmclass), key)
        for key, (label, _) in PINS.items():
            app = self.apps.get(key, App(key, label, "Alacritty" if key == "alacritty" else key))
            self.apps[key] = replace(app, label=label)

    def resolve(self, *names):
        for name in names:
            key = normalize(name)
            if key in self.apps:
                return self.apps[key]
            if key in self.classes:
                return self.apps[self.classes[key]]
        return App(normalize(names[0]), names[0], names[0])


def icon_for(app, has_icon, valid_file):
    """Return a verified source or a monogram, never GTK's missing-image icon."""
    if app.icon.startswith("/") and valid_file(app.icon):
        return "file", app.icon
    for name in (app.icon, app.key, app.key.split(".")[-1]):
        if not name or "/" in name:
            continue
        stem = re.sub(r"\.(svg|png|xpm)$", "", name, flags=re.I)
        for variant in dict.fromkeys((name, stem, stem.casefold())):
            if has_icon(variant):
                return "theme", variant
    letter = next((c for c in app.label if c.isalnum()), "?")
    return "badge", letter.upper()[:1]


@dataclass(frozen=True)
class Window:
    cid: int
    ws: str
    app: App
    title: str
    focused: bool = False
    full: bool = False
    pid: int | None = None

    @property
    def identity(self):
        return self.cid, self.ws, self.app.key, self.pid


def scan(tree, catalog):
    windows, fullscreen, areas = [], set(), {}

    def walk(node, ws=None, full=False):
        kind = node.get("type")
        if kind == "workspace":
            ws = node.get("name", "")
            if not NUMBER.fullmatch(ws):
                return
            areas[ws] = node.get("rect")
        children = node.get("nodes", []) + node.get("floating_nodes", [])
        if ws and kind in ("con", "floating_con"):
            if node.get("scratchpad_state") not in (None, "none"):
                return
            full = full or bool(node.get("fullscreen_mode"))
            if full:
                fullscreen.add(ws)
            props = node.get("window_properties") or {}
            names = [s for s in (node.get("app_id"), props.get("class"), props.get("instance"))
                     if s and s.strip()]
            if any(normalize(s) in PROTECTED for s in names):
                return
            cid = node.get("id")
            if not children and type(cid) is int and cid > 0 and (
                    names or node.get("shell") or node.get("window")):
                app = catalog.resolve(*(names or [f"Pencere {cid}"]))
                title = " ".join((node.get("name") or "").split()) or app.label
                windows.append(Window(cid, ws, app, title, bool(node.get("focused")),
                                      full, node.get("pid")))
        for child in children:
            walk(child, ws, full)

    walk(tree)
    return sorted(windows, key=lambda w: w.cid), fullscreen, areas


def groups(windows):
    result = {key: [] for key in PINS}
    for win in sorted(windows, key=lambda w: w.cid):
        result.setdefault(win.app.key, []).append(win)
    return result


def preferred(items, ws, recent):
    order = {cid: i for i, cid in enumerate(recent)}
    return min(items, key=lambda w: (not w.focused, w.ws != ws, order.get(w.cid, len(order))))


def cycle(items, ws, recent):
    current = preferred(items, ws, recent)
    return items[(items.index(current) + int(current.focused)) % len(items)]


def switch_order(windows, recent):
    rank = {cid: i for i, cid in enumerate(recent)}
    return sorted(windows, key=lambda w: (not w.focused, rank.get(w.cid, len(rank))))


def menu_actions(app, items, ws, recent):
    rows = [("focus", w.title, w) for w in items]
    rows.append(("new", "Yeni pencere", None))
    if items:
        target = preferred(items, ws, recent)
        rows.extend((key, label, target) for key, label in (
            ("left", "Sola yasla"), ("right", "Sağa yasla"),
            ("full", "Tam ekrandan çık" if target.full else "Tam ekran"), ("close", "Kapat")))
    return rows


def command_for(action, win, rect=None):
    if not NUMBER.fullmatch(win.ws) or type(win.cid) is not int or win.cid <= 0 or win.app.key in PROTECTED:
        raise ValueError("Geçersiz pencere")
    pid = f" pid={win.pid}" if type(getattr(win, "pid", None)) is int and win.pid > 0 else ""
    prefix = f'[con_id={win.cid}{pid} workspace="^{win.ws}$"] '
    simple = {"focus": "focus", "close": "kill", "full": "focus, fullscreen toggle"}
    if action in simple:
        return prefix + simple[action]
    if action not in ("left", "right") or not rect:
        raise ValueError("Geçersiz eylem veya eksik çalışma alanı")
    x, y, width, height = (int(rect[k]) for k in ("x", "y", "width", "height"))
    half = width // 2
    if half < 1 or height < 1:
        raise ValueError("Geçersiz boyut")
    if action == "right":
        x, half = x + half, width - half
    # Sway's workspace rect already excludes Waybar and the dock.
    leave = "fullscreen disable, " if win.full else ""
    return (prefix + f"focus, {leave}floating enable, resize set width {half} px height {height} px, "
            f"move absolute position {x} px {y} px")


def demo_windows(catalog):
    names = [("Alacritty", "Terminal — ~/corridor"), ("brave-browser", "New Tab — Brave"),
             ("com.brave.Browser", "GTK 4 — Brave"), ("com.anthropic.Claude", "Claude"),
             ("chatgpt", "ChatGPT — Corridor"), ("Studio", "Studio")]
    return [Window(i, "2" if i < 5 else "3", catalog.resolve(name), title, i == 2)
            for i, (name, title) in enumerate(names, 1)]


def warn(error):
    print(f"dock2: {error}", file=sys.stderr, flush=True)


class Sway:
    def __init__(self):
        self.socket = Path(os.environ["SWAYSOCK"])
        self.original = self.socket.stat()
        self.base = ["swaymsg", "-s", str(self.socket), "-r"]
        self.installed = []
        self.external = False

    def msg(self, kind, *args):
        if not os.path.samestat(self.original, self.socket.stat()):
            raise RuntimeError("Sway oturumu değişti")
        data = subprocess.run([*self.base, "-t", kind, *args], capture_output=True, timeout=2,
                              check=True)
        return json.loads(data.stdout)

    def command(self, line):
        reply = self.msg("command", line)
        if not reply or not all(item.get("success") for item in reply):
            raise RuntimeError(str(reply))

    def workspace(self):
        return next((w["name"] for w in self.msg("get_workspaces") if w["focused"]), "")

    def bind(self):
        if (self.installed or self.external or not NUMBER.fullmatch(self.workspace())
                or self.msg("get_binding_state")["name"] != "default"):
            return
        cfg = self.msg("get_config")["config"]
        if re.search(r"(?im)^\s*(include\b|bindcode\b|bindsym\b[^#\n]*\+(?:iso_left_)?tab\b)", cfg):
            self.external = True
            if not all(action in cfg for action in DIRECTIONS):
                warn("Olası kısayol çakışması. NOTES.md içindeki elle bağlama adımlarına bakın.")
            return
        for key, action in BINDINGS.items():
            self.command(f"bindsym --no-repeat {key} {action}")
            self.installed.append(key)

    def unbind(self):
        # Outside the default mode "unbindsym" would address the other mode; try again on the next change.
        if self.installed and self.msg("get_binding_state")["name"] == "default":
            for key in self.installed:
                self.command("unbindsym " + key)
            self.installed.clear()


ERRORS = (OSError, ValueError, RuntimeError, subprocess.SubprocessError)


def box(*classes, vertical=False, spacing=0, **kwargs):
    orientation = Gtk.Orientation.VERTICAL if vertical else Gtk.Orientation.HORIZONTAL
    return Gtk.Box(orientation=orientation, spacing=spacing, css_classes=list(classes), **kwargs)


def label(text, limit=30, **kwargs):
    return Gtk.Label(label=text, max_width_chars=limit, ellipsize=Pango.EllipsizeMode.END,
                     single_line_mode=True, **kwargs)


def button(style, child, title, action):
    widget = Gtk.Button(child=child, tooltip_text=title, css_classes=[style])
    widget.connect("clicked", lambda _: action())
    return widget


def fit(window, child):
    """Layer surfaces keep their old size unless the requested size really changes."""
    size = child.get_preferred_size()[1]
    window.set_default_size(max(1, size.width), max(1, size.height))


def key_controller(widget, pressed, released):
    keys = Gtk.EventControllerKey()
    keys.set_propagation_phase(Gtk.PropagationPhase.CAPTURE)
    keys.connect("key-pressed", lambda _, key, code, state: pressed(key, state))
    keys.connect("key-released", lambda _, key, code, state: released(key))
    widget.add_controller(keys)


class Dock:
    def __init__(self, sway):
        self.sway = sway
        self.loop = GLib.MainLoop()
        self.display = Gdk.Display.get_default()
        self.theme = Gtk.IconTheme.get_for_display(self.display)
        self.desktops = {app.get_id(): app for app in Gio.AppInfo.get_all() if app.get_id()}
        self.catalog = Catalog((key, app.get_name(), app.get_string("Icon"), app.get_startup_wm_class())
                               for key, app in self.desktops.items())
        self.windows = []
        self.ws = "" if sway else "2"
        self.recent = []
        self.selection = []
        self.page = 0
        self.signature = None
        self.tiles = {}
        self.popup = None
        self.pending = False
        self.watching = False
        self.shell = Gtk.Window(decorated=False, resizable=False, css_classes=["corridor"])
        self.strip = box("glass", "dock", spacing=8, halign=Gtk.Align.CENTER,
                         valign=Gtk.Align.END)
        self.picker = box("glass", "picker", spacing=6, halign=Gtk.Align.CENTER,
                          valign=Gtk.Align.CENTER)
        self.picker.set_visible(False)
        if sway:
            self.overlay = None
            Layer.init_for_window(self.shell)
            Layer.set_namespace(self.shell, "corridor-dock")
            self.shell.set_child(self.strip)
            Layer.set_layer(self.shell, Layer.Layer.TOP)
            Layer.set_keyboard_mode(self.shell, Layer.KeyboardMode.NONE)
            Layer.set_anchor(self.shell, Layer.Edge.BOTTOM, True)
            Layer.auto_exclusive_zone_enable(self.shell)
        else:
            self.windows = demo_windows(self.catalog)
            self.overlay = self.shell
            self.shell.add_css_class("preview")
            stage = Gtk.Overlay()
            stage.set_child(self.picker)
            stage.add_overlay(self.strip)
            self.shell.set_child(stage)
            self.shell.set_default_size(1100, 680)
            self.shell.set_resizable(True)
            self.shell.connect("close-request", lambda *_: self.loop.quit())
            key_controller(self.overlay, self.press, self.release)

    def open_overlay(self):
        """A hidden layer window keeps its old layout when shown again, so every opening gets a new one."""
        self.overlay = Gtk.Window(decorated=False, resizable=False, css_classes=["corridor"])
        Layer.init_for_window(self.overlay)
        Layer.set_namespace(self.overlay, "corridor-switcher")
        Layer.set_layer(self.overlay, Layer.Layer.OVERLAY)
        Layer.set_exclusive_zone(self.overlay, -1)
        Layer.set_keyboard_mode(self.overlay, Layer.KeyboardMode.EXCLUSIVE)
        self.overlay.set_child(self.picker)
        self.overlay.connect("notify::is-active", self.keyboard_focus)
        key_controller(self.overlay, self.press, self.release)
        self.watching = False
        self.opened = time.monotonic()
        self.overlay.set_visible(True)

    def image(self, app, size=24):
        def valid(path):
            try:
                Gdk.Texture.new_from_filename(path)
                return True
            except GLib.Error:
                return False

        kind, value = icon_for(app, self.theme.has_icon, valid)
        if kind == "badge":
            return Gtk.Label(label=value, css_classes=["badge"], halign=Gtk.Align.CENTER,
                             valign=Gtk.Align.CENTER)
        glyph = Gtk.Image.new_from_file(value) if kind == "file" else Gtk.Image.new_from_icon_name(value)
        glyph.set_pixel_size(size)
        glyph.set_halign(Gtk.Align.CENTER)
        glyph.set_valign(Gtk.Align.CENTER)
        return glyph

    def tile(self, app, click):
        body = box(vertical=True, spacing=4, halign=Gtk.Align.CENTER, valign=Gtk.Align.CENTER)
        face = box("face")
        image = self.image(app)
        image.set_hexpand(True)
        face.append(image)
        body.append(face)
        dots = box("dots", spacing=3, halign=Gtk.Align.CENTER)
        body.append(dots)
        tile = button("tile", body, app.label, click)
        self.tiles[app.key] = (tile, dots)
        return tile

    def update_tile(self, app, items):
        tile, dots = self.tiles[app.key]
        titles = [w.title[:100] for w in items[:8]]
        if len(items) > 8:
            titles.append(f"+{len(items)-8}")
        tile.set_tooltip_text("\n".join(titles) or app.label)
        while dots.get_first_child():
            dots.remove(dots.get_first_child())
        # Keep the active marker visible even in a very large group.
        visible = items[:5]
        focused = next((w for w in items if w.focused), None)
        if focused and focused not in visible:
            visible[-1] = focused
        for win in visible:
            dots.append(box("mark" if win.focused else "dot"))
        if focused:
            tile.add_css_class("current")
        else:
            tile.remove_css_class("current")

    def app_tile(self, app):
        def activate():
            items = self.entries[app.key]
            if items:
                self.act("focus", cycle(items, self.ws, self.recent))
            else:
                self.launch(app)

        tile = self.tile(app, activate)
        for mouse in (2, 3):
            gesture = Gtk.GestureClick(button=mouse)
            if mouse == 2:
                gesture.connect("released", lambda *_: self.launch(app))
            else:
                gesture.connect("pressed", lambda *_: self.menu(tile, app, self.entries[app.key]))
            tile.add_controller(gesture)
        return tile

    def navigate(self, home):
        if self.sway and self.sway.workspace() == self.ws:
            self.sway.command("workspace --no-auto-back-and-forth ultra" if home else
                              f"exec /bin/bash {APPS_MENU}" if APPS_MENU.is_file() else "exec " + LAUNCHER)

    def dismiss(self):
        if self.popup:
            self.popup.popdown()
            self.popup = None

    def launch(self, app):
        self.dismiss()
        if not self.sway:
            cid = max((w.cid for w in self.windows), default=0) + 1
            win = Window(cid, self.ws, app, f"{app.label} — {cid}")
            self.windows.append(win)
            self.act("focus", win)
            return
        if self.sway.workspace() != self.ws:
            return
        if app.key in PINS:
            # The flag lets the assistant read pages; it counts for the first Brave process only.
            self.sway.command("exec /usr/bin/brave-browser --force-renderer-accessibility --new-window"
                              if app.key == "brave-browser" else f"exec {LAUNCHER} {PINS[app.key][1]}")
        elif app.desktop:
            info = self.desktops[app.desktop]
            context = self.display.get_app_launch_context()
            for action in info.list_actions() or []:
                if action.casefold() in ("new", "new-window", "newwindow"):
                    info.launch_action(action, context)
                    return
            info.launch([], context)
        else:
            warn(f"{app.label} için .desktop bulunamadı")

    def act(self, action, win):
        self.dismiss()
        if not self.sway:
            if action == "close":
                self.windows = [w for w in self.windows if w.cid != win.cid]
            else:
                self.windows = [replace(w, focused=w.cid == win.cid) for w in self.windows]
            self.draw()
            return
        if self.sway.workspace() != self.ws:
            return
        live, _, areas = scan(self.sway.msg("get_tree"), self.catalog)
        target = next((w for w in live if w.identity == win.identity), None)
        if target:
            self.sway.command(command_for(action, target, areas[target.ws]))

    def menu(self, tile, app, items):
        self.dismiss()
        popup = Gtk.Popover(position=Gtk.PositionType.TOP, has_arrow=False, autohide=True,
                            css_classes=["context"])
        popup.set_parent(tile)
        self.popup = popup

        def closed(widget):
            if self.popup is widget:
                self.popup = None
            widget.unparent()

        popup.connect("closed", closed)
        body = box(vertical=True, spacing=2)
        header = box("heading", spacing=9)
        header.append(self.image(app, 20))
        header.append(label(app.label, 24))
        body.append(header)
        if items:
            target = preferred(items, self.ws, self.recent)
            listing = box(vertical=True, spacing=1)
            scroll = Gtk.ScrolledWindow(hscrollbar_policy=Gtk.PolicyType.NEVER,
                                        propagate_natural_height=True, max_content_height=180)
            scroll.set_child(listing)
            body.append(scroll)
            body.append(Gtk.Separator())
        for action, text, win in menu_actions(app, items, self.ws, self.recent):
            row = box(spacing=10)
            if action != "focus":
                icon = MENU_ICONS[action] + "-symbolic"
                if self.theme.has_icon(icon):
                    row.append(Gtk.Image(icon_name=icon, pixel_size=16))
            row.append(label(text, 28, hexpand=True, xalign=0))
            if action == "focus":
                row.append(Gtk.Label(label=win.ws, css_classes=["room"]))
            if action == "new":
                callback = lambda: self.launch(app)
            else:
                callback = lambda a=action, w=win: self.act(a, w)
            item = button("entry", row, text if action == "focus" else None, callback)
            if action == "focus":
                if win == target:
                    item.add_css_class("selected")
                listing.append(item)
            else:
                if action == "new" and self.sway and not (app.desktop or app.key in PINS):
                    item.set_sensitive(False)
                    item.set_tooltip_text("Uygulama başlatıcısı bulunamadı")
                if action == "close":
                    body.append(Gtk.Separator())
                    item.add_css_class("danger")
                body.append(item)
        popup.set_child(body)
        popup.popup()

    def draw(self, show_menu=False):
        focused = next((w.cid for w in self.windows if w.focused), None)
        ids = {w.cid for w in self.windows}
        self.recent = ([focused] if focused else []) + [
            cid for cid in self.recent if cid != focused and cid in ids]
        self.entries = groups(self.windows)
        entries = list(self.entries.items())
        width = self.display.get_monitors().get_item(0).get_geometry().width
        per_page = max(1, (width - 320) // 64)
        last = (len(entries) - 1) // per_page
        self.page = min(last, self.page)
        start = self.page * per_page
        visible = [(items[0].app if items else self.catalog.apps[key], items)
                   for key, items in entries[start:start + per_page]]
        signature = (self.ws, tuple(app for app, _ in visible), self.page, last)
        if signature != self.signature:
            self.signature = signature
            self.rebuild(visible, last)
        for app, items in visible:
            self.update_tile(app, items)
            if show_menu and app.key == "brave-browser":
                self.menu(self.tiles[app.key][0], app, items)

    def rebuild(self, visible, last):
        self.dismiss()
        self.tiles.clear()
        while self.strip.get_first_child():
            self.strip.remove(self.strip.get_first_child())
        for title, icon in (("Home", "user-home-symbolic"), ("Apps", "view-app-grid-symbolic")):
            self.strip.append(self.tile(App(icon, title), lambda t=title: self.navigate(t == "Home")))
        self.strip.append(Gtk.Separator(orientation=Gtk.Orientation.VERTICAL))

        def turn(delta):
            self.page += delta
            self.draw()

        if last:
            self.strip.append(button("page", Gtk.Label(label="‹"), "Önceki", lambda: turn(-1)))
            self.strip.get_last_child().set_sensitive(self.page > 0)
        for app, _ in visible:
            self.strip.append(self.app_tile(app))
        if last:
            self.strip.append(button("page", Gtk.Label(label="›"), "Sonraki", lambda: turn(1)))
            self.strip.get_last_child().set_sensitive(self.page < last)
        if self.sway:
            fit(self.shell, self.strip)

    def step(self, delta):
        if not self.windows or not self.shell.get_visible():
            return
        opening = not self.selection
        if opening:
            self.selection = switch_order(self.windows, self.recent)
            self.index = 0 if self.selection[0].focused or delta < 0 else -1
            self.dismiss()
        self.index = (self.index + delta) % len(self.selection)
        if self.sway:
            # Reused boxes keep a cached width from the previous opening.
            self.picker = box("glass", "picker", spacing=6, halign=Gtk.Align.CENTER, valign=Gtk.Align.CENTER)
        while self.picker.get_first_child():
            self.picker.remove(self.picker.get_first_child())
        width = self.display.get_monitors().get_item(0).get_geometry().width
        count = min(7, max(1, (width - 100) // 156))
        first = max(0, min(self.index - count // 2, len(self.selection) - count))
        for i, win in enumerate(self.selection[first:first + count], first):
            cell = box("card", vertical=True, spacing=8, halign=Gtk.Align.CENTER)
            if i == self.index:
                cell.add_css_class("selected")
            cell.append(self.image(win.app, 36))
            cell.append(label(win.title, 14))
            self.picker.append(cell)
        self.picker.set_visible(True)
        if self.sway:
            if opening:
                self.open_overlay()
            else:
                self.overlay.set_child(self.picker)
                # Some layer surfaces receive keyboard enter without an active-state change.
                GLib.timeout_add(180, self.check_alt)

    def finish(self, accept):
        if not self.selection:
            return
        chosen = self.selection[self.index]
        self.selection = []
        self.picker.set_visible(False)
        if self.sway:
            overlay, self.overlay = self.overlay, None
            if overlay:
                Layer.set_keyboard_mode(overlay, Layer.KeyboardMode.NONE)
                overlay.set_child(None)
                overlay.destroy()
            self.display.flush()
        if accept:
            self.act("focus", chosen)

    def press(self, key, state):
        if key == Gdk.KEY_Escape:
            if self.selection:
                self.finish(False)
            elif not self.sway:
                self.loop.quit()
        elif key in (Gdk.KEY_Tab, Gdk.KEY_ISO_Left_Tab):
            self.step(-1 if state & Gdk.ModifierType.SHIFT_MASK else 1)
        elif key == Gdk.KEY_Return:
            self.finish(True)
        else:
            return False
        return True

    def release(self, key):
        if key in (Gdk.KEY_Alt_L, Gdk.KEY_Alt_R):
            self.finish(True)

    def keyboard_focus(self, widget, _):
        # A quick tap can release Alt before our first Wayland keyboard enter,
        # and then no release event ever arrives: watch the modifier while open.
        if widget.is_active() and not self.watching:
            self.watching = True
            GLib.timeout_add(50, self.check_alt)

    def check_alt(self):
        if not self.selection:
            self.watching = False
            return False
        seat = self.display.get_default_seat()
        keyboard = seat and seat.get_keyboard()
        if keyboard and not keyboard.get_modifier_state() & Gdk.ModifierType.ALT_MASK:
            self.watching = False
            self.finish(True)
            return False
        age = time.monotonic() - self.opened
        if age > 15 or age > 2 and not (self.overlay and self.overlay.is_active()):
            # Never keep the exclusive keyboard: no focus after two seconds, or a lost Alt release.
            self.watching = False
            self.finish(False)
            return False
        return True

    def refresh(self):
        self.pending = False
        try:
            previous = self.ws
            self.ws = self.sway.workspace()
            if self.ws != previous:
                self.finish(False)
                self.page = 0
            if NUMBER.fullmatch(self.ws):
                self.windows, full, _ = scan(self.sway.msg("get_tree"), self.catalog)
                # An empty desktop shows Home with its own dock; two docks on top of each other help nobody.
                if self.ws not in full and any(w.ws == self.ws for w in self.windows):
                    self.sway.bind()
                    if self.selection and {w.cid for w in self.selection} != {w.cid for w in self.windows}:
                        self.finish(False)
                    self.draw()
                    self.shell.set_visible(True)
                    return False
            self.finish(False)
            self.dismiss()
            self.shell.set_visible(False)
            self.sway.unbind()
        except ERRORS as error:
            warn(error)
            self.loop.quit()
        return False

    def handle(self, event):
        change = event.get("change")
        if change == "run":
            command = event["binding"].get("command")
            if command in DIRECTIONS:
                self.step(DIRECTIONS[command])
            return
        if change in ("exit", "restart"):
            self.sway.installed.clear()
            self.finish(False)
            self.loop.quit()
            return
        if change == "reload":
            self.sway.installed.clear()
            self.sway.external = False
        if not self.pending:
            self.pending = True
            GLib.timeout_add(30, self.refresh)

    def run(self, demo):
        if not self.sway:
            self.draw()
            self.shell.present()
            if demo == "switcher":
                self.step(1)
            elif demo == "menu":
                GLib.timeout_add(250, self.draw, True)
            self.loop.run()
            return
        pending = bytearray()

        def receive(fd, condition):
            try:
                data = os.read(fd, 65536)
                if not data:
                    self.loop.quit()
                    return False
                pending.extend(data)
                while b"\n" in pending:
                    line, _, rest = pending.partition(b"\n")
                    pending[:] = rest
                    if line.strip():
                        self.handle(json.loads(line))
                return True
            except ERRORS as error:
                warn(error)
                self.loop.quit()
                return False

        events = subprocess.Popen([*self.sway.base, "-m", "-t", "subscribe",
                                   '["window","workspace","mode","binding","shutdown"]'],
                                  stdout=subprocess.PIPE)
        try:
            GLib.io_add_watch(events.stdout.fileno(), GLib.IO_IN | GLib.IO_HUP | GLib.IO_ERR, receive)
            for sig in (signal.SIGTERM, signal.SIGINT):
                GLib.unix_signal_add(GLib.PRIORITY_DEFAULT, sig, self.loop.quit)
            GLib.idle_add(self.refresh)
            self.loop.run()
        finally:
            if events.poll() is None:
                events.terminate()
            try:
                events.wait(timeout=2)
            except subprocess.TimeoutExpired:
                events.kill()
                events.wait()
            events.stdout.close()
            try:
                self.sway.unbind()
            except ERRORS:
                pass  # The session may already have gone away.


def main():
    global Gtk, Gdk, Gio, GLib, Pango, Layer
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--demo", nargs="?", const="dock", choices=("dock", "menu", "switcher"),
                        help="Sway IPC kullanmadan örnek pencereler göster")
    options = parser.parse_args()
    if not options.demo and not os.getenv("SWAYSOCK"):
        parser.error("SWAYSOCK bulunamadı. Önizleme için --demo kullanın.")
    import gi
    gi.require_version("Gtk", "4.0")
    gi.require_version("Gdk", "4.0")
    if not options.demo:
        gi.require_version("Gtk4LayerShell", "1.0")
        from gi.repository import Gtk4LayerShell as Layer
    from gi.repository import Gtk, Gdk, Gio, GLib, Pango
    Gtk.init()
    display = Gdk.Display.get_default()
    if not display:
        sys.exit("GTK ekranı bulunamadı.")
    if not options.demo and not Layer.is_supported():
        sys.exit("Layer shell desteği yok. LD_PRELOAD=libgtk4-layer-shell.so.0 ile başlatın.")
    os.environ["LD_PRELOAD"] = os.environ.get("LD_PRELOAD", "").replace("libgtk4-layer-shell.so.0", "").strip()
    css = Gtk.CssProvider()
    css.load_from_path(str(Path(__file__).with_name("dock2.css")))
    Gtk.StyleContext.add_provider_for_display(display, css, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION)
    Dock(None if options.demo else Sway()).run(options.demo)


if __name__ == "__main__":
    try:
        main()
    except ERRORS as exc:
        sys.exit(str(exc))
