#!/usr/bin/env python3
"""Cairo regression checks without GTK or a display."""

import sys
import unittest
from pathlib import Path

import cairo

sys.path.insert(0, str(Path(__file__).resolve().parent / "mkosi.extra/usr/lib/corridor"))
from home_orb import TAP_DURATION, draw_orb


def pixels(state="idle", time=0, **inputs):
    surface = cairo.ImageSurface(cairo.FORMAT_ARGB32, 180, 180)
    ctx = cairo.Context(surface)
    ctx.translate(90, 90)
    ctx.scale(.45, .45)
    draw_orb(ctx, state, time, **inputs)
    return bytes(surface.get_data())


class OrbTests(unittest.TestCase):
    def test_multiple_orbs_share_context(self):
        surface = cairo.ImageSurface(cairo.FORMAT_ARGB32, 800, 220)
        separate = cairo.ImageSurface(cairo.FORMAT_ARGB32, 800, 220)
        ctx = cairo.Context(surface)
        ctx.set_operator(cairo.OPERATOR_SOURCE)
        ctx.set_source_rgba(.2, .4, .9, .8)
        ctx.rectangle(4, 4, 792, 212)
        ctx.clip()
        ctx.move_to(5, 6)
        ctx.line_to(60, 53)

        def graphics_state():
            return (tuple(ctx.get_matrix()), ctx.get_operator(), ctx.clip_extents(),
                    ctx.get_source().get_rgba(), list(ctx.copy_path()))

        for i, (state, scale) in enumerate((("idle", .185), ("confirm", .54),
                                            ("thinking", .42), ("offline", .34))):
            # Compare a shared context with a fresh one for each draw.
            for c in (ctx, cairo.Context(separate)):
                c.save()
                c.translate(100 + i * 200, 110)
                c.scale(scale, scale)
                before = graphics_state()
                draw_orb(c, state, i * 2, miniature=i == 0, t_since_tap=.17, hover=.6)
                self.assertEqual(graphics_state(), before)
                c.restore()
        self.assertEqual(bytes(surface.get_data()), bytes(separate.get_data()))
        for i in range(4):
            self.assertTrue(any(surface.get_data()[4 * (110 * 800 + 100 + 200 * i):][:4]))

    def test_offline_never_moves(self):
        self.assertEqual(pixels("offline"), pixels("offline", 6, press=1, hover=1,
                                                   t_since_tap=.18, level=1))

    def test_input_ranges_and_listening(self):
        self.assertEqual(pixels(hover=2, press=-1), pixels(hover=1))
        self.assertEqual(pixels(level=1), pixels())
        self.assertEqual(pixels("listening", 1.75, level=2), pixels("listening", 1.75, level=1))
        self.assertNotEqual(pixels("listening", 1.75, level=1), pixels("listening", 1.75))

    def test_voice_states_are_distinct_even_without_motion(self):
        states = ("idle", "listening", "thinking", "speaking")
        self.assertEqual(len({pixels(state) for state in states}), len(states))
        for state in ("listening", "speaking"):
            self.assertNotEqual(pixels(state, level=0), pixels(state, level=1))
            self.assertNotEqual(pixels(state, 1, level=.7), pixels(state, 2, level=.7))

    def test_release_returns_to_rest(self):
        self.assertEqual(pixels(press=1), pixels(t_since_tap=0))
        self.assertNotEqual(pixels(t_since_tap=.2), pixels(t_since_tap=.2, ripple=False))
        self.assertEqual(pixels(t_since_tap=TAP_DURATION), pixels())


if __name__ == "__main__":
    unittest.main()
