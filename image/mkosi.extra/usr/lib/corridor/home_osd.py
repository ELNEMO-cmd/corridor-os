"""Ephemeral level feedback, drawn by the existing Home window."""

from gi.repository import GLib, Gtk

from home_motion import MotionBin
from home_widgets import icon, label, surface


class LevelOSD:
    def __init__(self, overlay):
        self.panel = surface("level-osd", 12, width_request=270)
        self.motion = MotionBin(self.panel, halign=Gtk.Align.CENTER, valign=Gtk.Align.END,
                                visible=False, can_target=False)
        overlay.add_overlay(self.motion)
        row = Gtk.Box(spacing=10)
        self.symbol = icon("display-brightness-symbolic", 20)
        row.append(self.symbol)
        self.title = label("", "field-label", hexpand=True)
        row.append(self.title)
        self.value = label("", "metric-value")
        row.append(self.value)
        self.panel.append(row)
        self.meter = Gtk.ProgressBar()
        self.panel.append(self.meter)
        self.timer = None

    def update(self, title, level):
        if level is not None and self.timer is not None and self.title.get_label() == title:
            self.render(title, min(level.percent, 100), level.muted)

    def render(self, title, percent, muted):
        self.title.set_label(title)
        self.value.set_label("Muted" if muted else f"{percent}%")
        self.symbol.set_from_icon_name(
            "display-brightness-symbolic" if title == "Brightness" else
            "audio-volume-muted-symbolic" if muted else "audio-volume-high-symbolic"
        )
        self.meter.set_fraction(percent / 100)

    def show(self, title, percent, muted):
        if self.timer is not None:
            GLib.source_remove(self.timer)
        entering = not self.motion.get_visible() or self.motion.on_finish is not None
        self.render(title, percent, muted)
        self.motion.set_visible(True)
        if entering:
            self.motion.play()
        self.timer = GLib.timeout_add(1100, self.dismiss)

    def dismiss(self):
        self.timer = None
        self.motion.play(leaving=True, done=self.hide)
        return GLib.SOURCE_REMOVE

    def hide(self):
        if self.timer is not None:
            GLib.source_remove(self.timer)
            self.timer = None
        self.motion.stop()
        self.motion.set_visible(False)
        return GLib.SOURCE_REMOVE
