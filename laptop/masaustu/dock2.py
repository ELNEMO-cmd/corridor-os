#!/usr/bin/env python3
"""Corridor dock and window switcher."""
import argparse
import pencere
import fcntl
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
SPECIAL = {"alacritty": "--host-terminal", "brave-browser": "--host-browser"}
ALIASES = {"com.brave.browser": "brave-browser", "brave-browser-stable": "brave-browser",
           "brave": "brave-browser", "org.alacritty.alacritty": "alacritty"}
LAUNCHER = "/usr/lib/corridor/app-launcher"
TEXT = {
    "alacritty": "Terminal", "brave-browser": "Brave",
    "home": "Home", "apps": "Apps", "desktops": "Desktops", "settings": "Settings",
    "shortcuts": "Shortcuts", "system": "System", "previous": "Previous page",
    "next": "Next page", "new": "New window", "close": "Close", "left": "Snap left",
    "right": "Snap right", "full": "Full screen", "exit": "Exit full screen",
    "missing": "No application launcher found", "window": "Window {}",
    "overview": "Desktops (Super+Tab)", "browse": "Browse host apps (Super+Space)",
    "status": "System status", "keys": "Keyboard and touchpad shortcuts",
    "preferences": "Appearance, display, devices and power",
}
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
        for key in SPECIAL:
            label = TEXT[key]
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
    mini: bool = False

    @property
    def identity(self):
        return self.cid, self.ws, self.app.key, self.pid, self.mini


def scan(tree, catalog):
    windows, fullscreen, areas = [], set(), {}

    def walk(node, ws=None, full=False):
        kind = node.get("type")
        if kind == "workspace":
            ws = node.get("name", "")
            areas[ws] = node.get("rect")
        children = node.get("nodes", []) + node.get("floating_nodes", [])
        container = ws and kind in ("con", "floating_con")
        mini = pencere.minimized(node) if ws == "__i3_scratch" else None
        if container:
            if mini:
                ws = mini
            elif node.get("scratchpad_state") not in (None, "none"):
                return
            full = full or bool(node.get("fullscreen_mode"))
            if full:
                fullscreen.add(ws)
        if container and NUMBER.fullmatch(ws):
            props = node.get("window_properties") or {}
            names = [s for s in (node.get("app_id"), props.get("class"), props.get("instance"))
                     if s and s.strip()]
            if any(normalize(s) in PROTECTED for s in names):
                return
            cid = node.get("id")
            if not children and type(cid) is int and cid > 0 and (
                    names or node.get("shell") or node.get("window")):
                app = catalog.resolve(*(names or [TEXT["window"].format(cid)]))
                title = " ".join((node.get("name") or "").split()) or app.label
                windows.append(Window(cid, ws, app, title, bool(node.get("focused")),
                                      full, node.get("pid"), bool(mini)))
        for child in children:
            walk(child, ws, full)

    walk(tree)
    return sorted(windows, key=lambda w: w.cid), fullscreen, areas


def groups(windows, pins=()):
    result = {key: [] for key in pins}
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
    rows.append(("new", TEXT["new"], None))
    if items:
        target = preferred(items, ws, recent)
        if target.mini:
            return rows
        for key in ("left", "right", "full", "close"):
            rows.append((key, TEXT["exit" if key == "full" and target.full else key], target))
    return rows


