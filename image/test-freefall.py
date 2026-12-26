#!/usr/bin/env python3
"""Freefall planning, real terminal execution and Home's process boundary."""
import asyncio
from dataclasses import asdict
import io
import json
import os
from pathlib import Path
import signal
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

LIB = Path(__file__).parent / "mkosi.extra/usr/lib/corridor"
sys.path.insert(0, str(LIB))
from freefall.commands import parse_line
from freefall.providers.fake import FakeProvider
from freefall.types import Frame
from PIL import Image
import home_freefall
from freefall_worker import Runner, terminal_run, terminal_spec, same_target


def frame(color="white"):
    out = io.BytesIO()
    Image.new("RGB", (320, 200), color).save(out, "JPEG")
    return Frame(out.getvalue(), 320, 200, time.monotonic(), meta={"geometry": ("fake", {}, 1, "normal")})


class Desktop:
    def __init__(self):
        self.calls = []
        self.image = frame()
        self.focus_id = 1
        self.app = "fixture"

    async def capture(self):
        return self.image

    async def focus(self):
        return dict(id=self.focus_id, pid=1, app_id=self.app)

    async def execute(self, cmd, observation):
        self.calls.append(cmd.raw)


class Planning(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.settings = dict(provider="fake:demo", cwd=self.tmp.name, execute=True,
                             terminal=True, timeout=30, max_turns=4, confirm_screen=True)
        self.desktop = Desktop()
        self.approvals = []

    async def approve(self, kind, detail):
        self.approvals.append((kind, detail))
        return True

    def runner(self, scripts, confirm=None):
        return Runner(self.settings, desktop=self.desktop, provider=FakeProvider(script=scripts),
                      confirm=confirm or self.approve, notify=lambda *a, **k: None)

    async def test_real_terminal_then_observe_then_done(self):
        cmd = {"argv": [sys.executable, "-c", "print('terminal-gercek')"]}
        r = self.runner(["terminal " + json.dumps(cmd) + '\ndone "erken"', 'done "çıktı okundu"'])
        result = await r.run("Terminal çıktısını kontrol et")
        self.assertEqual(result["status"], "done")
        self.assertIn("terminal-gercek", result["result"])
        self.assertEqual(len(r.provider.calls), 2)
        self.assertEqual([x[0] for x in self.approvals], ["session", "terminal"])

    async def test_dry_run_changes_nothing(self):
        self.settings["execute"] = False
        r = self.runner('click 20 30\ntype "selam"')
        result = await r.run("Önizle")
        self.assertEqual(result["steps"], 0)
        self.assertFalse(self.desktop.calls)
        self.assertNotIn("terminal", [x[0] for x in self.approvals])

    async def test_denial_never_acts(self):
        async def reject(kind, detail):
            return kind == "session"
        r = self.runner("click 20 30", reject)
        self.assertEqual((await r.run("Tıkla"))["status"], "cancelled")
        self.assertFalse(self.desktop.calls)

    async def test_refused_session_never_captures(self):
        async def reject(*_):
            return False
        r = self.runner("click 20 30", reject)
        with patch.object(self.desktop, "capture", side_effect=AssertionError("captured")):
            self.assertEqual((await r.run("Tıkla"))["status"], "cancelled")

    async def test_one_screen_action_per_observation(self):
        r = self.runner(['click 20 30\nclick 80 90\ndone "erken"', 'done "kontrol edildi"'])
        result = await r.run("Birinci hedefe tıkla")
        self.assertEqual(result["status"], "done")
        self.assertEqual(self.desktop.calls, ["click 20 30"])
        self.assertEqual(len(r.provider.calls), 2)

    async def test_invalid_batch_cannot_partially_execute(self):
        r = self.runner('click 20 30\nclick 9999 9999')
        with self.assertRaises(ValueError):
            await r.run("Tıkla")
        self.assertFalse(self.desktop.calls)

    async def test_focus_changes_while_asking_replans(self):
        async def approve(kind, detail):
            if kind == "screen":
                self.desktop.focus_id = 2
            return True
        r = self.runner(['click 20 30', 'done "odak değişti"'], approve)
        result = await r.run("Tıkla")
        self.assertFalse(self.desktop.calls)
        self.assertEqual(result["steps"], 0)

    async def test_transport_restarts_dont_double_click(self):
        r = self.runner(['click 20 30', 'done "ok"'])
        r.provider.unreliable_seed = 4
        r.provider.restart_after = 1
        await r.run("Tıkla")
        self.assertEqual(self.desktop.calls, ["click 20 30"])

    async def test_terminal_cannot_be_typed_through_screen(self):
        self.desktop.app = "Alacritty"
        result = await self.runner('type "echo bypass"').run("Yaz")
        self.assertEqual(result["status"], "rejected")
        self.assertFalse(self.desktop.calls)

    async def test_terminal_failure_is_observed(self):
        result = await terminal_run(dict(argv=[sys.executable, "-c", "import sys; print('hata'); sys.exit(7)"],
                                        cwd=self.tmp.name))
        self.assertEqual(result["exit_code"], 7)
        self.assertIn("hata", result["output"])

    async def test_terminal_environment_has_no_provider_key(self):
        with patch.dict(os.environ, {"OPENAI_API_KEY": "secret-marker", "PYTHONPATH": "/bad"}):
            result = await terminal_run(dict(argv=[sys.executable, "-c", "import os; print(os.getenv('OPENAI_API_KEY')); print(os.getenv('PYTHONPATH'))"],
                                            cwd=self.tmp.name))
        self.assertEqual(result["output"], "None\nNone\n")

    async def test_terminal_timeout_and_output_limit(self):
        with self.assertRaises(TimeoutError):
            await terminal_run(dict(argv=[sys.executable, "-c", "import time; time.sleep(20)"], cwd=self.tmp.name), .15)
        result = await terminal_run(dict(argv=[sys.executable, "-c", "print('a'*20000)"], cwd=self.tmp.name))
        self.assertTrue(result["truncated"])
        self.assertEqual(result["exit_code"], 0)
        self.assertLess(len(result["output"]), 16500)


class Boundary(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.env = patch.dict(os.environ, {"XDG_RUNTIME_DIR": str(self.root)})
        self.env.start()
        self.addCleanup(self.env.stop)
        self.settings = home_freefall.Settings(sys.executable, "fake:demo", str(self.root), timeout=30)

    def test_terminal_real_worker_roundtrip(self):
        seen = []
        result = home_freefall.request(self.settings, "terminal",
            json.dumps(dict(argv=["/usr/bin/printf", "merhaba %s", "dünya"])), execute=True,
            confirm=lambda kind, detail, cancel: seen.append(detail) or True)
        self.assertEqual(result["status"], "done")
        self.assertEqual(json.loads(result["result"])["output"], "merhaba dünya")
        self.assertEqual(seen[0]["cwd"], str(self.root))

    def test_declined_terminal_no_side_effects(self):
        target = self.root / "not-created"
        result = home_freefall.request(self.settings, "terminal", json.dumps(dict(argv=["/usr/bin/touch", str(target)])),
                                      execute=True, confirm=lambda *_: False)
        self.assertEqual(result["status"], "cancelled")
        self.assertFalse(target.exists())

    def test_settings_validate_permissions_and_paths(self):
        for data in ({"terminal": "true"}, {"confirm_screen": 1}, {"timeout": True}, {"python": "python"},
                     {"provider": "bad provider"}, {"max_turns": 31}):
            with self.subTest(data=data), self.assertRaises(ValueError):
                home_freefall.configuration(dict(freefall=dict(enabled=True, **data)))
        self.assertIsNone(home_freefall.configuration(dict(freefall=dict(enabled=False))))

    def test_global_stop_kills_terminal_descendants(self):
        marker = self.root / "child.pid"
        started = threading.Event()
        script = "import subprocess,time,pathlib; p=subprocess.Popen(['/usr/bin/sleep','60']); pathlib.Path(" + repr(str(marker)) + ").write_text(str(p.pid)); time.sleep(60)"
        result = []
        worker = threading.Thread(target=lambda: result.append(home_freefall.request(
            self.settings, "terminal", json.dumps(dict(argv=[sys.executable, "-c", script])), execute=True,
            confirm=lambda *_: started.set() or True)))
        worker.start()
        try:
            self.assertTrue(started.wait(5))
            end = time.monotonic() + 5
            while not marker.exists() and time.monotonic() < end:
                time.sleep(.02)
            self.assertTrue(marker.exists())
            child = int(marker.read_text())
            home_freefall.request_stop()
            worker.join(4)
            self.assertFalse(worker.is_alive())
            self.assertEqual(result[0]["status"], "cancelled")
            proc = Path(f"/proc/{child}/stat")
            end = time.monotonic() + 2
            while proc.exists() and proc.read_text().split()[2] != "Z" and time.monotonic() < end:
                time.sleep(.02)
            self.assertTrue(not proc.exists() or proc.read_text().split()[2] == "Z")
        finally:
            home_freefall.request_stop()
            worker.join(4)

    def test_frame_target_change_detected(self):
        self.assertTrue(same_target(frame(), frame(), parse_line("click 10 10")))
        self.assertFalse(same_target(frame(), frame("black"), parse_line("click 10 10")))

if __name__ == "__main__":
    unittest.main()
