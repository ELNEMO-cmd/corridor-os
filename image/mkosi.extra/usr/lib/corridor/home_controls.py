"""Attached Home panels for everyday hardware and session controls."""

import json

from gi.repository import Gio, GLib, Gtk, Pango

from home_glass import glass_popover
from home_levels import query
from home_widgets import clear, column, ellipsize, icon, label, lazy_popover

POWER_MODES = (
    ("quiet", "Power saver", "power-profile-power-saver-symbolic"),
    ("balanced", "Balanced", "power-profile-balanced-symbolic"),
    ("performance", "Performance", "power-profile-performance-symbolic"),
)


def note(text=""):
    item = label(text, "flyout-note", wrap=True, max_width_chars=42, wrap_mode=Pango.WrapMode.WORD_CHAR,
                 visible=bool(text))
    item.connect("notify::label", lambda label, _: label.set_visible(bool(label.get_label())))
    return item


def button(text, symbol, callback):
    item = Gtk.Button(child=control_row(text, symbol), css_classes=["flyout-action"])
    item.connect("clicked", callback)
    return item


def heading(title, symbol):
    header = Gtk.Box(spacing=8, css_classes=["flyout-heading"])
    header.append(icon(symbol, 20))
    header.append(ellipsize(label(title, "popover-title", hexpand=True), 28))
    return header


def flyout(title, symbol):
    body = column(8, width_request=320)
    body.append(heading(title, symbol))
    return body


def control_row(title, symbol, subtitle=None, detail=None):
    row = Gtk.Box(spacing=8)
    row.append(icon(symbol, 19))
    text = column(2, hexpand=True)
    text.append(ellipsize(label(title, "flyout-row-title"), 32))
    if subtitle:
        text.append(ellipsize(label(subtitle, "flyout-note"), 36))
    row.append(text)
    if detail is not None:
        row.append(detail)
    return row


class ToggleTile(Gtk.Button):
    def __init__(self, title, symbol, change, sensitive=False):
        content = column(4)
        top = Gtk.Box(spacing=4)
        glyph = icon(symbol, 20)
        glyph.set_halign(Gtk.Align.START)
        glyph.set_hexpand(True)
        top.append(glyph)
        self.indicator = Gtk.Box(css_classes=["toggle-indicator"], valign=Gtk.Align.CENTER)
        top.append(self.indicator)
        content.append(top)
        content.append(label(title, "flyout-row-title"))
        self.caption = label("—", "flyout-note")
        content.append(self.caption)
        super().__init__(child=content, sensitive=sensitive, css_classes=["toggle-tile"])
        self.update_property([Gtk.AccessibleProperty.LABEL], [title])
        self.connect("clicked", lambda _: change())

    def reflect(self, state):
        self.set_sensitive(state is not None)
        self.caption.set_label("Unavailable" if state is None else "On" if state else "Off")
        self.update_state([Gtk.AccessibleState.PRESSED], [Gtk.AccessibleTristate.TRUE if state else
                                                        Gtk.AccessibleTristate.FALSE])
        if state:
            self.add_css_class("on")
        else:
            self.remove_css_class("on")


def level_row(title, symbol, channel, popover, can_mute=False):
    group = column(4, css_classes=["flyout-level"])
    header = Gtk.Box(spacing=8)
    header.append(icon(symbol, 18))
    header.append(label(title, "flyout-row-title", hexpand=True))
    value = label("—", "flyout-value")
    header.append(value)
    group.append(header)
    track = Gtk.Box(spacing=8)
    scale = Gtk.Scale.new_with_range(Gtk.Orientation.HORIZONTAL, 0, 100, 1)
    scale.set_draw_value(False)
    scale.set_hexpand(True)
    scale.update_property([Gtk.AccessibleProperty.LABEL], [title])
    track.append(scale)
    handler = scale.connect("value-changed", lambda item: channel.set(round(item.get_value())))
    mute = None
    if can_mute:
        mute = Gtk.Button(icon_name="audio-volume-muted-symbolic", tooltip_text="Mute", css_classes=["flyout-icon-button"])
        mute.connect("clicked", lambda _: channel.set("mute"))
        track.append(mute)
    group.append(track)
    warning = note()
    warning.set_visible(False)
    group.append(warning)

    def reflect(level):
        scale.set_sensitive(level is not None)
        value.set_label("—" if level is None else "Muted" if level.muted else f"{level.percent}%")
        warning.set_label(level.warning if level is not None else "")
        if mute is not None:
            muted = level is not None and level.muted
            mute.set_sensitive(level is not None)
            mute.set_tooltip_text("Unmute" if muted else "Mute")
            mute.update_property([Gtk.AccessibleProperty.LABEL], ["Unmute" if muted else "Mute"])
            mute.set_icon_name("audio-volume-high-symbolic" if muted else "audio-volume-muted-symbolic")
        if level is not None:
            with scale.handler_block(handler):
                scale.set_range(level.minimum, 100)
                scale.set_value(level.percent)

    channel.listen(reflect, popover)
    return group


