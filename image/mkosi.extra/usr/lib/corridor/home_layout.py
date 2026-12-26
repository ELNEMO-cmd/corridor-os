"""Compose the same live Home controls in three layouts without rebuilding them."""

from gi.repository import Gtk

from home_motion import MotionBin
from home_widgets import column


def mount(container, *widgets):
    for widget in widgets:
        parent = widget.get_parent()
        if parent is not None:
            parent.remove(widget)
        container.append(widget)


class HomeLayout:
    def __init__(self, host, hero, system, quick, media, doors, shelf, details, details_button, agent, redraw_glass):
        self.host = host
        self.redraw_glass = redraw_glass
        self.hero, self.system, self.quick, self.media, self.doors, self.shelf = (
            MotionBin(child) for child in (hero, system, quick, media, doors, shelf)
        )
        self.agent = MotionBin(agent)
        # The Agent lives in the small orb at the top; this grid tile would be a second one.
        self.agent.set_visible(False)
        self.shelf.set_halign(Gtk.Align.CENTER)
        for panel in (hero, system, quick, media, doors):
            panel.set_hexpand(True)
        self.media.set_visible(media.get_visible())
        media.connect("notify::visible", lambda widget, _: self.media.set_visible(widget.get_visible()))
        self.details, self.details_button = details, details_button
        self.body = None
        self.variant = None

    def change(self, variant):
        if variant == self.variant:
            return
        self.variant = variant
        previous = self.body
        self.quick.set_hexpand(variant == "dashboard")
        self.quick.get_first_child().set_size_request(350 if variant == "minimal" else -1, -1)
        self.body = column()
        self.details_button.set_visible(variant == "minimal")
        self.system.get_first_child().get_first_child().set_visible(variant != "minimal")
        self.hero.get_first_child().paint_glass = variant == "dashboard"
        self.doors.get_first_child().set_halign(Gtk.Align.FILL if variant == "dashboard" else Gtk.Align.START)
        if variant == "classic":
            self.classic()
        elif variant == "minimal":
            self.minimal()
        else:
            self.dashboard()
        content = self.body
        self.body = column()
        self.body.set_css_classes(["landing", "layout-" + variant])
        scroll = Gtk.ScrolledWindow(child=content, vexpand=True)
        for adjustment in (scroll.get_hadjustment(), scroll.get_vadjustment()):
            adjustment.connect("value-changed", lambda _: self.redraw_glass())
        self.body.append(scroll)
        mount(self.body, self.shelf)
        if previous is not None:
            self.host.remove(previous)
        self.host.append(self.body)

    def play(self):
        for widget in (self.hero, self.system, self.quick, self.media, self.doors, self.shelf, self.agent):
            if widget.get_mapped():
                widget.play()

    def classic(self):
        upper = Gtk.Box(spacing=34, hexpand=True, vexpand=True)
        main = column(22, hexpand=True, valign=Gtk.Align.START)
        rail = column(16, valign=Gtk.Align.START, width_request=382, hexpand=False)
        upper.append(main)
        upper.append(rail)
        mount(main, self.hero, self.doors, self.agent)
        mount(rail, self.system, self.quick, self.media)
        self.body.append(upper)

    def minimal(self):
        upper = Gtk.Box(spacing=24, valign=Gtk.Align.START)
        doors = column(hexpand=True)
        upper.append(doors)
        mount(doors, self.doors)
        mount(upper, self.quick)
        center = column(vexpand=True, valign=Gtk.Align.FILL)
        clock = column(halign=Gtk.Align.CENTER, valign=Gtk.Align.CENTER, vexpand=True)
        center.append(clock)
        self.body.append(upper)
        self.body.append(center)
        mount(clock, self.hero)
        mount(center, self.agent)
        mount(self.details, self.system, self.media)

    def dashboard(self):
        center = column(halign=Gtk.Align.CENTER, valign=Gtk.Align.CENTER, vexpand=True)
        board = Gtk.Grid(column_spacing=22, row_spacing=20, column_homogeneous=True,
                         width_request=1022)
        for widget, x, y in (
            (self.hero, 0, 0), (self.system, 1, 0), (self.doors, 0, 1),
            (self.quick, 1, 1), (self.media, 1, 2), (self.agent, 0, 2),
        ):
            if (parent := widget.get_parent()) is not None:
                parent.remove(widget)
            board.attach(widget, x, y, 1, 1)
        center.append(board)
        self.body.append(center)
