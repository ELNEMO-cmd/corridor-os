"""Cairo artwork shared by the GTK drawing areas and headless previews."""

import math
from functools import lru_cache

import cairo


def rgb(code):
    return tuple(byte / 255 for byte in bytes.fromhex(code))


def radial(ctx, x, y, radius, stops):
    gradient = cairo.RadialGradient(x, y, 0, x, y, radius)
    for position, color, alpha in stops:
        gradient.add_color_stop_rgba(position, *rgb(color), alpha)
    ctx.set_source(gradient)
    ctx.paint()


@lru_cache(maxsize=6)
def artwork(palette):
    # Rasterize the soft edges once. The frame clock only transforms textures.
    top, right, bottom, left, shadow = {
        "listen": ("c0fff3", "10dcca", "337dff", "125d83", "072f65"),
        "speak": ("ffe4fa", "fa66bd", "9867ff", "472793", "37104e"),
        "warm": ("ffdb87", "ff812c", "ff5059", "b62337", "620f29"),
        "grey": ("cdced2", "878991", "aaaab1", "60616a", "323440"),
        "blue": ("55f6ff", "246ff5", "869bff", "183b93", "142464"),
        "cool": ("4fffea", "346ef6", "ec90fe", "243984", "10195c"),
    }[palette]

    def canvas(size, scale=2):
        surface = cairo.ImageSurface(cairo.FORMAT_ARGB32, size * scale, size * scale)
        surface.set_device_scale(scale, scale)
        ctx = cairo.Context(surface)
        ctx.translate(size / 2, size / 2)
        return surface, ctx

    halo, ctx = canvas(460, 1)
    radial(ctx, 0, 0, 230, [(0, right, .4), (.48, top, .48), (.56, right, .26),
                             (.72, right, 0), (1, right, 0)])
    sphere, ctx = canvas(236)
    ctx.arc(0, 0, 115, 0, math.tau)
    ctx.clip()
    ctx.set_source_rgb(*rgb(left))
    ctx.paint()
    for x, y, color in [(95, 0, right), (0, -110, top), (40, 74, bottom)]:
        radial(ctx, x, y, 148, [(0, color, 1), (.5, color, .72), (1, color, 0)])
    radial(ctx, -32, -48, 62, [(0, "e0ffff", .75), (1, "ffffff", 0)])
    radial(ctx, 0, 0, 115, [(0, top, 0), (.83, top, 0), (.96, "ffffff", .24), (1, "ffffff", .72)])

    ribbon, ctx = canvas(260)
    ctx.move_to(-108, -15)
    ctx.curve_to(-106, -113, 101, -123, 108, 13)
    ctx.curve_to(113, 110, -111, 121, -108, -15)
    ctx.close_path()
    for width, alpha in [(24, .035), (16, .07), (10, .12), (5, .15), (2, .26)]:
        ctx.set_source_rgba(1, 1, 1, alpha)
        ctx.set_line_width(width)
        ctx.stroke_preserve()
    ctx.clip_preserve()
    gradient = cairo.LinearGradient(0, -90, 0, 85)
    gradient.add_color_stop_rgba(0, *rgb(shadow), .84)
    gradient.add_color_stop_rgba(.39, *rgb(shadow), .13)
    gradient.add_color_stop_rgba(1, *rgb(bottom), .17)
    ctx.set_source(gradient)
    ctx.paint()
    for width in range(48, 0, -4):
        ctx.set_line_width(width)
        ctx.set_source_rgba(*rgb(shadow), .065)
        ctx.stroke_preserve()
    return halo, sphere, ribbon


TAP_DURATION = .62


def motion_speed(state):
    return {"thinking": 3.6, "listening": 1.8, "speaking": 2.5, "done": .8, "rejected": .7}.get(state, 1)


@lru_cache(maxsize=12)
def _miniature(palette, density):
    # Cairo's default filter downsamples the 2x originals on every rotation.
    # Sample each layer once at its resting angle, then rotate by the delta.
    _, sphere, ribbon = artwork(palette)
    layers = []
    for source, angle in ((sphere, 0), (ribbon, 0), (ribbon, 1.22)):
        half = source.get_width() / (2 * source.get_device_scale()[0])
        side = 2 * math.ceil(half * density)
        layer = cairo.ImageSurface(cairo.FORMAT_ARGB32, side, side)
        ctx = cairo.Context(layer)
        ctx.translate(side / 2, side / 2)
        ctx.scale(density, density)
        ctx.rotate(angle)
        ctx.set_source_surface(source, -half, -half)
        ctx.paint()
        layer.set_device_scale(density, density)
        layers.append(layer)
    return layers


@lru_cache(maxsize=1)
def _ring():
    surface = cairo.ImageSurface(cairo.FORMAT_ARGB32, 256, 256)
    ctx = cairo.Context(surface)
    ctx.translate(128, 128)
    radial(ctx, 0, 0, 122, [(0, "ffffff", 0), (.89, "ffffff", 0),
                             (.94, "ffffff", .48), (.96, "ffffff", .52),
                             (1, "ffffff", 0)])
    return surface


def draw_ripple(ctx, age):
    """One expanding ring, also used outside the GTK drawing area's clip."""
    if age is None or not 0 <= age < TAP_DURATION:
        return
    u = age / TAP_DURATION
    radius = 111 + 38 * (1 - (1 - u) ** 2)
    ctx.save()
    ctx.scale(radius / 115, radius / 115)
    ctx.set_source_surface(_ring(), -128, -128)
    ctx.get_source().set_filter(cairo.FILTER_BILINEAR)
    ctx.paint_with_alpha(min(1, u * 7) * (1 - u) ** 1.6)
    ctx.restore()


