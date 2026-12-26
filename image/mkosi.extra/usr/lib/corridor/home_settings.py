"""Appearance, device routing, hardware and import pages for Corridor Home."""

import json
import socket
import threading
import time
from collections import deque

from gi.repository import Gdk, GdkPixbuf, Gio, GLib, Gtk

from home_agent import agent_style, save_agent_style, wake_enabled
from home_glass import GlassBox
from home_motion import MotionBin, MotionPopover
from home_preferences import ASCII, COLOR, HOME_LAYOUTS, LIBRARY, MOTION_STYLES, motion_style
from home_widgets import action, clear, column, ellipsize, icon, label, surface


SCENES = {
    "ASCII": ("aurora", "nebula", "glyph-rain", "eclipse", "dunes", "starfield", "synthwave", "matrix",
              "plasma", "lava", "snow", "fireworks", "aquarium", "dna"),
    "Live": ("ion-veil", "glass-tide", "lantern-drift", "meridian", "silicate", "cycle"),
    "Procedural": ("isobars", "tideline", "orbit"),
}
SCENE_TITLES = {"cycle": "Scene Rotation", "dna": "DNA"}
SOLIDS = {
    "#131b25": "Night Ink", "#142525": "Deep Juniper", "#282139": "Black Iris",
    "#342520": "Dark Umber", "#30353f": "Slate", "#080b10": "Carbon",
}
PHOTOS = {
    "north-cascade.jpg": ("Cascade Mist", "Joel Swick"),
    "north-namib.jpg": ("Namib Dusk", "NIR HIMI"),
    "north-glacial-flow.jpg": ("Glacial Runoff", "Danny Rienecker"),
    "north-sand-atlantic.jpg": ("Black Sand Atlantic", "Balazs Busznyak"),
    "north-vestrahorn.jpg": ("Vestrahorn", "Luca Micheli"),
    "north-moonlight.jpg": ("Moonlit Lake", "Hanna Lazar"),
    "atlas-eclipse.jpg": ("Lunar Eclipse", "NASA / Artemis II"),
    "atlas-earthset.jpg": ("Earthset", "NASA / Artemis II"),
    "atlas-aurora.jpg": ("Glacier Aurora", "National Park Service"),
    "atlas-sombrero.jpg": ("Sombrero Galaxy", "ESA/Hubble & NASA, K. Noll · CC BY 4.0"),
    "atlas-night-sky.jpg": ("Death Valley Night", "National Park Service"),
}
ACCENTS = {
    "#8ddbd6": "Glacier", "#8fb0fc": "Dusk Blue", "#b3a5f8": "Wisteria",
    "#edaaaf": "Rose Quartz", "#f2be8b": "Amber", "#a5cb9a": "Lichen",
}
MOTION_DESCRIPTIONS = {
    "calm": "Soft fade and a gentle change in scale.",
    "glide": "A fluid slide with a spring-like settle.",
    "glass": "Surfaces come into focus through a soft blur.",
    "snappy": "A short, crisp reveal.",
    "reduced": "Instant transitions and still wallpapers.",
}
LAYOUT_REPRESENTATIONS = {
    "classic": ((0, 1, 3, 2), (5, 0, 2, 4), (2, 5, 3, 1)),
    "minimal": ((0, 0, 2, 1), (5, 0, 2, 1), (2, 2, 3, 2), (2, 5, 3, 1)),
    "dashboard": ((0, 0, 4, 3), (4, 0, 3, 3), (0, 3, 4, 2), (4, 3, 3, 2), (2, 5, 3, 1)),
}
SHORTCUTS = (
    ("Alt  +  F4", "Close the focused host window or return to Home"),
    ("Ctrl  +  Alt  +  F", "Open the host terminal"),
    ("Ctrl  +  K", "Focus the Ajan command box on Home"),
    ("Super  +  Space", "Open the launcher"),
    ("Super  +  D", "Focus the top-bar doors. Use arrows to choose and Enter for actions"),
    ("Ctrl  +  Super  +  F1", "Open or switch to Zorin"),
    ("Ctrl  +  Super  +  F2", "Open or switch to Windows"),
    ("Ctrl  +  Super  +  F3", "Return to Home"),
    ("4 fingers  ← / →", "Switch between Home and running doors"),
    ("3 fingers  ← / →", "Switch workspaces inside Zorin"),
)
SETTINGS_SOCKET = "/run/corridor-display/settings.sock"
DEVICE_PAGE_SIZE = 6
IMPORT_ITEMS = ("Alacritty", "zsh", "Oh My Zsh customizations", "Fonts", "Brave profile")


def scene_title(key):
    return SCENE_TITLES.get(key, key.replace("-", " ").title())


def fetch_settings(request, timeout=4):
    try:
        with socket.socket(socket.AF_UNIX) as connection:
            deadline = time.monotonic() + timeout

            def set_remaining():
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise TimeoutError
                connection.settimeout(remaining)

            set_remaining()
            connection.connect(SETTINGS_SOCKET)
            set_remaining()
            connection.sendall(json.dumps(request).encode() + b"\n")
            data = bytearray()
            while len(data) < 1 << 20:
                set_remaining()
                chunk = connection.recv(65536)
                if not chunk:
                    break
                data.extend(chunk)
                if b"\n" in chunk:
                    break
            line = data.partition(b"\n")[0]
            if len(line) < 1 << 20:
                result = json.loads(line)
                if isinstance(result, dict):
                    return result
    except (OSError, ValueError, RecursionError):
        pass
    return {"ok": False, "error": "Host controls are unavailable. Try again in a moment."}


def swatch(color, wide=False):
    box = Gtk.Box()
    box.add_css_class("solid-preview" if wide else "accent-sample")
    provider = Gtk.CssProvider()
    if COLOR.fullmatch(color):
        rule = f"box {{ background: linear-gradient(145deg, mix({color}, white, 0.13), {color} 70%); }}"
        provider.load_from_string(rule)
        box.get_style_context().add_provider(provider, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION + 1)
    return box


def choice_group(names, changed):
    row = Gtk.Box(spacing=4)
    row.add_css_class("segments")
    buttons = {}
    for key, title in names.items():
        button = Gtk.ToggleButton(label=title, hexpand=True)
        if buttons:
            button.set_group(next(iter(buttons.values())))
        button.connect("toggled", lambda item, key=key: changed(key) if item.get_active() else None)
        buttons[key] = button
        row.append(button)
    return row, buttons


