#!/usr/bin/env python3
"""Focus and card visibility contracts; no display, GPU or audio."""
import json
from pathlib import Path
import subprocess
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).parent / "mkosi.extra/usr/lib/corridor"))
import home_agent_context as context


def tree(workspace, **window):
    return dict(nodes=[dict(type="workspace", name=workspace, nodes=[dict(focused=True, **window)])])


class Desktop(unittest.TestCase):
    def test_workspace_identity_and_stale_status(self):
        for door in ("windows", "zorin"):
            self.assertEqual(context.active_desktop(tree(door, app_id="looking-glass")), door)
            self.assertEqual(context.active_desktop(tree("ultra", app_id="corridor-" + door)), door)
            self.assertEqual(context.active_desktop(tree("2", window=1,
                window_properties={"class": "corridor-" + door})), door)
            self.assertEqual(context.active_desktop({}, workspace=door), door)
            self.assertEqual(context.active_desktop({}, foreground=door), door)
        self.assertEqual(context.active_desktop(tree("ultra", app_id="brave"), foreground="windows"), "ultra")
        self.assertEqual(context.active_desktop(tree("3", app_id="alacritty"), foreground="zorin"), "ultra")

    def test_request_snapshot_and_fallback(self):
        with patch.object(context.subprocess, "run", return_value=subprocess.CompletedProcess(
                [], 0, stdout=json.dumps(tree("windows", app_id="corridor-windows")).encode())):
            self.assertEqual(context.current_desktop(), "windows")
        with patch.object(context.subprocess, "run", side_effect=OSError), patch.object(
                context.Path, "read_text", return_value=json.dumps(dict(ok=True, timestamp=100, foreground="zorin"))), patch("time.time", return_value=101):
            self.assertEqual(context.current_desktop(), "zorin")
        with patch.object(context.subprocess, "run", side_effect=OSError), patch.object(
                context.Path, "read_text", return_value=json.dumps(dict(ok=True, timestamp=100, foreground="zorin"))), patch("time.time", return_value=110):
            self.assertEqual(context.current_desktop(), "ultra")

    def test_door_fullscreen_card_stays_visible(self):
        for workspace in ("ultra", "windows", "zorin"):
            for identity in ("corridor-windows", "corridor-zorin", "looking-glass"):
                self.assertEqual(context.agent_context(tree(workspace, app_id=identity,
                    fullscreen_mode=1), workspace), (False, False))
        self.assertEqual(context.agent_context(tree("ultra", app_id="game", fullscreen_mode=1), "ultra"), (False, True))
        self.assertEqual(context.agent_context(dict(nodes=[dict(type="workspace", name="ultra", focused=True)]), "ultra"), (True, False))


if __name__ == "__main__":
    unittest.main()
