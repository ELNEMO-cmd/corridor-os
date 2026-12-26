"""Installed host applications and the kiosk user's dock and launch history."""

import json
from pathlib import Path

from gi.repository import Gdk, Gio, GLib, Gtk

from home_glass import GlassBox
from home_motion import MotionBin
from home_preferences import atomic_text, preferences_path
from home_widgets import action, column, ellipsize, label


def executable(app):
    return app.get_executable() and GLib.find_program_in_path(app.get_executable())


def installed_apps():
    system = tuple(Path(root) / "applications" for root in GLib.get_system_data_dirs())
    apps = (
        app for app in Gio.AppInfo.get_all()
        if isinstance(app, Gio.DesktopAppInfo) and app.get_filename() and app.should_show() and executable(app)
        and any(Path(app.get_filename()).is_relative_to(root) for root in system)
    )
    return {app.get_id(): app for app in sorted(apps, key=lambda app: (app.get_display_name().casefold(), app.get_id()))}


def desktop_icon(app):
    glyph = app.get_icon()
    if app.get_id() == "brave-browser.desktop":
        logo = Path("/opt/brave.com/brave/product_logo_64.png")
        theme = Gtk.IconTheme.get_for_display(Gdk.Display.get_default())
        if not theme.has_icon("brave-browser") and logo.is_file():
            return Gio.FileIcon.new(Gio.File.new_for_path(str(logo)))
    return glyph or Gio.ThemedIcon(name="application-x-executable-symbolic")


def app_icon(app, size):
    glyph = desktop_icon(app)
    return Gtk.Image(gicon=glyph, pixel_size=size)


class AppCatalog:
    def __init__(self):
        self.apps = installed_apps()
        self.path = preferences_path().with_name("apps.json")
        self.on_pins_changed = None
        try:
            with self.path.open(encoding="utf-8") as file:
                saved = json.loads(file.read(65_536))
        except (OSError, ValueError):
            saved = {}
        if not isinstance(saved, dict):
            saved = {}
        self.pins = self.saved_ids(saved.get("pinned", self.defaults()))
        self.recent = self.saved_ids(saved.get("recent"))[:24]

    def defaults(self):
        return [app_id for app_id in ("Alacritty.desktop", "brave-browser.desktop") if app_id in self.apps]

    def saved_ids(self, items):
        if not isinstance(items, list):
            return []
        return list(dict.fromkeys(item for item in items if isinstance(item, str) and item in self.apps))

    def store(self, pins, recent):
        atomic_text(self.path, json.dumps({"pinned": pins, "recent": recent}) + "\n")

    def toggle_pin(self, app_id):
        pins = list(self.pins)
        if app_id in pins:
            pins.remove(app_id)
        else:
            pins.append(app_id)
        self.store(pins, self.recent)
        self.pins = pins
        if self.on_pins_changed:
            self.on_pins_changed()

    def used(self, app_id):
        recent = [item for item in self.recent if item != app_id]
        self.recent = [app_id, *recent[:23]]
        self.store(self.pins, self.recent)

    def matching(self, group, query):
        ids = {"all": self.apps, "recent": self.recent, "pinned": self.pins}[group]
        terms = query.casefold().split()
        for app_id in ids:
            app = self.apps[app_id]
            fields = (app.get_display_name(), app.get_generic_name(), app.get_description(),
                      app.get_executable(), *(app.get_keywords() or ()))
            text = " ".join(field for field in fields if field).casefold()
            if all(term in text for term in terms):
                yield app_id


