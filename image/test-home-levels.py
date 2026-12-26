#!/usr/bin/env python3
"""Check event filtering and the shared Home level write queue."""
from pathlib import Path
import sys
import unittest

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parent / "mkosi.extra/usr/lib/corridor"))
from home_levels import Level, LevelChannel, PULSE_CHANGE, parse_volume


class LevelsTests(unittest.TestCase):
    def test_wpctl_level_and_muted_readback(self):
        for text, value in [
            ("Volume: 0.62", Level(62)),
            ("Volume: 0.75 [MUTED]", Level(75, True)),
            ("Volume: 1.15", Level(115)),
            ("Volume: nan", None),
            ("Volume: 0.22 [INVALID]", None),
            (None, None),
        ]:
            with self.subTest(text=text):
                self.assertEqual(parse_volume(text), value)

    def test_pulse_default_and_sink_events(self):
        for event in ("Event 'change' on sink #42", "Event 'change' on server #0", "Event 'remove' on sink #42"):
            self.assertTrue(PULSE_CHANGE.match(event))
        for event in ("Event 'new' on client #3", "Event 'change' on sink-input #42"):
            self.assertFalse(PULSE_CHANGE.match(event))

    def test_readback_serializes_drag_and_mute_and_coalesces_events(self):
        reads, operations, changes, feedback = [], [], [], []
        channel = LevelChannel(reads.append, lambda operation, done: operations.append((operation, done)),
                               feedback.append)
        channel.listen(changes.append)
        channel.refresh()
        channel.refresh()
        channel.set(35)
        channel.set(40)
        channel.set("mute")
        channel.set(55)
        channel.set(60)
        reads.pop()(Level(20))
        self.assertEqual(operations[0][0], 40)
        operations[0][1](Level(40))
        self.assertEqual(operations[1][0], "mute")
        operations[1][1](Level(40, True))
        self.assertEqual(operations[2][0], 60)
        for _ in range(10):
            channel.refresh()
        operations[2][1](Level(60, True))
        self.assertEqual(len(reads), 1)
        reads.pop()(Level(65, True))
        self.assertEqual(changes, [None, Level(60, True), Level(65, True)])
        self.assertEqual(feedback, [Level(60, True)])


if __name__ == "__main__":
    unittest.main()
