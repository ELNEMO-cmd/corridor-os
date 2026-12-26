"""Paint the cached wallpaper in output coordinates under the glass panels."""

import os
import re
from functools import lru_cache
from pathlib import Path
from weakref import WeakSet

from gi.repository import Gdk, Gio, GLib, Graphene, Gsk, Gtk

from home_motion import MotionPopover
from home_preferences import ASCII, LIBRARY


def rectangle(x, y, width, height):
    rect = Graphene.Rect()
    rect.init(x, y, width, height)
    return rect


def point(x, y):
    result = Graphene.Point()
    result.init(x, y)
    return result


@lru_cache(maxsize=64)
def rgba(color):
    value = Gdk.RGBA()
    value.parse(color)
    return value


class Backdrop:
    def __init__(self, window, preferences):
        self.window = window
        self.window.add_css_class("bright-minimal")
        self.preferences = preferences
        self.geometry = None
        self.source = None
        self.texture = None
        self.solid = None
        self.peaks = ()
        self.monitor = None
        self.monitor_signal = None
        self.request = None
        self.photo_child = None
        self.panels = WeakSet()
        self.active = True

    def track(self, panel):
        self.panels.add(panel)

    def invalidate(self):
        for panel in self.panels:
            panel.queue_draw()

    def set_active(self, active):
        self.active = active
        if not active and (self.request is not None or self.monitor is not None):
            self.cancel_photo()
            self.stop_monitor()
            self.source = None

    def stop_monitor(self):
        if self.monitor is not None:
            self.monitor.disconnect(self.monitor_signal)
            self.monitor.cancel()
            self.monitor = self.monitor_signal = None

    def cancel_photo(self):
        if self.request is not None:
            self.request.cancel()
            self.photo_child.force_exit()
            self.request = self.photo_child = None

    def place(self, tree):
        for output in tree.get("nodes", ()):
            if output.get("type") != "output":
                continue
            nodes = list(output.get("nodes", ()))
            while nodes:
                node = nodes.pop()
                if node.get("app_id") == "org.corridor.Home":
                    monitor, window = output["rect"], node["rect"]
                    geometry = (
                        output["name"], monitor["width"], monitor["height"],
                        window["x"] - monitor["x"], window["y"] - monitor["y"],
                    )
                    if geometry != self.geometry:
                        self.geometry = geometry
                        self.sync_scrims()
                        self.invalidate()
                    self.update()
                    return
                nodes.extend(node.get("nodes", ()))
                nodes.extend(node.get("floating_nodes", ()))

    def place_layer(self, tree, surface):
        if surface is None:
            return
        for output in tree.get("nodes", ()):
            if output.get("type") != "output":
                continue
            for ws in output.get("nodes", ()):
                if ws.get("name") != "ultra":
                    continue
                monitor, area = output["rect"], ws["rect"]
                geometry = (output["name"], monitor["width"], monitor["height"],
                            area["x"] - monitor["x"], area["y"] - monitor["y"])
                if self.geometry != geometry:
                    self.geometry = geometry
                    self.sync_scrims()
                    self.invalidate()
                self.update()
                return

    def update(self):
        if not self.active or self.geometry is None:
            return

        connector, width, height, _, _ = self.geometry
        mode = self.preferences["background"]
        photo = self.preferences["photo"]
        safe_photo = re.fullmatch(r"[a-zA-Z0-9_-]+\.(?:jpg|jpeg|png|webp)", photo)
        path = LIBRARY / "wallpapers" / photo if mode == "photo" and safe_photo else None
        if mode == "solid":
            source = (mode, self.preferences["solid"])
        elif path is not None and path.is_file():
            source = ("photo", path, width, height)
        else:
            source = ("scene", connector, self.preferences["effect"])
        if source == self.source:
            return
        self.source = source
        self.texture = self.solid = None
        self.peaks = ()
        self.sync_scrims()
        self.invalidate()
        self.stop_monitor()
        self.cancel_photo()

        if source[0] == "solid":
            self.solid = rgba(source[1])
            self.sync_scrims()
            self.invalidate()
        elif source[0] == "photo":
            self.load_photo(path, width, height)
        else:
            self.watch_scene(connector, source[2])

    def load_photo(self, path, width, height):
        request = Gio.Cancellable()
        self.request = request
        try:
            flags = Gio.SubprocessFlags.STDOUT_PIPE | Gio.SubprocessFlags.STDERR_SILENCE
            child = self.photo_child = Gio.Subprocess.new([str(ASCII), "--photo-glass", str(path), str(width), str(height)], flags)
        except GLib.Error:
            self.request = None
            return

        def loaded(process, result):
            try:
                _, data, _ = process.communicate_finish(result)
                if self.request is request and process.get_successful():
                    self.load_texture(Gdk.Texture.new_from_bytes(data))
                    self.sync_scrims()
                    self.invalidate()
            except GLib.Error:
                pass
            finally:
                if self.request is request:
                    self.request = self.photo_child = None

        child.communicate_async(None, request, loaded)

    def watch_scene(self, connector, scene):
        runtime = os.environ.get("XDG_RUNTIME_DIR")
        if not runtime or not re.fullmatch(r"[a-zA-Z0-9_-]+", connector) or not re.fullmatch(r"[a-z-]+", scene):
            return
        path = Path(runtime) / f"corridor-glass-{connector}-{scene}.png"
        file = Gio.File.new_for_path(str(path))
        try:
            self.monitor = file.monitor_file(Gio.FileMonitorFlags.WATCH_MOVES, None)
        except GLib.Error:
            return

        def load(*_):
            if not self.active:
                # The renderer may finish one pending frame as the door maps.
                self.source = None
                return
            try:
                self.load_texture(Gdk.Texture.new_from_file(file))
            except GLib.Error:
                return
            self.sync_scrims()
            self.invalidate()

        def changed(_monitor, _file, _other, event):
            if event in (Gio.FileMonitorEvent.CHANGES_DONE_HINT, Gio.FileMonitorEvent.RENAMED,
                         Gio.FileMonitorEvent.MOVED_IN, Gio.FileMonitorEvent.CREATED):
                load()

        self.monitor_signal = self.monitor.connect("changed", changed)
        load()

    def load_texture(self, texture):
        self.texture = texture
        # Cache a conservative peak for each small tile of the texture, so
        # bright sky at one end doesn't darken every panel.
        if not hasattr(Gdk, "TextureDownloader"):
            self.peaks = ()
            return
        download = Gdk.TextureDownloader.new(texture)
        download.set_format(Gdk.MemoryFormat.R8G8B8)
        data, stride = download.download_bytes()
        pixels = data.get_data()
        width, height = texture.get_width(), texture.get_height()
        self.peaks = tuple(
            tuple(max(max(pixels[y * stride + left * 3:y * stride + min(width, left + 12) * 3])
                      for y in range(top, min(height, top + 12))) / 255
                  for left in range(0, width, 12))
            for top in range(0, height, 12)
        )

    def peak(self, left, top, right, bottom):
        if self.texture is None:
            return max(self.solid.red, self.solid.green, self.solid.blue)
        if not self.peaks:
            return 1
        _, width, height, _, _ = self.geometry
        columns, rows = len(self.peaks[0]), len(self.peaks)
        tile_width = 12 * width / self.texture.get_width()
        tile_height = 12 * height / self.texture.get_height()
        x0 = min(columns - 1, max(0, int((left - 10) // tile_width)))
        y0 = min(rows - 1, max(0, int((top - 10) // tile_height)))
        x1 = max(x0, min(columns - 1, int((right + 10) // tile_width)))
        y1 = max(y0, min(rows - 1, int((bottom + 10) // tile_height)))
        return max(max(row[x0:x1 + 1]) for row in self.peaks[y0:y1 + 1])

    def sync_scrims(self):
        if self.geometry is None:
            return
        _, width, height, _, _ = self.geometry
        still = self.source is not None and self.source[0] != "scene"
        has_sample = self.solid is not None or self.texture is not None
        area = width * .28, height * .23, width * .72, height * .73
        if still and has_sample and self.peak(*area) < .57:
            self.window.remove_css_class("bright-minimal")
        else:
            self.window.add_css_class("bright-minimal")

    def paint(self, panel, snapshot):
        if self.geometry is None or (self.texture is None and self.solid is None):
            return
        native = panel.get_native()
        valid, origin = panel.compute_point(native, point(0, 0))
        if not valid:
            return
        _, width, height, x, y = self.geometry
        popup = native.get_surface()
        while isinstance(popup, Gdk.Popup):
            x += popup.get_position_x()
            y += popup.get_position_y()
            popup = popup.get_parent()
        padding = panel.get_style_context().get_padding()
        # GTK snapshots start inside the padding and border. Cover the entire
        # material up to the CSS border, including the padding around controls.
        box = rectangle(-padding.left, -padding.top,
                        panel.get_width() + padding.left + padding.right,
                        panel.get_height() + padding.top + padding.bottom)
        if box.get_width() <= 0 or box.get_height() <= 0:
            return
        clip = Gsk.RoundedRect()
        clip.init_from_rect(box, panel.glass_radius - 1)
        snapshot.push_rounded_clip(clip)
        if self.texture is not None:
            snapshot.append_texture(self.texture, rectangle(-x - origin.x, -y - origin.y, width, height))
        else:
            snapshot.append_color(self.solid, box)

        left, top = x + origin.x - padding.left, y + origin.y - padding.top
        peak = self.peak(left, top, left + box.get_width(), top + box.get_height())
        # Keep the backing under #454545 before highlights, leaving headroom for
        # small text, custom accent colors, and hover/pressed overlays on white.
        floor = max(0, (peak - .27) / max(.01, peak - .095))
        amount = (self.preferences["widget_opacity"] - 20) / 80
        tint = .35 + .61 * amount
        if panel.glass_radius >= 30:
            tint += .04 * (1 - amount)
        alpha = max(floor + (.96 - floor) * amount ** 3, tint)
        snapshot.append_color(rgba(f"rgba(8,15,24,{alpha})"), box)
        highlight = Gsk.ColorStop()
        highlight.offset = 0
        highlight.color = rgba("rgba(189,215,239,.055)")
        bottom = Gsk.ColorStop()
        bottom.offset = 1
        bottom.color = rgba("rgba(2,7,15,.20)")
        start = point(-padding.left, -padding.top)
        end = point(box.get_width() * .75, box.get_height())
        snapshot.append_linear_gradient(box, start, end, [highlight, bottom])
        snapshot.pop()


class GlassBox(Gtk.Box):
    def __init__(self, *args, glass_radius=23, **kwargs):
        super().__init__(*args, **kwargs)
        self.glass_radius = glass_radius

    def do_snapshot(self, snapshot):
        backdrop = getattr(self.get_root(), "corridor_glass", None)
        if backdrop is not None and getattr(self, "paint_glass", True):
            backdrop.paint(self, snapshot)
        Gtk.Box.do_snapshot(self, snapshot)


def glass_popover(content, x=0, y=8):
    panel = GlassBox(glass_radius=20)
    panel.add_css_class("flyout-glass")
    panel.append(content)
    popover = MotionPopover(panel, has_arrow=False)
    popover.add_css_class("glass-popover")
    popover.set_offset(x, y)

    def mapped(item):
        backdrop = getattr(item.get_root(), "corridor_glass", None)
        if backdrop is not None:
            backdrop.track(panel)

    def unmapped(item):
        backdrop = getattr(item.get_root(), "corridor_glass", None)
        if backdrop is not None:
            backdrop.panels.discard(panel)

    popover.connect("map", mapped)
    popover.connect("unmap", unmapped)
    return popover