def command_for(action, win, rect=None):
    if not NUMBER.fullmatch(win.ws) or type(win.cid) is not int or win.cid <= 0 or win.app.key in PROTECTED:
        raise ValueError("Invalid window")
    pid = f" pid={win.pid}" if type(getattr(win, "pid", None)) is int and win.pid > 0 else ""
    prefix = f'[con_id={win.cid}{pid} workspace="^{win.ws}$"] '
    if win.mini:
        if action != "focus" or not pencere.NUMBER.fullmatch(win.ws):
            raise ValueError("Invalid restore")
        mark = f"_mini_{win.cid}_{win.ws}"
        # Hidden scratchpad views have no regular workspace in Sway criteria.
        # The exact mark binds the source to its original workspace.
        source = f'[con_id={win.cid}{pid} con_mark="^{mark}$"] '
        return (source + f"move container to workspace number {win.ws}; "
                + prefix[:-2] + f' con_mark="^{mark}$"] unmark {mark}, focus')
    simple = {"focus": "focus", "close": "kill", "full": "focus, fullscreen toggle"}
    if action in simple:
        return prefix + simple[action]
    if action not in ("left", "right") or not rect:
        raise ValueError("Invalid action or missing workspace")
    x, y, width, height = (int(rect[k]) for k in ("x", "y", "width", "height"))
    half = width // 2
    if half < 1 or height < 1:
        raise ValueError("Invalid size")
    if action == "right":
        x, half = x + half, width - half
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
            raise RuntimeError("Sway session changed")
        data = subprocess.run([*self.base, "-t", kind, *args], capture_output=True, timeout=2,
                              check=True)
        if kind == "send_tick" and not data.stdout.strip():
            return None
        return json.loads(data.stdout)

    def command(self, line):
        reply = self.msg("command", line)
        if not reply or not all(item.get("success") for item in reply):
            raise RuntimeError(str(reply))

    def workspace(self):
        return next((w["name"] for w in self.msg("get_workspaces") if w["focused"]), "")

    def bind(self):
        if (self.installed or self.external or self.workspace() in ("", "windows", "zorin")
                or self.msg("get_binding_state")["name"] != "default"):
            return
        cfg = self.msg("get_config")["config"]
        if re.search(r"(?im)^\s*(include\b|bindcode\b|bindsym\b[^#\n]*\+(?:iso_left_)?tab\b)", cfg):
            self.external = True
            if not all(action in cfg for action in DIRECTIONS):
                warn("Possible shortcut conflict. Leaving Alt+Tab unchanged.")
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
    alt_timer = 0
    away = False      # slid out below the screen

    def __init__(self, sway):
        self.sway = sway
        self.loop = GLib.MainLoop()
        self.display = Gdk.Display.get_default()
        self.theme = Gtk.IconTheme.get_for_display(self.display)
        self.provider = Gtk.CssProvider()
        self.css = Path(__file__).with_name("dock2.css").read_text()
        if sway:
            # Home's own copies come first: its list of apps knows the user's entries, the image's does not.
            sys.path += [os.environ.get("CORRIDOR_HOME_LIB")
                         or str(Path.home() / ".local/share/corridor/freefall/home-lib"), "/usr/lib/corridor"]
            from home_preferences import effective_preferences, renderer_accent
            self.default_accent = effective_preferences()["accent"] or renderer_accent()
        self.style()
        Gtk.StyleContext.add_provider_for_display(self.display, self.provider, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION)
        self.desktops = {app.get_id(): app for app in Gio.AppInfo.get_all()
                         if isinstance(app, Gio.DesktopAppInfo) and app.get_id()}
        self.catalog = Catalog((key, app.get_display_name(), app.get_string("Icon"), app.get_startup_wm_class())
                               for key, app in self.desktops.items())
        self.pins = ()
        self.windows = []
        self.ws = "" if sway else "2"
        self.recent = []
        self.selection = []
        self.page = 0
        self.signature = None
        self.tiles = {}
        self.popup = None
        self.pending = False
        self.shell = Gtk.Window(decorated=False, resizable=False, css_classes=["corridor"])
        self.strip = box("glass", "dock", spacing=4, halign=Gtk.Align.CENTER,
                         valign=Gtk.Align.END)
        if sway:
            from home_preferences import APPEARANCE, preferences_path
            self.monitors = []
            for path, callback in ((self.reload_pins(), self.reload_pins),
                                   (APPEARANCE, self.style), (preferences_path(), self.style)):
                try:
                    monitor = Gio.File.new_for_path(str(path)).monitor_file(Gio.FileMonitorFlags.NONE, None)
                    monitor.connect("changed", callback)
                    self.monitors.append(monitor)
                except GLib.Error as error:
                    warn(error)
            self.overlay = None
            Layer.init_for_window(self.shell)
            Layer.set_namespace(self.shell, "corridor-dock")
            self.shell.set_child(self.strip)
            Layer.set_layer(self.shell, Layer.Layer.TOP)
            Layer.set_keyboard_mode(self.shell, Layer.KeyboardMode.NONE)
            Layer.set_anchor(self.shell, Layer.Edge.BOTTOM, True)
            Layer.set_exclusive_zone(self.shell, 0)
            self.edge = Gtk.Window(decorated=False, css_classes=["edge"])
            Layer.init_for_window(self.edge)
            Layer.set_layer(self.edge, Layer.Layer.OVERLAY)
            Layer.set_keyboard_mode(self.edge, Layer.KeyboardMode.NONE)
            Layer.set_exclusive_zone(self.edge, -1)
            for side in (Layer.Edge.LEFT, Layer.Edge.RIGHT, Layer.Edge.BOTTOM):
                Layer.set_anchor(self.edge, side, True)
            self.edge.set_default_size(1, 2)
            self.edge.set_child(Gtk.Box(width_request=1, height_request=2))
            self.covered = self.hover = self.busy = False
            self.until = self.gone = 0
            self.dimensions = None
            self.enabled = False
            for window in (self.edge, self.shell):
                motion = Gtk.EventControllerMotion()
                motion.connect("enter", self.enter)
                motion.connect("leave", self.leave)
                window.add_controller(motion)
            self.display.get_monitors().connect("items-changed", lambda *_: self.draw())
            GLib.timeout_add(50, self.slide)
        else:
            self.windows = demo_windows(self.catalog)
            self.overlay = self.shell
            self.shell.add_css_class("preview")
            self.picker = box("glass", "picker", spacing=6, halign=Gtk.Align.CENTER, valign=Gtk.Align.CENTER)
            self.picker.set_visible(False)
            stage = Gtk.Overlay()
            stage.set_child(self.picker)
            stage.add_overlay(self.strip)
            self.shell.set_child(stage)
            self.shell.set_default_size(1440, 680)
            self.shell.set_resizable(True)
            self.shell.connect("close-request", lambda *_: self.loop.quit())
            key_controller(self.overlay, self.press, self.release)

    def enter(self, controller, *_):
        self.hover = controller.get_widget() == self.shell
        self.until = time.monotonic() + .4
        self.slide()

    def leave(self, controller, *_):
        if controller.get_widget() == self.shell:
            self.hover = False
        self.until = time.monotonic() + .4

    def reveal_strip(self):
        if not self.away:
            self.strip.remove_css_class("away")
        return False

    def slide(self):
        busy = bool(self.popup or self.selection)
        if busy != self.busy:
            self.sway.msg("send_tick", "ada-dock " + ("on" if busy else "off"))
            self.busy = busy
            self.until = time.monotonic() + .4
        if not self.enabled:
            self.edge.set_visible(False)
            return True
        w, h = (self.shell.get_width(), self.shell.get_height()) if self.shell.get_visible() else (0, 0)
        if w and h and (w,h) != self.dimensions:
            self.dimensions = w,h
            self.sway.msg("send_tick", f"ada-size {w} {h}")
        hidden = bool(self.covered and NUMBER.fullmatch(self.ws) and not busy
                      and not self.hover and time.monotonic() >= self.until)
        if hidden != self.away:
            self.away = hidden
            if hidden:
                self.strip.add_css_class("away")
                self.gone = time.monotonic() + .28
            else:
                self.shell.set_visible(True)
                GLib.timeout_add(20, self.reveal_strip)
        if self.away and time.monotonic() > self.gone:
            self.shell.set_visible(False)
        self.edge.set_visible(hidden)
        return True

    def style(self, *_):
        css = self.css
        if self.sway:
            from home_preferences import effective_preferences, readable_accent
            prefs = effective_preferences()
            accent = readable_accent(prefs["accent"] or self.default_accent)
            alpha = 0.81 + (prefs["widget_opacity"] - 20) * 0.0016
            css += f"""
@define-color accent {accent};
@define-color glass rgba(11,17,26,{alpha});
@define-color glass_bottom rgba(7,11,18,{min(0.98, alpha + 0.12)});
"""
            Gtk.Settings.get_default().set_property("gtk-enable-animations", not prefs["reduce_motion"])
        self.provider.load_from_string(css)

    def reload_pins(self, *_):
        from home_apps import AppCatalog
        catalog = AppCatalog()
        pins = tuple(map(normalize, catalog.pins))
        for desktop in catalog.pins:
            if desktop not in self.desktops:
                info = catalog.apps[desktop]
                self.desktops[desktop] = info
                key = normalize(desktop)
                self.catalog.apps[key] = App(key, TEXT.get(key, info.get_display_name()),
                                             info.get_string("Icon") or "", desktop)
        if pins != self.pins:
            self.pins = pins
            if self.signature is not None:
                self.draw()
        return catalog.path

    def open_overlay(self):
        """A hidden layer window keeps its old layout when shown again, so every opening gets a new one."""
        self.overlay = Gtk.Window(decorated=False, resizable=False, css_classes=["corridor"])
        Layer.init_for_window(self.overlay)
        Layer.set_namespace(self.overlay, "corridor-switcher")
        Layer.set_layer(self.overlay, Layer.Layer.OVERLAY)
        Layer.set_exclusive_zone(self.overlay, -1)
        Layer.set_keyboard_mode(self.overlay, Layer.KeyboardMode.EXCLUSIVE)
        self.overlay.set_child(self.picker)
        key_controller(self.overlay, self.press, self.release)
        # Also bound the exclusive grab if the first focus notification never arrives.
        self.opened = time.monotonic()
        self.alt_timer = GLib.timeout_add(50, self.check_alt)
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

    def tile(self, app, click, tip=None):
        body = box(vertical=True, spacing=8, halign=Gtk.Align.CENTER, valign=Gtk.Align.CENTER)
        face = box("face")
        image = self.image(app, 25 if app.desktop else 24)
        image.set_hexpand(True)
        face.append(image)
        body.append(face)
        caption = label(app.label, 9, css_classes=["caption"])
        caption.set_size_request(77, -1)
        body.append(caption)
        surface = Gtk.Overlay(child=body)
        dots = box("dots", spacing=3, halign=Gtk.Align.CENTER, valign=Gtk.Align.END)
        surface.add_overlay(dots)
        tile = button("tile", surface, tip or app.label, click)
        return tile, dots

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
            dot = box("mark" if win.focused else "dot")
            if win.mini:
                dot.set_opacity(.32)
            dots.append(dot)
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

        tile, dots = self.tile(app, activate)
        self.tiles[app.key] = tile, dots
        for mouse in (2, 3):
            gesture = Gtk.GestureClick(button=mouse)
            if mouse == 2:
                gesture.connect("released", lambda *_: self.launch(app))
            else:
                gesture.connect("pressed", lambda *_: self.menu(tile, app, self.entries[app.key]))
            tile.add_controller(gesture)
        return tile

    def navigate(self, action):
        if self.sway and self.sway.workspace() == self.ws:
            if action == "apps":      # Home shows the same page everywhere, above the windows where there are any
                self.sway.command("exec gapplication action org.corridor.Home apps")
                return
            self.sway.command("workspace --no-auto-back-and-forth ultra")
            target = "close-settings" if action == "home" else action
            subprocess.Popen(["gapplication", "action", "org.corridor.Home", target])

    def overview(self):
        if self.sway:
            self.sway.command('exec swaymsg -q -t send_tick "nop corridor-masaustu"')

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
        if app.key in SPECIAL:
            self.sway.command(f"exec {LAUNCHER} {SPECIAL[app.key]}")
        elif app.desktop:
            if self.ws == "ultra":
                subprocess.run(["/usr/lib/corridor/host-desktop", "open-app"], timeout=3,
                               check=True, stdout=subprocess.DEVNULL)
            info = self.desktops[app.desktop]
            context = self.display.get_app_launch_context()
            for action in info.list_actions() or []:
                if action.casefold() in ("new", "new-window", "newwindow"):
                    info.launch_action(action, context)
                    return
            info.launch([], context)
        else:
            warn(f"No desktop entry for {app.label}")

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
        tree = self.sway.msg("get_tree")
        live, _, areas = scan(tree, self.catalog)
        target = next((w for w in live if w.identity == win.identity), None)
        if target:
            if action in ("left", "right") and not target.mini:
                key = target.ws, target.cid
                item = dict(pencere.windows(tree)).get(key)
                if item:
                    self.sway.command(pencere.command(key, item, action))
            else:
                self.sway.command(command_for(action, target, areas.get(target.ws)))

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
                if action == "new" and self.sway and not (app.desktop or app.key in SPECIAL):
                    item.set_sensitive(False)
                    item.set_tooltip_text(TEXT["missing"])
                if action == "close":
                    body.append(Gtk.Separator())
                    item.add_css_class("danger")
                body.append(item)
        popup.set_child(body)
        popup.popup()

    def draw(self, show_menu=False):
        monitor = self.display.get_monitors().get_item(0)
        if monitor is None:
            self.finish(False)
            return
        focused = next((w.cid for w in self.windows if w.focused), None)
        ids = {w.cid for w in self.windows}
        self.recent = ([focused] if focused else []) + [
            cid for cid in self.recent if cid != focused and cid in ids]
        self.entries = groups(self.windows, self.pins)
        entries = list(self.entries.items())
        width = monitor.get_geometry().width
        per_page = max(1, (width - 780) // 99)
        last = max(0, (len(entries) - 1) // per_page)
        self.page = min(last, self.page)
        start = self.page * per_page
        visible = [(items[0].app if items else self.catalog.apps[key], items)
                   for key, items in entries[start:start + per_page]]
        signature = (tuple(app for app, _ in visible), self.page, last)
        if signature != self.signature:
            self.signature = signature
            self.rebuild(visible, last)
        for key, tile in self.locations.items():
            current = (key == "home") == (self.ws == "ultra")
            (tile.add_css_class if current else tile.remove_css_class)("current")
        for app, items in visible:
            self.update_tile(app, items)
            if show_menu and app.key == "brave-browser":
                self.menu(self.tiles[app.key][0], app, items)

    def rebuild(self, visible, last):
        self.dismiss()
        self.tiles.clear()
        while self.strip.get_first_child():
            self.strip.remove(self.strip.get_first_child())

        def control(key, icon, tip=None):
            click = self.overview if key == "desktops" else lambda: self.navigate(key)
            tile, _ = self.tile(App(icon + "-symbolic", TEXT[key]), click, TEXT.get(tip))
            self.strip.append(tile)
            return tile

        self.locations = {"home": control("home", "user-home")}
        control("apps", "view-app-grid", "browse")
        self.locations["desktops"] = control("desktops", "view-dual", "overview")
        self.strip.append(Gtk.Separator(orientation=Gtk.Orientation.VERTICAL))

        def turn(delta):
            self.page += delta
            self.draw()

        if last:
            self.strip.append(button("page", Gtk.Label(label="‹"), TEXT["previous"], lambda: turn(-1)))
            self.strip.get_last_child().set_sensitive(self.page > 0)
        for app, _ in visible:
            self.strip.append(self.app_tile(app))
        if last:
            self.strip.append(button("page", Gtk.Label(label="›"), TEXT["next"], lambda: turn(1)))
            self.strip.get_last_child().set_sensitive(self.page < last)
        if visible:
            self.strip.append(Gtk.Separator(orientation=Gtk.Orientation.VERTICAL))
        control("settings", "emblem-system", "preferences")
        control("shortcuts", "input-keyboard", "keys")
        control("system", "computer", "status")
        if self.sway:
            fit(self.shell, self.strip)

    def step(self, delta):
        if not self.windows or self.sway and not self.enabled:
            return
        monitor = self.display.get_monitors().get_item(0)
        if monitor is None:
            self.finish(False)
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
        width = monitor.get_geometry().width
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

    def finish(self, accept):
        if not self.selection:
            return
        if self.alt_timer:
            GLib.source_remove(self.alt_timer)
            self.alt_timer = 0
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

    def check_alt(self):
        age = time.monotonic() - self.opened
        active = self.overlay and self.overlay.is_active()
        if age > 15 or (age > 2 and not active):
            self.finish(False)
            return False
        if active:
            seat = self.display.get_default_seat()
            keyboard = seat and seat.get_keyboard()
            if keyboard and not keyboard.get_modifier_state() & Gdk.ModifierType.ALT_MASK:
                self.finish(True)
                return False
        return True

    def refresh(self):
        self.pending = False
        try:
            previous = self.ws
            self.ws = self.sway.workspace()
            if self.ws != previous:
                self.finish(False)
                self.dismiss()
            if self.ws and self.ws not in ("windows", "zorin"):
                self.windows, full, _ = scan(self.sway.msg("get_tree"), self.catalog)
                if self.ws not in full:
                    self.sway.bind()
                    if self.selection and {w.cid for w in self.selection} != {w.cid for w in self.windows}:
                        self.finish(False)
                    self.draw()
                    self.enabled = True
                    self.shell.set_visible(not self.away)
                    return False
            self.finish(False)
            self.dismiss()
            self.enabled = self.hover = False
            self.shell.set_visible(False)
            self.sway.unbind()
        except ERRORS as error:
            warn(error)
            self.loop.quit()
        return False

    def handle(self, event):
        if "payload" in event:
            payload = event["payload"]
            if payload.startswith("ada-bars "):
                self.covered = payload.endswith(" 1")
            elif event.get("first") or payload == "ada-query":
                self.dimensions = None
                self.busy = None
                self.sway.msg("send_tick", "ada-query" if event.get("first") else "ada-ready")
            return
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
                                   '["window","workspace","mode","binding","shutdown","tick"]'],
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
                        help="Show sample windows without Sway IPC")
    options = parser.parse_args()
    if not options.demo and not os.getenv("SWAYSOCK"):
        parser.error("Missing SWAYSOCK. Use --demo for a preview.")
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
        sys.exit("No GTK display.")
    if not options.demo and not Layer.is_supported():
        sys.exit("Layer shell unavailable. Start with LD_PRELOAD=libgtk4-layer-shell.so.0.")
    os.environ["LD_PRELOAD"] = os.environ.get("LD_PRELOAD", "").replace("libgtk4-layer-shell.so.0", "").strip()
    if options.demo:
        Dock(None).run(options.demo)
        return
    with (Path(os.environ["XDG_RUNTIME_DIR"]) / "corridor-dock2.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        Dock(Sway()).run(None)


if __name__ == "__main__":
    try:
        main()
    except ERRORS as exc:
        sys.exit(str(exc))
