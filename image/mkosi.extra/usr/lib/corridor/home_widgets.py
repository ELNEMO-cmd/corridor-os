"""Small GTK building blocks shared by Home and Settings."""

from gi.repository import Gtk, Pango

from home_glass import GlassBox


def column(spacing=0, **properties):
    return Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=spacing, **properties)


def label(text="", style="", **properties):
    item = Gtk.Label(label=text, xalign=0, **properties)
    if style:
        item.add_css_class(style)
    return item


def ellipsize(item, limit):
    item.set_ellipsize(Pango.EllipsizeMode.END)
    item.set_max_width_chars(limit)
    return item


def surface(style, spacing=0, **properties):
    if style == "settings-section":
        item = column(spacing, **properties)
    else:
        item = GlassBox(orientation=Gtk.Orientation.VERTICAL, spacing=spacing, **properties)
    item.add_css_class("glass")
    item.add_css_class(style)
    return item


def icon(name, size=20):
    return Gtk.Image(icon_name=name, pixel_size=size)


def action(text, symbol, size=20):
    row = Gtk.Box(spacing=10)
    row.append(icon(symbol, size))
    row.append(label(text))
    return row


def clear(box):
    while (child := box.get_first_child()) is not None:
        box.remove(child)


def lazy_popover(trigger, build):
    """GTK calls its create callback on every opening. Keep one panel per trigger."""
    def ensure(button, *_):
        if button.get_popover() is None:
            button.set_popover(build())

    trigger.set_create_popup_func(ensure)