def network_records(output):
    networks = {}
    for line in (output or "").splitlines():
        active, separator, fields = line.partition(":")
        if not separator:
            continue
        signal, security, name = (fields.split(":", 2) + ["", ""])[:3]
        if not name or not signal.isdecimal():
            continue
        strength = min(100, int(signal))
        current = active == "*"
        old = networks.get(name)
        if old is None or (current, strength) > old[:2]:
            networks[name] = (current, strength, security not in ("", "--"))
    return sorted(networks.items(), key=lambda item: (-item[1][0], -item[1][1], item[0].casefold()))


def select_list(body, max_height=240):
    rows = column(8)
    scroll = Gtk.ScrolledWindow(hscrollbar_policy=Gtk.PolicyType.NEVER, min_content_height=48,
                                max_content_height=max_height, propagate_natural_height=True, child=rows)
    body.append(scroll)
    return rows


class Controls:
    def __init__(self, app, levels):
        self.levels = levels
        self.night = None
        self.night_tile = None
        app.connect("shutdown", self.stop_night)

    def stop_night(self, *_):
        if self.night is not None:
            self.night.force_exit()
            self.night = None

    def toggle_night(self, status):
        if self.night:
            self.stop_night()
        else:
            try:
                self.night = Gio.Subprocess.new(
                    ["wlsunset", "-S", "07:00", "-s", "20:00", "-t", "3800"],
                    Gio.SubprocessFlags.NONE,
                )
            except GLib.Error:
                status.set_label("Night light is unavailable.")
                return

            def exited(process, result):
                process.wait_finish(result)
                if self.night is process:
                    self.night = None
                    self.night_tile.reflect(False)
                    status.set_label("Night light could not stay active.")
            self.night.wait_async(None, exited)
        status.set_label("")
        self.night_tile.reflect(bool(self.night))

    def quick_settings(self, open_wifi, power_panel):
        body = flyout("Quick settings", "emblem-system-symbolic")
        popover = glass_popover(body, x=-16)
        status = note()

        def radio(title, symbol, read, parse, write):
            state = None

            def refresh():
                def shown(output):
                    nonlocal state
                    state = None if output is None else parse(output)
                    tile.reflect(state)
                query(read, shown)

            def change():
                tile.set_sensitive(False)

                def changed(output):
                    status.set_label("The setting could not be changed." if output is None else "")
                    refresh()
                query([*write, "off" if state else "on"], changed)

            tile = ToggleTile(title, symbol, change)
            popover.connect("map", lambda _: refresh())
            return tile

        toggles = Gtk.Box(homogeneous=True, spacing=8)
        toggles.append(radio("Wi-Fi", "network-wireless-symbolic",
                             ["nmcli", "radio", "wifi"], lambda text: text == "enabled", ["nmcli", "radio", "wifi"]))
        toggles.append(radio(
            "Bluetooth", "bluetooth-active-symbolic", ["bluetoothctl", "show"],
            lambda text: next((line.strip() == "Powered: yes" for line in text.splitlines()
                               if line.strip().startswith("Powered:")), None),
            ["bluetoothctl", "power"],
        ))
        self.night_tile = ToggleTile("Night light", "weather-clear-night-symbolic", lambda: self.toggle_night(status))
        self.night_tile.set_tooltip_text("Warmer display between 20:00 and 07:00")
        self.night_tile.reflect(bool(self.night))
        toggles.append(self.night_tile)
        body.append(toggles)
        body.append(level_row("Brightness", "display-brightness-symbolic", self.levels.brightness, popover))
        body.append(level_row("Volume", "audio-volume-high-symbolic", self.levels.audio, popover, can_mute=True))
        body.append(button("Wi-Fi networks", "network-wireless-symbolic",
                           lambda _: popover.dismiss(open_wifi)))
        power = Gtk.MenuButton(child=control_row("Battery & power", "battery-symbolic"),
                               css_classes=["flyout-action"])
        lazy_popover(power, power_panel)
        body.append(power)
        body.append(status)
        return popover

    def wifi(self):
        body = flyout("Wi-Fi networks", "network-wireless-symbolic")
        popover = glass_popover(body, x=-16)
        rows = select_list(body)
        status = note()
        body.append(status)
        credentials = column(8, visible=False)
        password = Gtk.PasswordEntry(show_peek_icon=True, placeholder_text="Network password")
        credentials.append(password)
        connect = button("Connect", "network-wireless-symbolic", lambda _: password.emit("activate"))
        credentials.append(connect)
        body.append(credentials)
        selected = None
        scan = 0

        def reset():
            nonlocal selected, scan
            scan += 1
            selected = None
            password.set_text("")
            credentials.set_visible(False)

        def command(argv, message, done, data=None):
            rows.set_sensitive(False)
            status.set_label(message)

            def finished(output):
                rows.set_sensitive(True)
                if popover.get_mapped():
                    done(output)
            query(argv, finished, timeout=35, data=data)

        def join(name, secret=None):
            reset()
            argv = ["nmcli", "--wait", "30"]
            if secret is not None:
                argv.append("--ask")
            command([*argv, "device", "wifi", "connect", name], "Connecting…",
                    lambda output: scan_networks("Connection failed." if output is None else ""),
                    data=secret + "\n" if secret is not None else None)

        def choose(name, protected):
            nonlocal selected
            reset()
            revision = scan

            def checked(output):
                nonlocal selected
                if scan != revision or not popover.get_mapped():
                    return
                if name in (output or "").splitlines():
                    command(["nmcli", "--wait", "30", "connection", "up", "id", name], "Connecting…",
                            lambda result: scan_networks("Connection failed." if result is None else ""))
                elif protected:
                    selected = name
                    status.set_label(f"Password for {name}")
                    credentials.set_visible(True)
                    password.grab_focus()
                else:
                    join(name)
            query(["nmcli", "-t", "-e", "no", "-f", "NAME", "connection", "show"], checked)

        def submit(_):
            if selected and password.get_text():
                join(selected, password.get_text())
        password.connect("activate", submit)

        def scan_networks(message="", rescan="auto"):
            reset()
            revision = scan
            clear(rows)
            rows.set_sensitive(True)
            status.set_label(message or "Scanning…")

            def loaded(output):
                if scan != revision or not popover.get_mapped():
                    return
                networks = network_records(output)
                status.set_label(message or ("" if networks else "No Wi-Fi networks available."))
                for name, (active, strength, protected) in networks[:48]:
                    signal = ("excellent" if strength >= 80 else "good" if strength >= 55 else
                              "ok" if strength >= 30 else "weak")
                    accessory = label("Connected", "flyout-selected") if active else (
                        icon("system-lock-screen-symbolic", 15) if protected else icon("go-next-symbolic", 15))
                    content = control_row(name, f"network-wireless-signal-{signal}-symbolic",
                                          f"{strength}% · {'Secured' if protected else 'Open'}", accessory)
                    if active:
                        item = content
                        item.set_css_classes(["flyout-action", "flyout-current"])
                    else:
                        item = Gtk.Button(child=content, css_classes=["flyout-action"])
                        item.connect("clicked", lambda _, name=name, protected=protected: choose(name, protected))
                    rows.append(item)
            query(["nmcli", "-t", "-e", "no", "-f", "IN-USE,SIGNAL,SECURITY,SSID",
                   "device", "wifi", "list", "--rescan", rescan], loaded, timeout=8)

        def saved_networks():
            reset()
            revision = scan
            clear(rows)
            status.set_label("Saved networks")

            def loaded(output):
                if scan != revision or not popover.get_mapped():
                    return
                saved = []
                for line in (output or "").splitlines():
                    kind, uuid, name = (line.split(":", 2) + ["", ""])[:3]
                    if kind in ("802-11-wireless", "wifi") and uuid and name:
                        saved.append((uuid, name))
                if not saved:
                    rows.append(note("No saved networks."))

                def confirm(uuid, name):
                    clear(rows)
                    rows.append(note(f"Forget {name}?"))
                    rows.append(button("Cancel", "go-previous-symbolic", lambda _: saved_networks()))
                    rows.append(button("Forget network", "user-trash-symbolic",
                                       lambda _: command(["nmcli", "connection", "delete", "uuid", uuid],
                                                         "Forgetting network…", lambda result: saved_networks()
                                                         if result is not None else status.set_label("Could not forget the network."))))

                for uuid, name in saved[:48]:
                    rows.append(button(name, "document-open-recent-symbolic",
                                       lambda _, uuid=uuid, name=name: confirm(uuid, name)))
            query(["nmcli", "-t", "-e", "no", "-f", "TYPE,UUID,NAME", "connection", "show"], loaded)

        footer = Gtk.Box(spacing=8, homogeneous=True)
        footer.append(button("Rescan", "view-refresh-symbolic", lambda _: scan_networks(rescan="yes")))
        footer.append(button("Saved networks", "document-open-recent-symbolic", lambda _: saved_networks()))
        body.append(footer)
        popover.connect("map", lambda _: scan_networks())
        popover.connect("unmap", lambda _: reset())
        return popover

    def audio(self):
        body = flyout("Audio output", "audio-speakers-symbolic")
        popover = glass_popover(body, x=-16)
        body.append(level_row("Volume", "audio-volume-high-symbolic", self.levels.audio, popover, can_mute=True))
        body.append(label("Output devices", "flyout-section"))
        rows = select_list(body, max_height=176)
        status = note()
        body.append(status)
        revision = 0

        def refresh():
            nonlocal revision
            revision += 1
            serial = revision

            def sinks(output):
                if serial != revision or not popover.get_mapped():
                    return
                try:
                    devices = json.loads(output or "[]")
                    if not isinstance(devices, list):
                        devices = []
                except ValueError:
                    devices = []

                def selected(default):
                    if serial != revision or not popover.get_mapped():
                        return
                    clear(rows)
                    status.set_label("" if devices else "No audio outputs available.")
                    devices.sort(key=lambda sink: not isinstance(sink, dict) or sink.get("name") != default)
                    for sink in (item for item in devices[:48] if isinstance(item, dict)):
                        name = sink.get("name")
                        if not name:
                            continue
                        current = name == default
                        detail = label("Selected", "flyout-selected") if current else icon("go-next-symbolic", 15)
                        row = control_row(sink.get("description") or name, "audio-speakers-symbolic", detail=detail)
                        if current:
                            row.set_css_classes(["flyout-action", "flyout-current"])
                            rows.append(row)
                            continue
                        item = Gtk.Button(child=row, css_classes=["flyout-action"])

                        def choose(_, name=name):
                            rows.set_sensitive(False)

                            def done(result):
                                rows.set_sensitive(True)
                                if result is None:
                                    status.set_label("Could not switch audio output.")
                                else:
                                    refresh()
                            query(["pactl", "set-default-sink", name], done)
                        item.connect("clicked", choose)
                        rows.append(item)
                query(["pactl", "get-default-sink"], selected)
            query(["pactl", "-f", "json", "list", "sinks"], sinks)

        self.levels.watch_outputs(popover, refresh)
        return popover

    def power(self, request, show_settings, battery):
        body = flyout("Battery & power", "battery-symbolic")
        popover = glass_popover(body, x=-16)
        charge = label("—", "flyout-value")
        body.append(control_row("Battery", "battery-symbolic", detail=charge))
        body.append(label("Power mode", "flyout-section"))
        choices = column(8)
        body.append(choices)
        status = note()
        body.append(status)
        body.append(button("More power settings", "emblem-system-symbolic",
                           lambda _: popover.dismiss(show_settings)))

        def refresh():
            clear(choices)
            status.set_label("")
            try:
                charge.set_label(f"{int((battery / 'capacity').read_text())}% · {(battery / 'status').read_text().strip()}")
            except (OSError, TypeError, ValueError):
                charge.set_label("Unavailable")

            def loaded(values):
                if not popover.get_mapped():
                    return
                current = values.get("profile")
                for key, title, symbol in POWER_MODES:
                    active = current == key
                    detail = label("Selected", "flyout-selected") if active else icon("go-next-symbolic", 15)
                    row = control_row(title, symbol, detail=detail)
                    if active:
                        row.set_css_classes(["flyout-action", "flyout-current"])
                        choices.append(row)
                        continue
                    item = Gtk.Button(child=row, css_classes=["flyout-action"],
                                      sensitive=key in values.get("profile_choices", []))

                    def choose(_, key=key):
                        choices.set_sensitive(False)

                        def done(result):
                            choices.set_sensitive(True)
                            if result.get("ok"):
                                refresh()
                            else:
                                status.set_label(result.get("error", "Could not change the power mode."))
                        request({"command": "power", "action": "profile", "value": key}, done)
                    item.connect("clicked", choose)
                    choices.append(item)
                if not values.get("ok"):
                    status.set_label("Power modes unavailable.")
            request({"command": "power", "action": "status"}, loaded)
        popover.connect("map", lambda _: refresh())
        return popover

    def notifications(self):
        body = flyout("Notifications", "preferences-system-notifications-symbolic")
        popover = glass_popover(body, x=-16)
        toolbar = Gtk.Box(spacing=8, homogeneous=True)
        body.append(toolbar)
        rows = select_list(body, max_height=288)
        status = note()
        body.append(status)
        refresh_generation = 0

        def refresh():
            nonlocal refresh_generation
            refresh_generation += 1
            serial = refresh_generation
            clear(rows)
            records = {}

            def loaded(kind, text):
                if serial != refresh_generation or not popover.get_mapped():
                    return
                try:
                    entries = json.loads(text) if text is not None else None
                except ValueError:
                    entries = None
                if isinstance(entries, dict):
                    entries = entries.get("data")
                    if isinstance(entries, list) and len(entries) == 1 and isinstance(entries[0], list):
                        entries = entries[0]
                records[kind] = None if not isinstance(entries, list) else [
                    item for item in entries[:60] if isinstance(item, dict)
                    and notification_field(item, "app_name") != "Corridor OSD"
                ][:20]
                if len(records) != 2:
                    return
                dismiss.set_sensitive(bool(records["list"]))
                if any(entries is None for entries in records.values()):
                    rows.append(note("Notification service unavailable."))
                    return
                if not any(records.values()):
                    rows.append(note("No recent notifications."))
                for title, kind in (("Active", "list"), ("History", "history")):
                    if not records[kind]:
                        continue
                    rows.append(label(title, "flyout-section"))
                    for item in records[kind]:
                        app = notification_field(item, "app_name")
                        title = notification_field(item, "summary") or app or "Notification"
                        text = notification_field(item, "body")
                        row = column(4, css_classes=["notification-row"])
                        row.append(heading(title[:100], "mail-unread-symbolic"))
                        detail = note(text[:500] or app)
                        detail.set_lines(4)
                        detail.set_ellipsize(Pango.EllipsizeMode.END)
                        row.append(detail)
                        rows.append(row)

            def dnd_state(output):
                if serial == refresh_generation and popover.get_mapped():
                    dnd.reflect(None if output is None else "do-not-disturb" in output.splitlines())

            query(["makoctl", "mode"], dnd_state)
            for kind in ("list", "history"):
                query(["makoctl", kind, "-j"], lambda result, kind=kind: loaded(kind, result))

        def change(*argv):
            dnd.set_sensitive(False)
            dismiss.set_sensitive(False)

            def done(output):
                status.set_label("Could not update notifications." if output is None else "")
                if popover.get_mapped():
                    refresh()
            query(["makoctl", *argv], done)

        dnd = ToggleTile("Do not disturb", "notifications-disabled-symbolic", lambda: change("mode", "-t", "do-not-disturb"))
        dismiss = button("Dismiss active", "edit-clear-all-symbolic", lambda _: change("dismiss", "-a"))
        toolbar.append(dnd)
        toolbar.append(dismiss)
        popover.connect("map", lambda _: refresh())
        popover.connect("unmap", lambda _: clear(rows))
        return popover


def notification_field(item, key):
    value = item.get(key)
    if isinstance(value, dict):
        value = value.get("data")
    return value if isinstance(value, str) else ""