def layout_choice(name, title):
    content = column(6, halign=Gtk.Align.CENTER)
    miniature = Gtk.Grid(column_homogeneous=True, row_homogeneous=True, column_spacing=2, row_spacing=2)
    miniature.add_css_class("layout-miniature")
    miniature.set_size_request(75, 38)
    for index, bounds in enumerate(LAYOUT_REPRESENTATIONS[name]):
        piece = Gtk.Box(css_classes=["layout-piece", "layout-dock" if index == len(LAYOUT_REPRESENTATIONS[name]) - 1
                                     else "layout-widget"])
        miniature.attach(piece, *bounds)
    content.append(miniature)
    content.append(Gtk.Label(label=title, css_classes=["layout-label"]))
    button = Gtk.ToggleButton(child=content, hexpand=True, css_classes=["layout-choice"])
    button.update_property([Gtk.AccessibleProperty.LABEL], [title])
    return button


class Settings(GlassBox):
    def __init__(self, preferences, apply_preferences, close, brightness, clear_agent_history,
                 change_mode=None, change_agent_style=None, change_wake=None):
        self.change_wake = change_wake
        self.change_agent_style = change_agent_style
        self.change_mode = change_mode
        self.brightness = brightness
        super().__init__(halign=Gtk.Align.CENTER, valign=Gtk.Align.CENTER, glass_radius=30)
        self.add_css_class("settings-window")
        self.set_size_request(1392, 806)
        self.preferences = preferences
        self.apply_preferences = apply_preferences
        self.page = "appearance"
        self.pending = False
        self.operations = deque()
        self.device_page = 0
        self.device_rows = ()
        self.power_values = {}
        self.import_reading = False
        self.import_refresh_needed = False
        self.import_accounts = []
        self.category = self.active_category()
        self.preview_page = 0
        self.preview_buttons = []
        self.gallery_load = None
        self.visual_scales = {}
        self.syncing = False
        sidebar = column(8, width_request=217)
        sidebar.add_css_class("settings-sidebar")
        home = Gtk.Button(child=action("Home", "go-previous-symbolic"), tooltip_text="Return to Home (Alt+F4)")
        home.add_css_class("back-button")
        home.connect("clicked", lambda _: close())
        sidebar.append(home)
        sidebar.append(label("Settings", "sidebar-title"))
        self.nav = {}
        for name, title, symbol in (
            ("appearance", "Appearance", "preferences-desktop-wallpaper-symbolic"),
            ("display", "Display", "display-brightness-symbolic"),
            ("devices", "Devices", "input-gaming-symbolic"),
            ("power", "Power & Fan", "battery-symbolic"),
            ("zorin-recovery", "Zorin disk", "drive-harddisk-symbolic"),
            ("import", "Import from Zorin", "folder-download-symbolic"),
            ("agent", "Ajan", "system-search-symbolic"),
            ("shortcuts", "Shortcuts", "input-keyboard-symbolic"),
        ):
            item = Gtk.Button(child=action(title, symbol, 18))
            item.add_css_class("nav-button")
            item.connect("clicked", lambda _, name=name: self.open(name))
            self.nav[name] = item
            sidebar.append(item)
        self.append(sidebar)

        self.pages = Gtk.Stack(hhomogeneous=True, vhomogeneous=True, hexpand=True, vexpand=True)
        self.pages.add_named(MotionBin(self.display(), distance=.55), "display")
        self.pages.add_named(MotionBin(self.appearance(), distance=.55), "appearance")
        self.pages.add_named(MotionBin(self.devices(), distance=.55), "devices")
        self.pages.add_named(MotionBin(self.power(), distance=.55), "power")
        self.pages.add_named(MotionBin(self.zorin_disk(), distance=.55), "zorin-recovery")
        self.pages.add_named(MotionBin(self.import_page(), distance=.55), "import")
        self.pages.add_named(MotionBin(self.agent_page(clear_agent_history), distance=.55), "agent")
        self.pages.add_named(MotionBin(self.shortcuts(), distance=.55), "shortcuts")
        self.append(self.pages)
        self.open("appearance")

    def open(self, name):
        changed = self.pages.get_visible_child_name() != name
        self.page = name
        if name == "agent":
            self.sync_agent()
        if name == "import":
            self.import_refresh_needed = True
        self.pages.set_visible_child_name(name)
        if changed:
            self.pages.get_visible_child().play()
        for key, button in self.nav.items():
            if key == name:
                button.add_css_class("selected")
            else:
                button.remove_css_class("selected")
        self.refresh()

    def refresh(self):
        if not self.get_mapped() or self.pending:
            return
        if self.page in ("devices", "power", "zorin-recovery"):
            self.request(self.page)
        if self.page == "import" and (self.import_reading or self.import_refresh_needed):
            self.import_refresh_needed = False
            self.request("import")

    def request(self, page, operation=None):
        if self.pending:
            if operation is not None:
                self.operations.append((page, operation))
            return
        self.pending = True
        channel = {"devices": "usb", "import": "zorin-import"}.get(page, page)
        default_action = {"devices": "list"}.get(page, "status")
        payload = {"command": channel, "action": default_action} | (operation or {})

        def dispatch():
            response = fetch_settings(payload)
            GLib.idle_add(complete, response)

        def complete(response):
            self.pending = False
            if page == "appearance":
                error = (self.apply_preferences(payload["changes"]) if response.get("ok") else
                         response.get("error", "The change could not be applied."))
                if "agent_visible" in payload["changes"]:
                    self.agent_notice.set_label(error or "Kaydedildi.")
                    if not error:
                        self.sync_agent()
                else:
                    notice = self.motion_notice if self.page == "display" else self.visual_notice
                    notice.set_label(error)
                    self.sync_appearance()
                if not error and {"motion_style", "reduce_motion"}.intersection(payload["changes"]):
                    self.preview_motion.play()
            elif page == "zorin-recovery":
                self.render_recovery(response)
                if self.page == page and response.get("state") == "repairing":
                    GLib.timeout_add(450, self.refresh_once)
            elif page == "import":
                if operation or not any(queued == "import" for queued, _ in self.operations):
                    self.render_import(response)
            else:
                self.update_hardware(page, payload, operation, response)
            if self.operations:
                next_page, next_operation = self.operations.popleft()
                self.request(next_page, next_operation)
            elif operation and page == self.page:
                GLib.timeout_add(450, self.refresh_once)
            elif self.page != page:
                self.refresh()
            return GLib.SOURCE_REMOVE

        threading.Thread(target=dispatch, daemon=True).start()

    def update_hardware(self, page, payload, operation, response):
        feedback = self.device_notice if page == "devices" else self.power_notice
        if response.get("ok"):
            if not operation:
                pending = response.get("pending", False)
                status = response.get("status") or ("Updating device…" if pending else "")
                if status or not feedback.has_css_class("notice-error"):
                    feedback.set_label(str(status))
            elif response.get("pending"):
                feedback.set_label("Reconnecting…" if payload["action"] == "reconnect" else "Updating device…")
            else:
                feedback.set_label("Saved")
            if page == "devices" and "devices" in response:
                self.device_rows = tuple(response["devices"])
                self.render_devices()
            if page == "power" and "fan_control" in response:
                self.render_power(response)
            if operation or response.get("status"):
                feedback.remove_css_class("notice-error")
        else:
            feedback.set_label(str(response.get("error") or "The change could not be applied."))
            feedback.add_css_class("notice-error")

    def refresh_once(self):
        self.refresh()
        return GLib.SOURCE_REMOVE

    def page_layout(self, title):
        view = column(22)
        view.add_css_class("settings-page")
        view.append(label(title, "page-title"))
        return view

    def section(self, name):
        item = surface("settings-section", 14)
        item.append(label(name, "section-title"))
        return item

    def display(self):
        page = self.page_layout("Display")
        section = self.section("Panel brightness")
        row = Gtk.Box(spacing=16)
        row.append(icon("display-brightness-symbolic", 22))
        self.brightness_scale = Gtk.Scale.new_with_range(Gtk.Orientation.HORIZONTAL, 1, 100, 1)
        self.brightness_scale.update_property([Gtk.AccessibleProperty.LABEL], ["Panel brightness"])
        self.brightness_scale.set_draw_value(False)
        self.brightness_scale.set_hexpand(True)
        self.brightness_scale.set_sensitive(False)
        row.append(self.brightness_scale)
        self.brightness_value = label("—", "metric-reading", width_chars=5)
        self.brightness_value.set_xalign(1)
        row.append(self.brightness_value)
        section.append(row)
        self.brightness_notice = label("Reading panel brightness…", "quiet", wrap=True)
        section.append(self.brightness_notice)
        page.append(section)
        motion = self.section("Motion")
        options = Gtk.Box(spacing=16)
        details = column(5, hexpand=True)
        details.append(label("Reduce motion", "field-label"))
        details.append(label("Pause wallpaper animation and turn off interface transitions.", "quiet", wrap=True))
        options.append(details)
        self.reduce_motion = Gtk.Switch(valign=Gtk.Align.CENTER, active=self.preferences["reduce_motion"])
        self.reduce_motion.update_property([Gtk.AccessibleProperty.LABEL], ["Reduce motion"])
        self.reduce_motion.connect("notify::active", self.change_motion)
        options.append(self.reduce_motion)
        motion.append(options)
        page.append(motion)
        self.motion_notice = label("", "notice", wrap=True)
        page.append(self.motion_notice)
        self.brightness_handler = self.brightness_scale.connect(
            "value-changed", lambda scale: self.brightness.set(round(scale.get_value())))
        self.brightness.listen(self.render_brightness, section)
        return page

    def change_motion(self, switch, *_):
        if not self.syncing:
            self.request("appearance", {"action": "save", "changes": {"reduce_motion": switch.get_active()}})

    def zorin_disk(self):
        page = self.page_layout("Zorin disk")
        self.recovery_dialog = None
        panel = self.section("Journal recovery")
        panel.add_css_class("recovery-section")
        row = Gtk.Box(spacing=15)
        self.recovery_icon = icon("drive-harddisk-symbolic", 24)
        row.append(self.recovery_icon)
        self.recovery_text = label("Checking the Zorin disk…", "field-label", wrap=True, hexpand=True)
        row.append(self.recovery_text)
        panel.append(row)
        self.recovery_detail = label("", "quiet", wrap=True)
        panel.append(self.recovery_detail)
        self.recovery_button = Gtk.Button(label="Repair Zorin disk…", halign=Gtk.Align.START, visible=False)
        self.recovery_button.add_css_class("import-primary")
        self.recovery_button.connect("clicked", self.confirm_recovery)
        panel.append(self.recovery_button)
        page.append(panel)
        return page

    def confirm_recovery(self, _button):
        if self.recovery_dialog is not None or not self.recovery_button.get_sensitive():
            return
        dialog = self.recovery_dialog = Gtk.AlertDialog(message="Repair Zorin’s disk?",
                                 detail="Corridor will replay the disk journal while Zorin is stopped. "
                                        "If Zorin was hibernated, its saved session will be lost.",
                                 modal=True)
        dialog.set_buttons(["Cancel", "Replay journal"])
        dialog.set_default_button(0)
        dialog.set_cancel_button(0)

        def chosen(prompt, result):
            self.recovery_dialog = None
            try:
                if prompt.choose_finish(result) == 1:
                    self.recovery_button.set_sensitive(False)
                    self.request("zorin-recovery", {"action": "confirm-replay"})
            except GLib.Error:
                pass

        dialog.choose(self.get_root(), None, chosen)

    def render_recovery(self, response):
        state = response.get("state")
        title, detail, symbol = {
            "idle": ("No journal recovery is needed.",
                     "Corridor will show a repair option here if Zorin’s journal needs to be replayed.",
                     "drive-harddisk-symbolic"),
            "needed": ("Zorin was not shut down cleanly. Its disk needs a quick repair.",
                       "Replay the journal to make the Zorin door available again.",
                       "dialog-warning-symbolic"),
            "repairing": ("Replaying the Zorin disk journal…",
                          "Zorin will be available after the disk is attached.",
                          "drive-harddisk-symbolic"),
            "complete": ("Zorin’s disk is ready.",
                         "The journal was replayed and the disk was attached. You can open Zorin now.",
                         "emblem-ok-symbolic"),
            "failed": ("Zorin’s disk could not be recovered.", response.get("message") or "",
                       "dialog-warning-symbolic"),
        }.get(state, ("Could not check the Zorin disk.", response.get("error") or "", "dialog-warning-symbolic"))
        can_repair = response.get("can_repair", False)
        if state == "needed" and not can_repair:
            detail = "Stop the Zorin door and wait for any active import before replaying the journal."
        self.recovery_icon.set_from_icon_name(symbol)
        self.recovery_text.set_label(title)
        self.recovery_detail.set_label(detail)
        self.recovery_button.set_visible(can_repair)
        self.recovery_button.set_sensitive(can_repair)

    def render_brightness(self, level):
        self.brightness_scale.set_sensitive(level is not None)
        if level is not None:
            with self.brightness_scale.handler_block(self.brightness_handler):
                self.brightness_scale.set_range(level.minimum, 100)
                self.brightness_scale.set_value(level.percent)
        self.brightness_value.set_label("—" if level is None else f"{level.percent}%")
        self.brightness_notice.set_label("Panel brightness is unavailable." if level is None else
                                         level.warning or "The brightness keys also work inside the doors.")

    def active_category(self):
        kind = self.preferences["background"]
        if kind == "photo":
            return "Photos"
        if kind == "solid":
            return "Solid"
        return next((category for category, scenes in SCENES.items()
                     if self.preferences["effect"] in scenes), "ASCII")

    def appearance(self):
        page = self.page_layout("Appearance")
        layout = Gtk.Box(spacing=19, vexpand=True)
        page.append(layout)
        gallery = self.section("Background")
        gallery.set_hexpand(True)
        gallery.set_valign(Gtk.Align.START)
        layout.append(gallery)

        categories, self.category_buttons = choice_group(
            {"Photos": "Photos", "Live": "Live", "ASCII": "ASCII", "Procedural": "Procedural", "Solid": "Solid"},
            self.browse,
        )
        self.category_buttons[self.category].set_active(True)
        gallery.append(categories)
        self.gallery = column(9, vexpand=True)
        gallery.append(self.gallery)
        footer = Gtk.Box(spacing=10)
        self.credit = ellipsize(label(style="quiet", hexpand=True), 65)
        footer.append(self.credit)
        self.prev_photo = Gtk.Button(icon_name="go-previous-symbolic", tooltip_text="Previous backgrounds")
        self.next_photo = Gtk.Button(icon_name="go-next-symbolic", tooltip_text="More backgrounds")
        self.preview_count = label(style="quiet")
        for widget, delta in ((self.prev_photo, -1), (self.next_photo, 1)):
            widget.add_css_class("small-button")
            widget.connect("clicked", lambda _, delta=delta: self.turn_preview(delta))
        for widget in (self.prev_photo, self.preview_count, self.next_photo):
            footer.append(widget)
        gallery.append(footer)
        self.visual_notice = label(style="notice")
        page.append(self.visual_notice)

        design = column(13, width_request=414, hexpand=False)
        layout.append(design)
        arrangement = self.section("Home layout")
        design.append(arrangement)
        choices = Gtk.Box(spacing=6)
        self.layout_buttons = {}
        for name, title in HOME_LAYOUTS.items():
            choice = layout_choice(name, title)
            if self.layout_buttons:
                choice.set_group(next(iter(self.layout_buttons.values())))
            self.layout_buttons[name] = choice
            choice.connect("toggled", lambda item, name=name: item.get_active() and not self.syncing
                           and self.change(home_layout=name))
            choices.append(choice)
        arrangement.append(choices)

        motion = self.section("Motion")
        design.append(motion)
        self.motion_choice = Gtk.DropDown.new_from_strings(list(MOTION_STYLES.values()))
        self.motion_choice.update_property([Gtk.AccessibleProperty.LABEL], ["Motion style"])
        self.motion_choice.connect("notify::selected", self.change_style)
        motion.append(self.motion_choice)
        stage = Gtk.Overlay(css_classes=["motion-stage"], height_request=55)
        sample = Gtk.Box(spacing=9, css_classes=["motion-sample"], halign=Gtk.Align.CENTER)
        sample.append(icon("view-app-grid-symbolic", 17))
        sample.append(label("App library"))
        self.preview_motion = MotionBin(sample, distance=.4, halign=Gtk.Align.CENTER, valign=Gtk.Align.CENTER)
        stage.add_overlay(self.preview_motion)
        motion.append(stage)
        self.motion_description = label(style="quiet", wrap=True)
        motion.append(self.motion_description)
        playback = Gtk.Box(spacing=8, homogeneous=True)
        replay = Gtk.Button(child=action("Replay", "media-playback-start-symbolic", 15))
        replay.connect("clicked", lambda *_: self.replay_motion())
        playback.append(replay)
        self.transition_preview = Gtk.Button(label="Preview door switch")
        self.transition_preview.connect("clicked", self.test_transition)
        playback.append(self.transition_preview)
        motion.append(playback)

        finish = self.section("Color & glass")
        design.append(finish)
        colors = Gtk.Box(spacing=5)
        colors.append(label("Accent", "field-label", hexpand=True))
        self.accent_buttons = {}
        for color, name in ACCENTS.items():
            item = Gtk.Button(child=swatch(color), tooltip_text=name)
            item.add_css_class("swatch-button")
            item.connect("clicked", lambda _, color=color: self.change(accent=color))
            self.accent_buttons[color] = item
            colors.append(item)
        finish.append(colors)
        finish.append(self.color_picker("Custom accent", "accent"))
        finish.append(self.slider("Glass strength", "widget_opacity", 20, 100, 1, "%"))
        self.custom_solid = self.color_picker("Custom solid", "solid")
        gallery.append(self.custom_solid)
        self.draw_gallery()
        self.sync_appearance()
        return page

    def color_picker(self, title, key):
        button = Gtk.MenuButton(label=title, halign=Gtk.Align.START)
        button.add_css_class("color-picker")
        row = Gtk.Box(spacing=8)
        field = Gtk.Entry(placeholder_text="#123456", max_length=7, width_chars=9)
        choose = Gtk.Button(label="Apply")
        popover = MotionPopover(row)
        row.append(field)
        row.append(choose)
        button.set_popover(popover)
        popover.connect("map", lambda *_: field.set_text(self.preferences[key]))
        field.connect("changed", lambda item: choose.set_sensitive(bool(COLOR.fullmatch(item.get_text()))))

        def apply(*_):
            if choose.get_sensitive():
                values = {key: field.get_text().lower()}
                if key == "solid":
                    values["background"] = "solid"
                self.change(**values)
                popover.dismiss()

        choose.connect("clicked", apply)
        field.connect("activate", apply)
        return button

    def replay_motion(self):
        self.preview_motion.play(leaving=True, done=self.preview_motion.play)

    def change_style(self, dropdown, *_):
        if self.syncing:
            return
        selected = tuple(MOTION_STYLES)[dropdown.get_selected()]
        if selected == "reduced":
            self.change(reduce_motion=True)
        else:
            self.change(motion_style=selected, reduce_motion=False)

    def test_transition(self, button):
        try:
            process = Gio.Subprocess.new([str(ASCII), "--transition", "left", "--", "/usr/bin/true"],
                                         Gio.SubprocessFlags.NONE)
        except GLib.Error:
            self.visual_notice.set_label("Preview unavailable.")
            self.visual_notice.set_visible(True)
            return
        button.set_sensitive(False)
        process.wait_async(None, lambda *_: button.set_sensitive(not self.preferences["reduce_motion"]))

    def slider(self, title, key, low, high, step, unit):
        box = column(8)
        header = Gtk.Box(spacing=8)
        header.append(label(title, "field-label", hexpand=True))
        value = label(f"{self.preferences[key]}{unit}", "quiet")
        header.append(value)
        box.append(header)
        control = Gtk.Scale.new_with_range(Gtk.Orientation.HORIZONTAL, low, high, step)
        control.set_value(self.preferences[key])
        control.set_tooltip_text(title)
        box.append(control)
        pending = None

        def write():
            nonlocal pending
            pending = None
            self.change(**{key: round(control.get_value())})
            return GLib.SOURCE_REMOVE

        def moving(slider):
            nonlocal pending
            value.set_label(f"{round(slider.get_value())}{unit}")
            if pending is not None:
                GLib.source_remove(pending)
            pending = GLib.timeout_add(130, write)

        handler = control.connect("value-changed", moving)

        def sync(level):
            if pending is None:
                with control.handler_block(handler):
                    control.set_value(level)
                value.set_label(f"{level}{unit}")

        self.visual_scales[key] = sync
        return box

    def browse(self, name):
        self.category = name
        self.preview_page = 0
        if hasattr(self, "gallery"):
            self.draw_gallery()

    def turn_preview(self, step):
        self.preview_page += step
        self.draw_gallery()

    def change(self, **changes):
        self.request("appearance", {"action": "save", "changes": changes})

    def sync_appearance(self):
        self.syncing = True
        self.reduce_motion.set_active(self.preferences["reduce_motion"])
        current = self.preferences
        selected = motion_style(current)
        self.motion_choice.set_selected(tuple(MOTION_STYLES).index(selected))
        self.motion_description.set_label(MOTION_DESCRIPTIONS[selected])
        self.layout_buttons[current["home_layout"]].set_active(True)
        self.syncing = False
        for key, sync in self.visual_scales.items():
            sync(current[key])
        self.transition_preview.set_sensitive(not current["reduce_motion"])
        self.transition_preview.set_tooltip_text("Turn off Reduce motion to preview" if current["reduce_motion"] else None)
        self.visual_notice.set_visible(bool(self.visual_notice.get_label()))
        for category, key, item in self.preview_buttons:
            active = (category == current["background"] and current[
                {"scene": "effect", "photo": "photo", "solid": "solid"}[category]] == key)
            item.set_css_classes(["wallpaper", "selected"] if active else ["wallpaper"])
        for color, item in self.accent_buttons.items():
            item.set_css_classes(["swatch-button", "selected"] if color == current["accent"] else ["swatch-button"])
        if current["background"] == "photo" and current["photo"] in PHOTOS:
            title, attribution = PHOTOS[current["photo"]]
            self.credit.set_label(" · ".join(filter(None, (title, attribution))))
            self.credit.set_tooltip_text(self.credit.get_label())
        else:
            if current["background"] == "solid":
                title = SOLIDS.get(current["solid"], current["solid"])
            else:
                title = scene_title(current["effect"])
            self.credit.set_label(f"Current background  ·  {title}")
            self.credit.set_tooltip_text(None)

    def thumbnail(self, asset):
        picture = Gtk.Picture(can_shrink=True, content_fit=Gtk.ContentFit.COVER)
        picture.add_css_class("wallpaper-image")
        request = self.gallery_load
        file = Gio.File.new_for_path(str(asset))

        def decoded(_stream, result):
            try:
                pixbuf = GdkPixbuf.Pixbuf.new_from_stream_finish(result)
                if not request.is_cancelled():
                    picture.set_paintable(Gdk.Texture.new_for_pixbuf(pixbuf))
            except GLib.Error:
                pass

        def opened(source, result):
            try:
                stream = source.read_finish(result)
                GdkPixbuf.Pixbuf.new_from_stream_at_scale_async(stream, 194, 121, True, request, decoded)
            except GLib.Error:
                pass

        file.read_async(GLib.PRIORITY_DEFAULT, request, opened)
        return picture

    def draw_gallery(self):
        if self.gallery_load is not None:
            self.gallery_load.cancel()
        self.gallery_load = Gio.Cancellable()
        clear(self.gallery)
        self.preview_buttons.clear()
        self.custom_solid.set_visible(self.category == "Solid")
        if self.category in SCENES:
            entries = [("scene", key, scene_title(key), "") for key in SCENES[self.category]]
        elif self.category == "Photos":
            entries = [("photo", key, title, credit) for key, (title, credit) in PHOTOS.items()
                       if (LIBRARY / "wallpapers" / key).is_file()]
        else:
            entries = [("solid", key, title, "") for key, title in SOLIDS.items()]
        pages = max(1, (len(entries) + 5) // 6)
        self.preview_page = min(max(self.preview_page, 0), pages - 1)
        self.prev_photo.set_sensitive(self.preview_page > 0)
        self.next_photo.set_sensitive(self.preview_page + 1 < pages)
        for child in (self.prev_photo, self.next_photo, self.preview_count):
            child.set_visible(pages > 1)
        self.preview_count.set_label(f"{self.preview_page + 1} / {pages}")
        first = self.preview_page * 6
        for offset in range(0, 6, 3):
            row = Gtk.Box(spacing=9, homogeneous=True)
            self.gallery.append(row)
            batch = entries[first + offset:first + offset + 3]
            for category, key, title, credit in batch:
                if category == "solid":
                    picture = swatch(key, wide=True)
                else:
                    asset = (LIBRARY / "scenes" / f"{key}.png" if category == "scene" else
                             LIBRARY / "wallpaper-previews" / key)
                    if category == "scene" and key == "cycle" and not asset.is_file():
                        asset = LIBRARY / "scenes/aurora.png"
                    picture = self.thumbnail(asset)
                picture.set_size_request(154, 126)
                detail = column(0)
                detail.add_css_class("wallpaper-content")
                detail.append(picture)
                detail.append(ellipsize(label(title, "wallpaper-title"), 24))
                if key == "atlas-sombrero.jpg":
                    detail.append(label("ESA/Hubble & NASA, K. Noll", "photo-credit"))
                item = Gtk.Button(child=detail, tooltip_text=f"{title} · {credit}" if credit else title)
                item.add_css_class("wallpaper")
                field = {"scene": "effect", "photo": "photo", "solid": "solid"}[category]
                item.connect("clicked", lambda _, category=category, key=key, field=field:
                             self.change(background=category, **{field: key}))
                self.preview_buttons.append((category, key, item))
                row.append(item)
            for _ in range(3 - len(batch)):
                row.append(Gtk.Box())
        self.sync_appearance()

    def devices(self):
        page = self.page_layout("Devices")
        pane = self.section("USB input")
        page.append(pane)
        pane.append(label("Move a controller or USB input between the host and a door.", "quiet"))
        self.device_list = column(8)
        pane.append(self.device_list)
        foot = Gtk.Box(spacing=8)
        self.device_notice = label(style="notice", hexpand=True)
        foot.append(self.device_notice)
        self.device_prev = Gtk.Button(icon_name="go-previous-symbolic", tooltip_text="Previous devices")
        self.device_next = Gtk.Button(icon_name="go-next-symbolic", tooltip_text="More devices")
        for item, delta in ((self.device_prev, -1), (self.device_next, 1)):
            item.connect("clicked", lambda _, delta=delta: self.turn_devices(delta))
            item.add_css_class("small-button")
            foot.append(item)
        pane.append(foot)
        self.render_devices()
        return page

    def turn_devices(self, delta):
        self.device_page += delta
        self.render_devices()

    def render_devices(self):
        pages = max(1, (len(self.device_rows) + DEVICE_PAGE_SIZE - 1) // DEVICE_PAGE_SIZE)
        self.device_page = min(max(self.device_page, 0), pages - 1)
        for button, available in ((self.device_prev, self.device_page > 0),
                                  (self.device_next, self.device_page + 1 < pages)):
            button.set_visible(pages > 1)
            button.set_sensitive(available)
        first = self.device_page * DEVICE_PAGE_SIZE
        rows = self.device_rows[first:first + DEVICE_PAGE_SIZE]
        if getattr(self, "displayed_devices", None) == rows:
            return
        self.displayed_devices = rows
        clear(self.device_list)
        if not rows:
            self.device_list.append(label("No USB input devices detected.", "empty-state"))
        owners = {"host": "Host", "zorin": "Zorin", "windows": "Windows"}
        icons = {"gamepad": "input-gaming-symbolic", "keyboard": "input-keyboard-symbolic",
                 "pointer": "input-mouse-symbolic"}
        for device in rows:
            row = Gtk.Box(spacing=14)
            row.add_css_class("setting-row")
            row.append(icon(icons.get(device.get("kind"), "drive-removable-media-symbolic"), 23))
            detail = column(3, hexpand=True, valign=Gtk.Align.CENTER)
            detail.append(ellipsize(label(str(device["name"]), "field-label"), 45))
            owner = owners.get(device.get("owner"), "Unknown")
            detail.append(ellipsize(label(f"{owner} · {device['status']}", "quiet"), 67))
            row.append(detail)
            chooser = Gtk.DropDown.new_from_strings(list(owners.values()))
            choice = device.get("target") or device.get("owner")
            chooser.set_selected(list(owners).index(choice) if choice in owners else 0)
            chooser.set_sensitive(device.get("movable", False))
            chooser.set_tooltip_text("Move to")
            chooser.connect("notify::selected", lambda item, _, token=device["id"]: self.request("devices", {
                "action": "move", "id": token, "owner": list(owners)[item.get_selected()],
            }))
            row.append(chooser)
            fix = Gtk.Button(label="Fix / reconnect", sensitive=device.get("movable", False))
            fix.connect("clicked", lambda _, token=device["id"]: self.request("devices", {
                "action": "reconnect", "id": token,
            }))
            row.append(fix)
            self.device_list.append(row)

    def power(self):
        page = self.page_layout("Power & Fan")
        tiles = Gtk.Box(spacing=12, homogeneous=True)
        page.append(tiles)
        self.readouts = {}
        for key, name, symbol in (
            ("package_watts", "CPU package", "battery-symbolic"),
            ("tctl_celsius", "CPU temperature (Tctl)", "temperature-symbolic"),
            ("fan_rpm", "CPU / GPU fan (RPM)", "system-run-symbolic"),
        ):
            item = surface("power-tile", 9)
            item.append(action(name, symbol, 18))
            self.readouts[key] = label("—", "power-number")
            item.append(self.readouts[key])
            tiles.append(item)
        pane = self.section("Hardware controls")
        page.append(pane)

        def setting_row(title, caption, control):
            row = Gtk.Box(spacing=18)
            row.add_css_class("setting-row")
            text = column(3, hexpand=True, valign=Gtk.Align.CENTER)
            text.append(label(title, "field-label"))
            text.append(label(caption, "quiet"))
            row.append(text)
            row.append(control)
            pane.append(row)
            return row

        def set_value(kind, value):
            if not self.syncing:
                self.request("power", {"action": kind, "value": value})

        profiles, self.profiles = choice_group(
            {"quiet": "Quiet", "balanced": "Balanced", "performance": "Performance"},
            lambda value: set_value("profile", value),
        )
        for item in self.profiles.values():
            item.set_sensitive(False)
        setting_row("Platform profile", "Balance system performance, heat and noise.", profiles)
        fans, self.fans = choice_group(
            {"windows": "Follow Windows", "auto": "Auto", "full": "Full speed"},
            lambda value: set_value("fan", value),
        )
        self.fan_row = setting_row("CPU fan", "Follow Windows runs the fan at full speed while Windows is active.", fans)
        self.fan_row.set_visible(False)
        charge = Gtk.Box(spacing=8, valign=Gtk.Align.CENTER)
        self.charge = Gtk.SpinButton.new_with_range(1, 100, 1)
        self.charge.set_value(80)
        self.charge.set_sensitive(False)
        charge.append(self.charge)
        charge.append(label("%", "quiet"))
        self.charge_apply = Gtk.Button(label="Apply", sensitive=False)
        self.charge_apply.connect("clicked", lambda _: set_value("charge", self.charge.get_value_as_int()))
        charge.append(self.charge_apply)
        setting_row("Battery charge limit", "Stop charging at the selected percentage.", charge)
        self.power_notice = label(style="notice")
        page.append(self.power_notice)
        return page

    def render_power(self, values):
        self.syncing = True
        for key, item in self.profiles.items():
            item.set_active(key == values.get("profile"))
            item.set_sensitive(key in values.get("profile_choices", []))
        self.fan_row.set_visible(values.get("fan_control", False))
        for key, item in self.fans.items():
            item.set_active(key == values.get("fan_preference"))
        charge = values.get("charge_limit")
        self.charge.set_sensitive(charge is not None)
        self.charge_apply.set_sensitive(charge is not None)
        if charge is not None and charge != self.power_values.get("charge_limit"):
            self.charge.set_value(charge)
        self.power_values = values
        for key, unit in (("package_watts", "W"), ("tctl_celsius", "°C")):
            metric = values.get(key)
            self.readouts[key].set_label(f"{metric:.1f} {unit}" if isinstance(metric, (float, int)) else "—")
        speeds = values.get("fan_rpm", [None, None])
        self.readouts["fan_rpm"].set_label(" / ".join(f"{rpm:,}" if rpm is not None else "—" for rpm in speeds))
        self.syncing = False

    def import_page(self):
        page = self.page_layout("Import from Zorin")
        pane = self.section("Bring over your setup")
        pane.append(label("Shut down the Zorin door and close Brave on Corridor before importing.", "quiet"))
        options = Gtk.Box(spacing=12, homogeneous=True)
        for title, detail, symbol in (
            ("Terminal & fonts", "Alacritty, zsh, Oh My Zsh customizations and fonts",
             "utilities-terminal-symbolic"),
            ("Brave profile", "Bookmarks, open tabs, extensions and preferences", "web-browser-symbolic"),
        ):
            tile = column(7)
            tile.add_css_class("setting-row")
            heading = action(title, symbol, 19)
            heading.add_css_class("field-label")
            tile.append(heading)
            tile.append(label(detail, "quiet"))
            options.append(tile)
        pane.append(options)
        pane.append(label("Brave passwords and cookies stay in Zorin. Use Brave Sync to move saved passwords.",
                          "quiet", wrap=True))
        page.append(pane)

        progress = surface("settings-section", 12)
        feedback = column(6)
        heading = Gtk.Box(spacing=9)
        self.import_status = label("Ready to import", "section-title")
        heading.append(self.import_status)
        self.import_spinner = Gtk.Spinner(visible=False, valign=Gtk.Align.CENTER)
        heading.append(self.import_spinner)
        feedback.append(heading)
        self.import_detail = label("Corridor reads the Zorin disk without changing it.", "quiet", wrap=True)
        feedback.append(self.import_detail)
        progress.append(feedback)
        footer = Gtk.Box(spacing=10)
        self.import_picker = Gtk.DropDown(visible=False, valign=Gtk.Align.CENTER)
        self.import_picker.connect("notify::selected", lambda *_: self.sync_import_button())
        footer.append(self.import_picker)
        self.import_button = Gtk.Button(label="Import from Zorin", halign=Gtk.Align.START)
        self.import_button.add_css_class("import-primary")
        self.import_button.connect("clicked", self.start_import)
        footer.append(self.import_button)
        progress.append(footer)
        page.append(progress)
        return page

    def sync_import_button(self):
        self.import_button.set_sensitive(
            not self.import_reading and (not self.import_accounts or
                                         0 < self.import_picker.get_selected() <= len(self.import_accounts)))

    def start_import(self, _button):
        operation = {"action": "start"}
        if self.import_accounts:
            chosen = self.import_picker.get_selected()
            if not 0 < chosen <= len(self.import_accounts):
                return
            operation["uid"] = self.import_accounts[chosen - 1]["uid"]
        self.render_import({"ok": True, "state": "reading"})
        self.request("import", operation)

    def render_import(self, response):
        state = response.get("state")
        self.import_reading = state == "reading"
        self.import_spinner.set_visible(self.import_reading)
        self.import_spinner.set_spinning(self.import_reading)
        self.import_accounts = response.get("accounts", []) if state == "choose" else []
        self.import_picker.set_visible(bool(self.import_accounts))
        if self.import_accounts:
            self.import_picker.set_model(Gtk.StringList.new(
                ["Choose a Zorin account", *[row["name"] for row in self.import_accounts]]
            ))
            self.import_picker.set_selected(0)
        self.import_detail.remove_css_class("notice-error")
        self.import_button.set_label("Import from Zorin")
        if not response.get("ok"):
            title = "Import couldn’t finish"
            detail = response.get("error", "Try importing again.")
            self.import_detail.add_css_class("notice-error")
            self.import_button.set_label("Try again")
        elif state == "reading":
            title, detail = "Importing from Zorin…", "Reading the disk and preparing your settings."
        elif state == "choose":
            title, detail = "Choose your Zorin account", "More than one account has a home folder."
            self.import_button.set_label("Import this account")
        elif state == "complete":
            title = "Import complete"
            imported = response.get("imported", [])
            lines = ["Imported " + ", ".join(imported) + "."]
            missing = [item for item in IMPORT_ITEMS if item not in imported]
            if missing:
                lines.append("Skipped items with no eligible files — " + ", ".join(missing) + ".")
            if response.get("backup"):
                lines.append("Replaced files were saved in your private import archive.")
            detail = "\n".join(lines)
            self.import_button.set_label("Import again")
        else:
            title, detail = "Ready to import", "Corridor reads the Zorin disk without changing it."
        self.import_status.set_label(title)
        self.import_detail.set_label(detail)
        self.sync_import_button()

    def agent_page(self, clear_history):
        page = self.page_layout("Ajan")
        designs = self.section("Ajan tasarımı")
        page.append(designs)
        choices = Gtk.Grid(column_homogeneous=True, column_spacing=16, row_spacing=12)
        designs.append(choices)
        self.agent_style_buttons = {}
        current_style = agent_style()
        for index, (key, title, description) in enumerate((
            ("a", "A · Süzülen küre — varsayılan / önerilen", "Üst ortada serbest küre ve küçük durum çipi."),
            ("b", "B · Kenar parlaması", "Ekran çevresinde renkli ışık ve üstte küçük küre."),
            ("c", "C · Üst kapsül", "Küre, durum ve mikrofon üstte tek yatay kapsülde."),
            ("d", "D · Alt kapsül", "Küre ve ses dalgası ekranın alt ortasında."),
        )):
            content = column(2)
            content.append(label(title, "field-label"))
            content.append(label(description, "quiet", wrap=True))
            button = Gtk.CheckButton(child=content)
            if self.agent_style_buttons:
                button.set_group(next(iter(self.agent_style_buttons.values())))
            button.set_active(key == current_style)
            button.set_sensitive(self.change_agent_style is not None)
            self.agent_style_buttons[key] = button
            choices.attach(button, index % 2, index // 2, 1, 1)
        # Connect after initializing the entire group so opening Settings never writes a file.
        for key, button in self.agent_style_buttons.items():
            button.connect("toggled", self.select_agent_style, key)
        pane = self.section("Ajan servisi")
        page.append(pane)

        from home_assistant import configuration
        endpoint = configuration()
        self.execute = Gtk.CheckButton(label="Gerçek kip · İzinli işlemleri laptopta sormadan çalıştır")
        self.execute.set_active(bool(endpoint and endpoint.execute))
        self.execute.set_sensitive(endpoint is not None and self.change_mode is not None)
        pane.append(self.execute)
        pane.append(label("Kapalıyken yalnızca önizleme gösterilir. Kip değişikliği hemen kaydedilir.",
                          "quiet", wrap=True))

        def toggle(button):
            enabled = button.get_active()
            try:
                self.change_mode(enabled)
            except (OSError, ValueError):
                with button.handler_block(handler):
                    button.set_active(not enabled)
                self.agent_notice.set_label("Kip kaydedilemedi. Kullanıcı assistant.toml dosyasını kontrol edin.")
            else:
                self.agent_notice.set_label("Gerçek kip açık." if enabled else "Kuru deneme açık.")

        handler = self.execute.connect("toggled", toggle)
        pane.append(label("Bağlantı ayarları · ~/.config/corridor/assistant.toml",
                          "field-label", wrap=True))
        self.agent_wake = Gtk.Switch(active=wake_enabled(), valign=Gtk.Align.CENTER)
        self.agent_wake.update_property([Gtk.AccessibleProperty.LABEL], ["Sesle uyandır (Jarvis)"])
        self.agent_wake.set_sensitive(self.change_wake is not None)
        wake_row = Gtk.Box(spacing=12)
        wake_row.append(label("Sesle uyandır (Jarvis)", "field-label", hexpand=True))
        wake_row.append(self.agent_wake)
        pane.append(wake_row)
        pane.append(label("Açıkken mikrofon kart gizliyken de sunucuya akar. Ses laptopta "
                          "kaydedilmez; hoparlörden ses çalınmaz.", "quiet", wrap=True))
        self.agent_wake.connect("notify::active", self.select_wake)
        self.agent_visible = Gtk.CheckButton(label="Ajan kartını ana ekranda göster")
        pane.append(self.agent_visible)
        buttons = Gtk.Box(spacing=10)
        save = Gtk.Button(label="Kaydet")
        save.connect("clicked", self.save_agent)
        buttons.append(save)
        reset = Gtk.Button(label="Geçmişi temizle")

        def clear_saved_history(*_):
            clear_history()
            self.agent_notice.set_label("Geçmiş temizlendi.")

        reset.connect("clicked", clear_saved_history)
        buttons.append(reset)
        pane.append(buttons)
        self.agent_notice = label("", "field-label", wrap=True)
        pane.append(self.agent_notice)
        self.sync_agent()
        return page

    def select_wake(self, switch, *_):
        if self.syncing:
            return
        enabled = switch.get_active()
        try:
            self.change_wake(enabled)
        except (OSError, ValueError):
            self.syncing = True
            switch.set_active(wake_enabled())
            self.syncing = False
            self.agent_notice.set_label("Sesle uyandırma tercihi kaydedilemedi.")
        else:
            self.agent_notice.set_label("Sesle uyandırma açık." if enabled else "Sesle uyandırma kapalı.")

    def select_agent_style(self, button, value):
        if self.syncing or not button.get_active():
            return
        try:
            save_agent_style(value)
        except (OSError, ValueError):
            self.syncing = True
            try:
                self.agent_style_buttons[agent_style()].set_active(True)
            finally:
                self.syncing = False
            self.agent_notice.set_label("Tasarım kaydedilemedi. Kullanıcı agent-style dosyasını kontrol edin.")
            return
        self.change_agent_style(value)
        self.agent_notice.set_label("Tasarım kaydedildi ve hemen uygulandı.")

    def sync_agent(self):
        self.agent_visible.set_active(self.preferences["agent_visible"])
        syncing, self.syncing = self.syncing, True
        try:
            self.agent_wake.set_active(wake_enabled())
        finally:
            self.syncing = syncing

    def save_agent(self, *_):
        self.change(agent_visible=self.agent_visible.get_active())

    def shortcuts(self):
        page = self.page_layout("Shortcuts")
        pane = self.section("Keyboard & touchpad")
        page.append(pane)
        for keys, description in SHORTCUTS:
            row = Gtk.Box(spacing=18)
            row.add_css_class("shortcut-row")
            row.append(label(description, "field-label", hexpand=True))
            row.append(label(keys, "keycap"))
            pane.append(row)
        return page