def draw_orb(ctx, state, seconds=0, miniature=False, *, level=0, press=0, hover=0,
             t_since_tap=None, ripple=True, phase_seconds=None):
    """Draw about the current origin. Times are seconds, input levels are 0..1."""
    palette = {"confirm": "warm", "offline": "grey", "unsure": "blue", "rejected": "blue",
               "listening": "listen", "speaking": "speak"}.get(state, "cool")
    halo, sphere, ribbon = artwork(palette)
    if state == "offline":
        seconds = phase_seconds = press = hover = 0
        t_since_tap = None
    t = seconds * motion_speed(state) if phase_seconds is None else phase_seconds
    amplitude = .022
    energy = min(1, max(0, level)) if state in ("listening", "speaking") else 0
    if state == "speaking":
        energy = max(energy, .25 + .22 * math.sin(seconds * 9) ** 2)
    if state in ("listening", "speaking"):
        amplitude += .045 * energy
    scale = 1 + amplitude * math.sin(math.tau * seconds / 7) + .065 * energy
    hover = min(1, max(0, hover))
    press = min(1, max(0, press))
    if t_since_tap is not None and 0 <= t_since_tap < TAP_DURATION and not press:
        # Damped return from the held size, with zero initial velocity.
        age = t_since_tap
        press = math.exp(-8 * age) * (math.cos(19 * age) + 8 / 19 * math.sin(19 * age))
    scale *= 1 + .035 * hover * (1 - press) - .06 * press
    drift = .24 * math.sin(math.tau * t / 34)
    first, second = math.tau * t / 38, -math.tau * t / 47
    opacity = (.90 if state == "thinking" else 1) * (1 - .16 * hover)

    ctx.save()
    ctx.set_operator(cairo.OPERATOR_OVER)
    if ripple:
        draw_ripple(ctx, t_since_tap)
    if miniature:
        density = math.hypot(*ctx.user_to_device_distance(1, 0)) * ctx.get_target().get_device_scale()[0]
        sphere, ribbon, other = _miniature(palette, min(2, max(.1, round(density, 3))))
    else:
        other = ribbon
        second += 1.22
    # Cairo's save/restore does not include the caller's current path.
    path = ctx.copy_path()
    ctx.new_path()
    for surface, angle, alpha in ((halo, 0, 1), (sphere, drift, 1),
                                  (ribbon, first, opacity), (other, second, opacity)):
        if miniature and surface is halo:
            continue
        ctx.save()
        if surface is not halo:
            ctx.rectangle(-142, -142, 284, 284)
            ctx.clip()
            ctx.scale(scale, scale)
            ctx.rotate(angle)
        half = surface.get_width() / (2 * surface.get_device_scale()[0])
        ctx.set_source_surface(surface, -half, -half)
        if surface is not halo:
            ctx.get_source().set_filter(cairo.FILTER_BILINEAR if miniature else cairo.FILTER_FAST)
        if state == "offline":
            ctx.paint_with_alpha(.38)
        elif alpha < 1:
            ctx.paint_with_alpha(alpha)
        else:
            ctx.paint()
        ctx.restore()
    if state != "offline":
        # Three small vector ribbons over cached light textures: no per-frame
        # blur or large radial gradients. Even a frozen frame identifies voice.
        ctx.save()
        ctx.scale(scale, scale)
        ctx.arc(0, 0, 108, 0, math.tau)
        ctx.clip()
        colors = (("40ffe0", "70bdff", "c1fff4") if state == "listening" else
                  ("ffa1dd", "bf87ff", "ffdcf4") if state == "speaking" else
                  ("5df5ed", "a591ff", "ffa6dc"))
        for band, color in enumerate(colors):
            ctx.new_path()
            height = (12 + 30 * energy if state in ("listening", "speaking") else
                      27 if state == "thinking" else 10)
            offset = (band - 1) * 22
            for i in range(25 if miniature else 49):
                x = -120 + i * (10 if miniature else 5)
                envelope = max(0, 1 - (x / 122) ** 2)
                y = offset + height * envelope * math.sin(x / 39 + t * .85 + band * 1.9)
                if i == 0:
                    ctx.move_to(x, y)
                else:
                    ctx.line_to(x, y)
            ctx.set_line_cap(cairo.LINE_CAP_ROUND)
            strokes = ((3, .65),) if miniature else ((14, .035), (6, .10), (2, .70))
            for width, alpha in strokes:
                ctx.set_line_width(width)
                ctx.set_source_rgba(*rgb(color), alpha)
                ctx.stroke_preserve()
            ctx.new_path()
        ctx.restore()
    ctx.append_path(path)
    ctx.restore()


def draw_wave(ctx, seconds, state="thinking", level=0):
    """A compact voice meter; silence stays quiet, output follows supplied energy."""
    color = {"listening": "6bffe1", "speaking": "f5a1dd"}.get(state, "aeacff")
    ctx.set_source_rgb(*rgb(color))
    ctx.set_line_width(3)
    ctx.set_line_cap(cairo.LINE_CAP_ROUND)
    energy = min(1, max(0, level))
    for i in range(-11, 12):
        envelope = math.cos(i / 12 * math.pi / 2) ** 2
        pulse = .5 + .5 * math.sin(i * 1.35 + seconds * (9 if state == "speaking" else 5))
        height = 2 + envelope * ((2 + 8 * energy) if state == "listening" else 8) * pulse
        ctx.move_to(i * 7, -height)
        ctx.line_to(i * 7, height)
    ctx.stroke()
