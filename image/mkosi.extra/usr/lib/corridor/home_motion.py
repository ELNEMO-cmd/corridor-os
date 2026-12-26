"""Frame-clock motion for shell surfaces. An idle surface snapshots normally."""

from gi.repository import Gdk, GLib, Graphene, Gsk, Gtk

from home_preferences import motion_style


def point(x, y):
    result = Graphene.Point()
    result.init(x, y)
    return result


def rectangle(x, y, width, height):
    result = Graphene.Rect()
    result.init(x, y, width, height)
    return result


def animations(widget):
    return (not getattr(widget.get_root(), "corridor_motion_suspended", False)
            and Gtk.Settings.get_default().get_property("gtk-enable-animations"))


def origin_in_native(widget):
    if widget is not None and (native := widget.get_native()) is not None:
        valid, origin = widget.compute_point(native, point(widget.get_width() / 2, widget.get_height() / 2))
        if valid:
            return origin.x, origin.y
    return None


def popup_origin(popover):
    anchor = origin_in_native(popover.get_parent())
    native = popover.get_surface()
    if anchor and isinstance(native, Gdk.Popup):
        return anchor[0] - native.get_position_x(), anchor[1] - native.get_position_y()
    return None


class PressGlow(Gtk.Widget):
    """One local overlay per surface. Only a pointer press starts a frame callback."""

    def __init__(self, overlay):
        super().__init__(can_target=False, hexpand=True, vexpand=True)
        overlay.add_overlay(self)
        self.tick = None
        self.glow = None
        self.started = 0
        self.color = Gdk.RGBA()
        self.color.parse("#dffbff")
        self.connect("unmap", self.clear)
        press = Gtk.GestureClick(button=Gdk.BUTTON_PRIMARY, propagation_phase=Gtk.PropagationPhase.CAPTURE)
        press.connect("pressed", self.pressed)
        overlay.add_controller(press)

    def pressed(self, gesture, _count, x, y):
        if not animations(self):
            return
        overlay = gesture.get_widget()
        target = overlay.pick(x, y, Gtk.PickFlags.DEFAULT)
        controls = (Gtk.Button, Gtk.FlowBoxChild, Gtk.Switch, Gtk.CheckButton, Gtk.Scale)
        while target is not None and target is not overlay and not isinstance(target, controls):
            target = target.get_parent()
        if target is None or target is overlay or not target.is_sensitive():
            return
        valid, bounds = target.compute_bounds(self)
        if not valid:
            return
        self.glow = (point(x, y), bounds)
        self.started = GLib.get_monotonic_time()
        if self.tick is None:
            self.tick = self.add_tick_callback(self.frame)
        self.queue_draw()

    def frame(self, _widget, clock):
        self.queue_draw()
        if not animations(self) or clock.get_frame_time() - self.started >= 180_000:
            self.tick = self.glow = None
            return GLib.SOURCE_REMOVE
        return GLib.SOURCE_CONTINUE

    def clear(self, *_):
        if self.tick is not None:
            self.remove_tick_callback(self.tick)
        self.tick = self.glow = None

    def do_snapshot(self, snapshot):
        if self.glow is None:
            return
        center, bounds = self.glow
        elapsed = max(0, min(1, (GLib.get_monotonic_time() - self.started) / 180_000))
        radius = 8 + 68 * (1 - (1 - elapsed) ** 2)
        first = Gsk.ColorStop()
        first.offset = 0
        color = self.color.copy()
        color.alpha = .22 * (1 - elapsed)
        first.color = color
        end = Gsk.ColorStop()
        end.offset = 1
        transparent = self.color.copy()
        transparent.alpha = 0
        end.color = transparent
        clip = Gsk.RoundedRect()
        clip.init_from_rect(bounds, 10)
        snapshot.push_rounded_clip(clip)
        snapshot.append_radial_gradient(bounds, center, radius, radius, 0, 1, [first, end])
        snapshot.pop()


# Milliseconds in and out. Preview, panels and transient surfaces use the same curves.
TIMING = {"calm": (220, 160), "glide": (260, 185), "glass": (235, 175), "snappy": (125, 95)}


