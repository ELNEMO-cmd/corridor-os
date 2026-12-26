#!/usr/bin/env python3
"""Door pill logic checks for Home; GTK and Home helper modules are stubbed so this runs without a display."""
import sys
import types
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent / "mkosi.extra/usr/lib/corridor"))
gi = types.ModuleType("gi")
gi.repository = types.ModuleType("gi.repository")
for name in ("Gdk", "Gio", "GLib", "Gtk"):
    setattr(gi.repository, name, mock.MagicMock())
gi.repository.Gtk.Box = type("Box", (), {})  # real base class so DoorTrigger methods are testable
stubs = {"gi": gi, "gi.repository": gi.repository}
for name in ("home_glass", "home_motion", "home_settings", "home_widgets"):
    stubs[name] = mock.MagicMock()
with mock.patch.dict(sys.modules, stubs):
    import home_doors


def snap(zorin, windows):
    door = lambda state, booted: {"state": state, "booted": booted}
    return {"doors": {"zorin": door(*zorin), "windows": door(*windows)}}


class BothPill(unittest.TestCase):
    def pill(self, zorin, windows):
        return home_doors.both_pill(snap(zorin, windows), False, False)

    def test_one_door_booting_does_not_animate_both(self):
        self.assertEqual(self.pill(("stopped", False), ("starting", False)), ("Both", "unavailable"))
        self.assertEqual(self.pill(("stopped", False), ("running", False)), ("Both", "unavailable"))
        self.assertEqual(self.pill(("running", False), ("failed", False)), ("Both", "unavailable"))

    def test_both_doors_booting_animates_both(self):
        self.assertEqual(self.pill(("starting", False), ("starting", False)), ("Both", "starting"))
        self.assertEqual(self.pill(("running", True), ("running", False)), ("Both", "starting"))

    def test_idle_and_ready_states_are_unchanged(self):
        self.assertEqual(self.pill(("stopped", False), ("failed", False)), ("Start both", "available"))
        self.assertEqual(self.pill(("running", True), ("running", True)), ("Stop both", "ready"))
        self.assertEqual(self.pill(("running", True), ("stopped", False)), ("Both", "unavailable"))


class MenuClose(unittest.TestCase):
    def menu(self, **state):
        door = object.__new__(home_doors.DoorTrigger)
        door.menus = types.SimpleNamespace(current=door)
        door.keyboard = door.over_button = door.over_panel = door.engaged = door.pressing = False
        door.close_source = 0
        for key, value in state.items():
            setattr(door, key, value)
        home_doors.GLib.timeout_add.reset_mock()
        home_doors.GLib.timeout_add.return_value = 7
        door.queue_close()
        return home_doors.GLib.timeout_add

    def test_short_grace_before_the_pointer_reaches_the_menu(self):
        self.assertEqual(self.menu().call_args[0][0], home_doors.LEAVE_MS)

    def test_longer_grace_once_the_menu_was_used(self):
        self.assertEqual(self.menu(engaged=True).call_args[0][0], home_doors.PANEL_LEAVE_MS)
        self.assertGreater(home_doors.PANEL_LEAVE_MS, home_doors.LEAVE_MS)

    def test_no_close_while_a_button_is_held(self):
        self.menu(engaged=True, pressing=True).assert_not_called()


if __name__ == "__main__":
    unittest.main()