class Library(GlassBox):
    def __init__(self, catalog, launch, close):
        super().__init__(orientation=Gtk.Orientation.VERTICAL, spacing=20,
                         halign=Gtk.Align.CENTER, valign=Gtk.Align.CENTER, glass_radius=30)
        self.add_css_class("library-window")
        columns = min(4, max(2, len(catalog.apps)))
        self.set_size_request(1136, 534 if len(catalog.apps) <= 4 else 698)
        self.catalog = catalog
        self.launch = launch
        self.group = "all"
        self.ids = []
        self.tiles = {}
        self.selected = None

        heading = Gtk.Box(spacing=15)
        back = Gtk.Button(icon_name="go-previous-symbolic", tooltip_text="Return to Home (Esc)",
                          valign=Gtk.Align.CENTER)
        back.add_css_class("back-button")
        back.connect("clicked", lambda _: close())
        heading.append(back)
        heading.append(label("Apps", "page-title", hexpand=True))
        self.search = Gtk.SearchEntry(placeholder_text="Search apps", width_chars=29, valign=Gtk.Align.CENTER)
        self.search.connect("search-changed", lambda _: self.refresh())
        self.search.connect("activate", lambda _: self.open_selected())
        heading.append(self.search)
        self.append(heading)

        body = Gtk.Box(spacing=24, vexpand=True)
        self.append(body)
        browse = column(15, hexpand=True)
        body.append(browse)
        options = Gtk.Box(spacing=5, halign=Gtk.Align.START)
        options.add_css_class("segments")
        first = None
        self.filters = {}
        for key, title in (("all", "All apps"), ("recent", "Recent"), ("pinned", "Pinned")):
            button = Gtk.ToggleButton(label=title)
            if first is None:
                first = button
                first.set_active(True)
            else:
                button.set_group(first)
            button.connect("toggled", lambda item, group=key: self.select_group(group) if item.get_active() else None)
            options.append(button)
            self.filters[key] = button
        browse.append(options)

        self.flow = Gtk.FlowBox(selection_mode=Gtk.SelectionMode.SINGLE, activate_on_single_click=False,
                                column_spacing=10, row_spacing=10, homogeneous=True,
                                min_children_per_line=2, max_children_per_line=columns, valign=Gtk.Align.START)
        self.selection_handler = self.flow.connect("selected-children-changed", self.selection_changed)
        self.flow.connect("child-activated", lambda _, child: self.launch(self.ids[child.get_index()]))
        scroll = Gtk.ScrolledWindow(hscrollbar_policy=Gtk.PolicyType.NEVER, vexpand=True)
        scroll.set_child(self.flow)
        self.empty = label("", "empty-state", halign=Gtk.Align.CENTER, valign=Gtk.Align.CENTER)
        results = Gtk.Overlay(child=scroll, vexpand=True)
        results.add_overlay(self.empty)
        browse.append(results)

        detail = self.detail = column(14, width_request=270)
        detail.add_css_class("app-detail")
        body.append(detail)
        self.detail_icon = Gtk.Image(pixel_size=56, halign=Gtk.Align.START)
        self.detail_icon.add_css_class("app-detail-icon")
        detail.append(self.detail_icon)
        self.detail_title = label("", "section-title", wrap=True)
        detail.append(self.detail_title)
        self.description = label("", "quiet", wrap=True, vexpand=True, valign=Gtk.Align.START)
        detail.append(self.description)
        self.open_button = Gtk.Button(child=action("Open app", "media-playback-start-symbolic", 17))
        self.open_button.add_css_class("import-primary")
        self.open_button.connect("clicked", lambda _: self.open_selected())
        detail.append(self.open_button)
        self.pin_button = Gtk.Button()
        self.pin_button.connect("clicked", self.pin_selected)
        detail.append(self.pin_button)
        self.notice = label("", "notice", wrap=True)
        self.feedback = MotionBin(self.notice)
        detail.append(self.feedback)
        self.refresh()

        keys = Gtk.EventControllerKey(propagation_phase=Gtk.PropagationPhase.CAPTURE)
        keys.connect("key-pressed", self.key_pressed)
        self.add_controller(keys)

    def focus_search(self):
        self.search.grab_focus()

    def key_pressed(self, _controller, key, _keycode, modifiers):
        if key == Gdk.KEY_f and modifiers & Gdk.ModifierType.CONTROL_MASK:
            self.focus_search()
            return True
        focus = self.get_root().get_focus()
        in_search = focus and (focus == self.search or focus.is_ancestor(self.search))
        in_grid = focus and (focus == self.flow or focus.is_ancestor(self.flow))
        if key in (Gdk.KEY_Return, Gdk.KEY_KP_Enter) and (in_search or in_grid):
            self.open_selected()
            return True
        if key == Gdk.KEY_Down and in_search:
            if (first := self.flow.get_child_at_index(0)) is not None:
                self.flow.select_child(first)
                first.grab_focus()
                return True
        return False

    def select_group(self, group):
        self.group = group
        self.refresh()

    def tile(self, app_id):
        if app_id not in self.tiles:
            app = self.catalog.apps[app_id]
            tile = column(9, valign=Gtk.Align.START)
            tile.add_css_class("app-tile")
            glyph = app_icon(app, 38)
            glyph.set_halign(Gtk.Align.START)
            tile.append(glyph)
            tile.append(ellipsize(label(app.get_display_name(), "field-label"), 18))
            tile.set_tooltip_text(app.get_display_name())
            child = Gtk.FlowBoxChild(child=tile, focusable=True)
            focus = Gtk.EventControllerFocus()
            focus.connect("enter", lambda controller: self.flow.select_child(controller.get_widget()))
            child.add_controller(focus)
            self.tiles[app_id] = child
        return self.tiles[app_id]

    def refresh(self):
        selection = self.selected
        ids = list(self.catalog.matching(self.group, self.search.get_text()))
        if ids != self.ids:
            self.ids = ids
            with self.flow.handler_block(self.selection_handler):
                self.flow.remove_all()
                for app_id in ids:
                    self.flow.append(self.tile(app_id))
        self.empty.set_visible(not self.ids)
        if self.ids:
            index = self.ids.index(selection) if selection in self.ids else 0
            self.flow.select_child(self.flow.get_child_at_index(index))
            self.selection_changed(self.flow)
        elif self.search.get_text().strip():
            self.empty.set_label("No apps match your search.")
        else:
            self.empty.set_label({"all": "No installed applications found.", "recent": "No recently opened apps.",
                                  "pinned": "Pin an app to add it to the dock."}[self.group])
            self.selection_changed(self.flow)

    def selection_changed(self, flow):
        children = flow.get_selected_children()
        app_id = self.ids[children[0].get_index()] if children and children[0].get_index() < len(self.ids) else None
        self.selected = app_id
        app = self.catalog.apps.get(app_id)
        if app:
            self.detail_icon.set_from_gicon(desktop_icon(app))
        self.detail_title.set_label(app.get_display_name() if app else "No app selected")
        description = (app.get_description() or app.get_generic_name() or "") if app else ""
        self.description.set_label(description)
        self.detail.set_visible(app is not None)
        self.pin_button.set_child(action("Unpin from dock" if app_id in self.catalog.pins else "Pin to dock",
                                         "starred-symbolic" if app_id in self.catalog.pins else "non-starred-symbolic",
                                         16))

    def open_selected(self):
        if self.selected:
            self.launch(self.selected)

    def pin_selected(self, _button):
        if self.selected is None:
            return
        try:
            self.catalog.toggle_pin(self.selected)
        except OSError:
            self.notice.set_label("The dock change could not be saved.")
            return
        self.notice.set_label("Dock updated")
        self.feedback.play()
        self.refresh()

    def opening(self, app_id):
        self.notice.set_label(f"Opening {self.catalog.apps[app_id].get_display_name()}…")
        self.feedback.play()