class MotionBin(Gtk.Box):
    def __init__(self, child, distance=1, expand=False, live=False, **properties):
        super().__init__(**properties)
        self.append(child)
        self.distance = distance
        self.expand = expand
        self.live = live
        self.anchor = None
        self.tick = None
        self.effect = None
        self.on_finish = None
        self.progress = 1
        self.started_at = None
        self.frame = self.blurred = self.bounds = None
        self.connect("unmap", lambda *_: self.stop())

    def play(self, leaving=False, done=None, style=None):
        self.stop()
        root = self.get_root()
        style = style or (motion_style(root.corridor_preferences) if hasattr(root, "corridor_preferences") else "calm")
        if style not in TIMING or not self.get_mapped() or not animations(self):
            if done:
                done()
            return
        self.effect = style, leaving
        self.on_finish = done
        self.progress = 0
        self.started_at = None
        duration = TIMING[style][leaving] * 1000

        def frame(_widget, clock):
            if self.started_at is not None:
                self.progress = max(0, min(1, (clock.get_frame_time() - self.started_at) / duration))
            self.queue_draw()
            if self.progress < 1 and animations(self):
                return True
            self.tick = None
            self.stop(finish=True)
            return False

        self.tick = self.add_tick_callback(frame)
        self.queue_draw()

    def stop(self, finish=False):
        if self.tick is not None:
            self.remove_tick_callback(self.tick)
            self.tick = None
        self.frame = self.blurred = self.bounds = None
        done, self.on_finish = self.on_finish, None
        if self.effect:
            self.effect = None
            self.queue_draw()
        if finish and done:
            done()

    def do_snapshot(self, snapshot):
        if self.effect is None:
            Gtk.Box.do_snapshot(self, snapshot)
            return

        style, leaving = self.effect
        t = self.progress
        if leaving:
            visible = 1 - t * t
        else:
            visible = 1 - (1 - t) ** (4 if style == "snappy" else 3)
        scale, dy = 1, 0
        if style == "calm":
            scale = .96 + .04 * visible
        elif style == "glide":
            # A critically short overshoot keeps the end of the slide legible.
            dy = (34 * (1 - t) ** 3 - 10 * t * (1 - t) ** 2 if not leaving else -27 * t * t)
            dy *= self.distance
        elif style == "snappy":
            dy = 5 * (1 - visible) * self.distance
        if self.started_at is None:
            if not self.live:
                self.prepare_frame(style)
            self.started_at = GLib.get_monotonic_time()
        if not self.live and self.frame is None:
            return

        bounds = self.bounds if self.bounds is not None else rectangle(0, 0, self.get_width(), self.get_height())
        x, y = bounds.get_x(), bounds.get_y()
        cx, cy = x + bounds.get_width() / 2, y + bounds.get_height() / 2
        if self.anchor is not None:
            valid, offset = self.compute_point(self.get_native(), point(0, 0))
            if valid:
                cx, cy = self.anchor[0] - offset.x, self.anchor[1] - offset.y
        if self.expand or self.anchor is not None:
            scale *= .64 + .36 * visible
            dy *= .3
            if self.anchor is None:
                cy = y
        snapshot.save()
        snapshot.translate(point(cx * (1 - scale), dy + cy * (1 - scale)))
        snapshot.scale(scale, scale)
        if style == "glass" and visible < .985:
            if self.blurred is not None:
                sharp = min(1, visible ** 1.8)
                snapshot.push_opacity(visible * (1 - sharp))
                snapshot.append_texture(self.blurred, bounds)
                snapshot.pop()
                visible *= sharp
            else:
                visible = visible ** 1.4
        snapshot.push_opacity(visible)
        if self.live:
            Gtk.Box.do_snapshot(self, snapshot)
        else:
            snapshot.append_texture(self.frame, bounds)
        snapshot.pop()
        snapshot.restore()

    def prepare_frame(self, style):
        # Flatten the GTK surface once. Animating its original node tree would
        # repeat gradients, shadows and the glass clip on every software frame.
        sample = Gtk.Snapshot.new()
        Gtk.Box.do_snapshot(self, sample)
        node = sample.to_node()
        if node is None:
            return
        renderer = self.get_native().get_renderer()
        self.bounds = node.get_bounds()
        x, y = self.bounds.get_x(), self.bounds.get_y()
        width, height = self.bounds.get_width(), self.bounds.get_height()
        if width <= 0 or height <= 0:
            return
        longest = max(width, height)
        if isinstance(renderer, Gsk.CairoRenderer) and longest > 720:
            ratio = 720 / longest
            proxy = Gtk.Snapshot.new()
            proxy.scale(ratio, ratio)
            proxy.append_node(node)
            self.frame = renderer.render_texture(proxy.to_node(), rectangle(x * ratio, y * ratio,
                                                                            width * ratio, height * ratio))
        else:
            self.frame = renderer.render_texture(node, self.bounds)
        if style == "glass":
            # Blur only a miniature. Both textures are released as soon as the
            # one-shot effect completes or the surface becomes hidden.
            ratio = min(.25, 300 / width)
            box = rectangle(0, 0, width * ratio, height * ratio)
            frost = Gtk.Snapshot.new()
            frost.push_blur(2.4)
            frost.append_texture(self.frame, box)
            frost.pop()
            self.blurred = renderer.render_texture(frost.to_node(), box)


class MotionPopover(Gtk.Popover):
    def __init__(self, child, **properties):
        overlay = Gtk.Overlay(child=child)
        PressGlow(overlay)
        self.motion = MotionBin(overlay, distance=.5, expand=True, live=True)
        super().__init__(child=self.motion, **properties)
        self.connect("map", self.opening)
        keys = Gtk.EventControllerKey(propagation_phase=Gtk.PropagationPhase.CAPTURE)
        keys.connect("key-pressed", self.escape)
        self.add_controller(keys)

    def opening(self, *_):
        self.motion.anchor = popup_origin(self)
        self.motion.play()

    def escape(self, _keys, key, *_):
        if key == Gdk.KEY_Escape:
            self.dismiss()
            return True
        return False

    def dismiss(self, after=None):
        if self.motion.on_finish is not None:
            return

        def finish():
            self.popdown()
            if after is not None:
                after()

        self.motion.anchor = popup_origin(self)
        self.motion.play(leaving=True, done=finish)
