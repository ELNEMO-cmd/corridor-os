#!/usr/bin/env python3
"""Render the Home orb sheets. Pass an output directory and optionally --reference home_orb.py."""

import argparse
import importlib.util
import subprocess
import sys
import time
from pathlib import Path

import cairo

sys.path.insert(0, str(Path(__file__).resolve().parent / "mkosi.extra/usr/lib/corridor"))
from home_orb import draw_orb, draw_wave

parser = argparse.ArgumentParser(description=__doc__)
parser.add_argument("out", type=Path)
parser.add_argument("--reference", type=Path)
parser.add_argument("--video", action="store_true", help="also export a 12 s motion preview using ffmpeg")
args = parser.parse_args()
out = args.out
out.mkdir(exist_ok=True, parents=True)
states = ("idle", "thinking", "done", "confirm", "unsure", "rejected", "offline",
          "listening", "speaking", "escalate", "error", "cancelled")
times = (0, 2, 4, 6)


def canvas(width, height):
    ctx = cairo.Context(cairo.ImageSurface(cairo.FORMAT_ARGB32, width, height))
    ctx.set_source_rgb(.059, .091, .174)
    ctx.paint()
    ctx.select_font_face("DejaVu Sans")
    return ctx


def label(ctx, x, y, text, size=15, centered=False):
    ctx.set_source_rgb(.78, .87, .98)
    ctx.set_font_size(size)
    if centered:
        x -= ctx.text_extents(text)[4] / 2
    ctx.move_to(round(x), y)
    ctx.show_text(text)
    ctx.new_path()


def save(ctx, name):
    ctx.get_target().write_to_png(str(out / name))


def frame(ctx, x, y, state, seconds, scale=.45, miniature=False, draw=draw_orb, **inputs):
    ctx.save()
    ctx.translate(x, y)
    ctx.scale(scale, scale)
    draw(ctx, state, seconds, miniature=miniature, **inputs)
    ctx.restore()


# Keep the entire halo visible in the sheets, at the exact GTK artwork scales.
grid = canvas(1032, 62 + 154 * len(states))
for j, seconds in enumerate(times):
    label(grid, 246 + j * 220, 37, f"{seconds} sn", 17, True)
for i, state in enumerate(states):
    row = canvas(1032, 154)
    label(row, 26, 82, state, 17)
    if state == "listening":
        label(row, 26, 104, "level = 1", 13)
    for j, seconds in enumerate(times):
        x = 200 + j * 220
        frame(row, x, 77, state, seconds, level=1)
        frame(row, x + 96, 77, state, seconds, .185, True, level=1)
    save(row, f"{i}-{state}.png")
    grid.set_source_surface(row.get_target(), 0, 54 + 154 * i)
    grid.paint()
save(grid, "states.png")

wave = canvas(300, 60)
wave.translate(150, 30)
draw_wave(wave, .12)
save(wave, "wave.png")


def group_frame(seconds=0):
    group = canvas(1240, 420)
    # Tap the centre orb and the warm orb in turn. The first frame doubles as the still.
    for x, state, offset, scale in ((129, "unsure", 4.7, .46), (331, "thinking", 3.2, .70),
                                    (620, "idle", .35, 1.02), (909, "confirm", 5.2, .70),
                                    (1111, "done", 9.3, .46)):
        inputs = {}
        if state in ("idle", "confirm"):
            age = seconds - (3 if state == "idle" else 7.5)
            inputs["hover"] = max(0, min(1, (age + .85) / .16, (.95 - age) / .16))
            inputs["press"] = max(0, min(1, (age + .32) / .08)) if age < 0 else 0
            inputs["t_since_tap"] = age if age >= 0 else None
        frame(group, x, 210, state, seconds + offset, scale, **inputs)
    return group


save(group_frame(), "coklu.png")
if args.video:
    fmt = "bgra" if sys.byteorder == "little" else "argb"
    command = ["ffmpeg", "-y", "-v", "error", "-f", "rawvideo", "-pix_fmt", fmt, "-s", "1240x420",
               "-r", "20", "-i", "-", "-c:v", "libx264", "-threads", "3", "-crf", "15",
               "-pix_fmt", "yuv420p", "-movflags", "+faststart", str(out / "hareket.mp4")]
    with subprocess.Popen(command, stdin=subprocess.PIPE) as encoder:
        for n in range(240):
            encoder.stdin.write(group_frame(n / 20).get_target().get_data())
    if encoder.returncode:
        raise SystemExit(encoder.returncode)

strip = canvas(12 * 152 + 24, 206)
for n in range(12):
    x = 88 + 152 * n
    frame(strip, x, 87, "idle", n / 20)
    label(strip, x, 183, f"{n * 50} ms", 14, True)
save(strip, "seri.png")

touch = canvas(1280, 248)
samples = [("Boşta", {}), ("Üzerinde", dict(hover=1)), ("Basılı", dict(hover=1, press=1))]
for age in (90, 165, 280, 450, 620):
    samples.append((f"+{age} ms", dict(hover=1, t_since_tap=age / 1000)))
for n, (title, inputs) in enumerate(samples):
    x = 94 + n * 156
    frame(touch, x, 105, "idle", 0, **inputs)
    label(touch, x, 213, title, 15, True)
save(touch, "etkilesim.png")

if args.reference:
    spec = importlib.util.spec_from_file_location("reference_orb", args.reference)
    reference = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(reference)
    comparison = canvas(716, 1200)
    for i, (name, draw) in enumerate((("Eski", reference.draw_orb), ("Yeni", draw_orb))):
        x = 236 + 308 * i
        label(comparison, x, 45, name, 21, True)
        for j, seconds in enumerate(times):
            y = 206 + 280 * j
            if i == 0:
                label(comparison, 30, y + 7, f"{seconds} sn", 18)
            frame(comparison, x, y, "idle", seconds, .84, draw=draw)
    save(comparison, "karsilastir.png")

for size, state in ((44, "idle"), (112, "idle"), (112, "thinking")):
    ctx = canvas(size, size)
    params = (.185, True) if size == 44 else (.45, False)
    frame(ctx, size / 2, size / 2, state, 0, *params)
    start = time.process_time()
    for n in range(500):
        frame(ctx, size / 2, size / 2, state, n / 20, *params)
    print(f"{state} {size}px: {(time.process_time() - start) * 2:.3f} ms/frame (warm cache)")
