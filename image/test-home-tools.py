#!/usr/bin/env python3
"""The only PATH used by the executor here contains test programs."""
import json
import os
import socket
import sys
import tempfile
import threading
import time
import types
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).parent / "mkosi.extra/usr/lib/corridor"))
import home_assistant as client
import home_tools as tools

FAKE = r"""
import json, os, sys, time
from pathlib import Path
argv = [Path(sys.argv[0]).name, *sys.argv[1:]]
with open(os.environ["CALLS"], "a") as out:
    print(json.dumps(argv), file=out)
if os.getenv("FAIL") == argv[0]:
    print("DO_NOT_LOG", file=sys.stderr)
    sys.exit(7)
if os.getenv("SLOW"):
    time.sleep(8)
if os.getenv("LARGE"):
    print("x" * 1500000)
elif argv[0] == "wpctl" and argv[1] == "get-volume":
    print(os.getenv("LEVEL", "Volume: 0.60"))
elif "get_workspaces" in argv:
    print(os.environ["WORKSPACES"])
elif "get_tree" in argv:
    print(os.environ["TREE"])
elif argv[0] == "ip":
    print('[{"ifname":"wlan0","addr_info":[{"scope":"global","local":"10.0.0.2"}]}]')
elif argv[0] == "nmcli":
    print("WiFi")
"""

GET_WS = ["swaymsg", "-r", "-t", "get_workspaces"]
TREE = ["swaymsg", "-r", "-t", "get_tree"]
VOLUME = ["wpctl", "get-volume", tools.SINK]


def ws(n):
    return ["swaymsg", "-q", f"workspace --no-auto-back-and-forth {n}"]


def target(action):
    return ["swaymsg", "-q", "[con_id=42 pid=111] " + action]


def plan(*steps):
    steps = [dict(tool=name, args=args) for name, args in steps]
    head = steps[0] if len(steps) == 1 else dict(tool="cok_adimli", args={"adimlar": steps})
    return dict(head, id="a" * 32, dry_run=True, status="confirm", needs_confirm=True,
                message="Önizleme", plan=steps, **{"exec": "client"})


class Local(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = root = Path(tmp.name)
        self.calls = root / "calls"
        self.log = root / "state/corridor/assistant-actions.log"
        for name in ("swaymsg", "corridor", "wpctl", "brave-browser", "alacritty", "ip", "nmcli"):
            file = root / name
            file.write_text(f"#!{sys.executable} -B\n" + FAKE)
            file.chmod(0o700)
        for desktop, _, _ in tools.APPS.values():
            (root / desktop).touch()
        (root / "111").mkdir()
        (root / "111/exe").symlink_to("/opt/brave.com/brave/brave")
        self.enterContext(patch.multiple(tools, PROC=root, SYS=root, DISPLAY=root, DESKTOP=root))
        self.enterContext(patch.dict(os.environ, PATH=str(root), CALLS=str(self.calls),
                                     XDG_STATE_HOME=str(root / "state"), XDG_CONFIG_HOME=str(root / "config"),
                                     WORKSPACES=json.dumps([dict(name="ultra", focused=True), dict(name="2")])))
        self.node = dict(id=42, pid=111, app_id="brave-browser", focused=False)
        self.tree()
        tools.UNDO.clear()
        self.addCleanup(tools.UNDO.clear)

    def tree(self, name="2", **changes):
        win = dict(self.node, **changes)
        os.environ["TREE"] = json.dumps(dict(nodes=[dict(type="workspace", name=name, floating_nodes=[win])]))

    def argv(self):
        return [json.loads(row) for row in self.calls.read_text().splitlines()] if self.calls.exists() else []

    def check(self, name, args, expected):
        self.calls.unlink(missing_ok=True)
        result = tools.run_tool(name, args)
        self.assertTrue(result["ok"], (name, args, result))
        self.assertEqual(self.argv(), expected)
        self.assertLessEqual(len(result["message"]), 600)
        return result["message"]

    def test_close_all_owned_windows_across_host_workspaces_only(self):
        other = dict(self.node, id=43)
        guest = dict(self.node, id=99)
        os.environ["TREE"] = json.dumps(dict(nodes=[
            dict(type="workspace", name="ultra", nodes=[self.node]),
            dict(type="workspace", name="2", floating_nodes=[other]),
            dict(type="workspace", name="windows", nodes=[guest]),
            dict(type="workspace", name="zorin", nodes=[dict(guest, id=100)])]))
        self.check("pencere_kapat", {"uygulama": "brave"},
                   [TREE, target("kill"), ["swaymsg", "-q", "[con_id=43 pid=111] kill"]])

    def test_audio_and_undo(self):
        set_volume = ["wpctl", "set-volume", "-l", "1.0", tools.SINK]
        mute = ["wpctl", "set-mute", tools.SINK]
        self.check("ses_durum", {}, [VOLUME])
        self.check("ses_seviyesi_ayarla", {"yuzde": 0}, [VOLUME, set_volume + ["0%"]])
        self.check("geri_al", {}, [set_volume + ["60%"]])
        self.check("ses_kapat_ac", {"sessiz": True}, [VOLUME, mute + ["1"]])
        self.check("geri_al", {}, [mute + ["0"]])
        self.assertFalse(tools.run_tool("geri_al", {})["ok"])
        self.check("ses_degistir", {"yon": "azalt"}, [VOLUME, set_volume + ["50%"]])
        os.environ["LEVEL"] = "Volume: 0.95 [MUTED]"
        self.check("ses_degistir", {"yon": "artir"}, [VOLUME, set_volume + ["100%"]])
        self.check("ses_kapat_ac", {"sessiz": False}, [VOLUME, mute + ["0"]])

    def test_apps_and_search(self):
        brave = ["brave-browser", "--new-window"]
        self.check("uygulama_ac", {"uygulama": "brave"}, [GET_WS, ws(1), brave])
        self.check("uygulama_ac", {"uygulama": "terminal"}, [GET_WS, ws(1), ["alacritty"]])
        self.check("uygulama_listele", {}, [])
        self.check("site_ac", {"adres": "github.com/Org/Repo"}, [
            GET_WS, ws(1), brave + ["https://github.com/Org/Repo"]])
        self.check("web_ara", {"sorgu": "çok güzel"}, [
            GET_WS, ws(1), brave + ["https://search.brave.com/search?q=%C3%A7ok+g%C3%BCzel"]])
        (self.root / "brave-browser.desktop").unlink()
        self.calls.unlink()
        self.assertFalse(tools.run_tool("uygulama_ac", {"uygulama": "brave"})["ok"])
        self.assertFalse(self.argv())

    def test_workspaces_and_only_owned_windows(self):
        self.check("calisma_alani_gec", {"alan": 10}, [GET_WS, ws(10)])
        self.check("geri_al", {}, [ws("ultra")])
        self.check("calisma_alani_degistir", {"yon": "geri"}, [GET_WS, ws(2)])
        self.check("pencere_listele", {}, [TREE])
        self.check("pencere_odakla", {"uygulama": "brave"}, [TREE, GET_WS, target("focus")])
        self.check("pencere_degistir", {"yon": "ileri"}, [TREE, GET_WS, target("focus")])
        self.check("pencere_tam_ekran", {}, [TREE, GET_WS, target("focus"), target("fullscreen enable")])
        self.check("geri_al", {}, [TREE, target("fullscreen disable")])
        self.tree(fullscreen_mode=1, focused=True)
        self.check("pencere_tam_ekran", {"etkin": True}, [TREE, GET_WS])
        self.check("pencere_tam_ekran", {"etkin": False}, [TREE, GET_WS, target("fullscreen disable")])
        self.tree()
        for name in ("pencere_kapat", "surec_kapat"):
            self.check(name, {"uygulama": "brave"}, [TREE, target("kill")])
        for change in (dict(pid=True), dict(id="42] kill"), dict(app_id="brave-browser-fake"),
                       dict(name="windows"), dict(name="zorin"), dict(app_id="org.corridor.Home"),
                       dict(app_id="Alacritty"), dict(pid=112)):
            self.tree(**change)
            self.calls.unlink()
            self.assertFalse(tools.run_tool("pencere_kapat", {"uygulama": "brave"})["ok"])
            self.assertEqual(self.argv(), [TREE])
        self.tree()
        with patch("home_tools.os.getuid", return_value=os.getuid() + 1):
            self.assertIsNone(tools.owned_app(self.node))
        (self.root / "111/exe").unlink()
        (self.root / "111/exe").symlink_to("/tmp/brave")
        self.assertIsNone(tools.owned_app(self.node))

    def test_info(self):
        (self.root / "meminfo").write_text("MemTotal: 1048576 kB\nMemAvailable: 524288 kB")
        (self.root / "loadavg").write_text("0.23 0.35 0.45")
        (self.root / "uptime").write_text("3720.5 0")
        for key in ("saat_tarih", "sistem_ozet", "cpu_ram_bilgi", "disk_bilgi", "acik_kalma_suresi"):
            self.check(key, {}, [])
        for key in ("ag_durum", "ip_bilgi"):
            self.assertIn("10.0.0.2", self.check(key, {}, [["ip", "-j", "address", "show", "up"]]))
        self.check("wifi_listele", {}, [["nmcli", "-t", "-f", "SSID", "device", "wifi", "list", "--rescan", "no"]])
        for key in ("pil_bilgi", "sicaklik_bilgi"):
            self.assertFalse(tools.run_tool(key, {})["ok"])
        bat = self.root / "power_supply/BAT0"
        bat.mkdir(parents=True)
        (bat / "capacity").write_text("77")
        (bat / "status").write_text("Charging")
        self.assertIn("%77", self.check("pil_bilgi", {}, []))
        temp = self.root / "thermal/thermal_zone0/temp"
        temp.parent.mkdir(parents=True)
        temp.write_text("42000")
        self.assertIn("42.0", self.check("sicaklik_bilgi", {}, []))

    def respond(self, *replies):
        self.requests = []
        server = socket.socket(socket.AF_UNIX)
        try:
            server.bind(str(self.root / "settings.sock"))
        except PermissionError:
            server.close()
            responses = iter(replies)
            def settings(**payload):
                self.requests.append(payload)
                reply = next(responses)
                if reply.get("ok") is not True:
                    raise tools.ToolError("Corridor isteği kabul etmedi.")
                return reply
            self.enterContext(patch.object(tools.Job, "settings", side_effect=settings))
            return
        server.settimeout(2)
        server.listen()
        def serve():
            with server:
                for reply in replies:
                    with server.accept()[0] as conn, conn.makefile("rb") as reader:
                        self.requests.append(json.loads(reader.readline()))
                        conn.sendall(json.dumps(reply).encode() + b"\n")
        thread = threading.Thread(target=serve)
        thread.start()
        self.addCleanup(thread.join)

    def test_brightness(self):
        self.respond(dict(ok=True, percent=61), dict(ok=True, percent=80), dict(ok=True, percent=61))
        self.check("parlaklik_ayarla", {"yuzde": 80}, [])
        self.check("geri_al", {}, [])
        self.assertEqual(self.requests, [dict(command="brightness", action="get"),
                                       dict(command="brightness", action="set", value=80),
                                       dict(command="brightness", action="set", value=61)])

    def test_doors_generation_and_graceful_only(self):
        self.respond(*([{"ok": True}] * 2))
        info = dict(generation=7, state="running", booted=True)
        def snapshot(age=0, **changes):
            (self.root / "status.json").write_text(json.dumps(
                dict(ok=True, timestamp=time.time()-age, doors=dict(windows=dict(info, **changes)))))
        arg = {"kapi": "windows"}
        snapshot()
        self.check("kapi_durum", arg, [])
        self.check("kapi_gec", arg, [["swaymsg", "-q", "-t", "send_tick", "nop corridor-show windows"]])
        self.check("kapi_durdur", arg, [])
        self.check("kapi_yeniden_baslat", arg, [])
        self.check("kapi_baslat", arg, [["swaymsg", "-q", "-t", "send_tick", "nop corridor-show windows"]])
        snapshot(booted=False)
        self.assertFalse(tools.run_tool("kapi_gec", arg)["ok"])
        snapshot(state="stopped")
        self.check("kapi_baslat", arg, [["swaymsg", "-q", "-t", "send_tick", "nop corridor-start windows"]])
        snapshot(age=7)
        self.assertFalse(tools.run_tool("kapi_durdur", arg)["ok"])
        base = dict(command="door-actions", door="windows", generation=7)
        self.assertEqual(self.requests, [dict(base, action="stop", confirmed=True),
                                       dict(base, action="restart", confirmed=True)])

    def test_no_injection_or_policy_override(self):
        bad = ("x;y", "$(id)", "a b", "..", "x"*241, "x\x00", "\n", True, None, [], {}, 1.0)
        for name, field in tools.SCHEMA.items():
            for value in bad:
                if field in ("sorgu", "metin") and value == "a b" or field == "sessiz" and value is True:
                    continue
                args = {field or "extra": value}
                with self.subTest(name=name, args=args):
                    self.assertFalse(tools.run_tool(name, args)["ok"])
            self.assertFalse(tools.run_tool(name, {"approved": True})["ok"])
        for name in ["dosya_sil", "dosya_ac", "shell", "ssh", "oynat", "kapi_force_off",
                     "bilgisayar_kapat", "paket_kur", "servis_yeniden_baslat", [], None]:
            self.assertFalse(tools.run_tool(name, {})["ok"])
        for value in ("file:///etc/passwd", "taslak.pdf", "foo.local", "a.b/../c", "--no-sandbox", "https://a.com;x",
                      "a.com:123", "http://127.0.0.1", "evil.com/%2e%2e", "javascript:alert(1)",
                      "user:pass@github.com", "https://a.com?q=SECRET", "github.com/$()"):
            self.assertFalse(tools.run_tool("site_ac", {"adres": value})["ok"])
        for value in (0, 11, -1, 120, 10**200):
            self.assertFalse(tools.run_tool("calisma_alani_gec", {"alan": value})["ok"])
        self.assertFalse(tools.run_tool("ses_seviyesi_ayarla", {"yuzde": 101})["ok"])
        self.assertFalse(self.argv())

    def test_bounded_and_cancelled(self):
        for env, code in (({"FAIL": "wpctl"}, "failed"), ({"SLOW": "1"}, "timeout"),
                          ({"LARGE": "1"}, "failed"), ({"LEVEL": "broken"}, "failed")):
            with patch.dict(os.environ, env), patch.object(tools, "TIMEOUT", .3):
                result = tools.run_tool("ses_durum", {})
                self.assertEqual(result["code"], code)
                self.assertNotIn("DO_NOT_LOG", str(result))
        cancel = threading.Event()
        with patch.dict(os.environ, SLOW="1"):
            threading.Timer(.15, cancel.set).start()
            start = time.monotonic()
            self.assertEqual(tools.run_tool("ses_durum", {}, cancel=cancel)["code"], "cancelled")
            self.assertLess(time.monotonic()-start, 1)
        (self.root / "wpctl").unlink()
        self.assertEqual(tools.run_tool("ses_durum", {})["code"], "missing")

    def test_launch_failure_and_no_application_fallback(self):
        with patch.dict(os.environ, FAIL="brave-browser"):
            result = tools.run_tool("site_ac", {"adres": "github.com"})
        self.assertFalse(result["ok"])
        self.assertEqual(self.argv(), [GET_WS, ws(1), ["brave-browser", "--new-window", "https://github.com"],
                                       ws("ultra")])
        self.assertNotIn("DO_NOT_LOG", self.log.read_text())
        self.assertNotIn("github.com", self.log.read_text())
        self.assertFalse(tools.run_tool("uygulama_ac", {"uygulama": "firefox"})["ok"])

    def test_goose_log_step(self):
        self.assertTrue(tools.run_tool("saat_tarih", {}, agent_step=2)["ok"])
        entry = json.loads(self.log.read_text())
        self.assertEqual((entry["agent"], entry["step"], entry["result"]), ("goose", 2, "ok"))

    def test_log_clipboard_privacy_and_rotation(self):
        board = Mock(return_value="SECRET")
        with patch.dict(sys.modules, home_clipboard=types.SimpleNamespace(clipboard=board)):
            self.check("pano_oku", {}, [])
            self.check("pano_yaz", {"metin": "SECRET"}, [])
            self.assertEqual([a.args[0] for a in board.call_args_list], [None, "SECRET"])
        for name, args in (("web_ara", {"sorgu": "SECRET"}), ("site_ac", {"adres": "SECRET.org"})):
            self.assertTrue(tools.run_tool(name, args)["ok"])
        data = self.log.read_text()
        self.assertNotIn("SECRET", data)
        self.assertEqual(self.log.stat().st_mode & 0o777, 0o600)
        self.assertEqual(len(data.splitlines()), 4)
        with patch.object(tools, "LOG_LIMIT", 1500):
            for _ in range(25):
                self.check("saat_tarih", {}, [])
        self.assertEqual(len(list(self.log.parent.glob("assistant-actions.log*"))), 2)
        self.assertLess(self.log.stat().st_size, 1500)
        self.log.unlink()
        self.log.symlink_to(self.calls)
        self.assertFalse(tools.run_tool("ses_durum", {})["ok"])
        self.assertFalse(self.argv())

    def test_plan_preflight_failure_and_limits(self):
        audio = ("ses_durum", {})
        invalid = plan(audio, ("bilgisayar_kapat", {}))
        for card in (invalid, plan(audio, audio, audio, audio), dict(plan(audio), dry_run=False),
                     dict(plan(audio), args={"a": 1}), dict(plan(audio), **{"exec": "server"})):
            result, rows = client.execute_plan(card, threading.Event())
            self.assertEqual(result["status"], "rejected")
            self.assertFalse(rows)
        self.assertFalse(self.argv())
        with patch.dict(os.environ, FAIL="wpctl"):
            result, rows = client.execute_plan(plan(("saat_tarih", {}), audio, audio), threading.Event())
        self.assertEqual(result["status"], "rejected")
        self.assertIn("2.", result["message"])
        self.assertEqual([r["code"] for r in rows], ["ok", "failed"])
        self.assertEqual(self.argv(), [VOLUME])
        with patch.object(tools, "PLAN_SECONDS", -1):
            result, rows = client.execute_plan(plan(audio, audio), threading.Event())
            self.assertEqual(rows, [dict(tool="ses_durum", code="timeout")])
        self.assertEqual(self.argv(), [VOLUME])

    def test_execute_strict_and_persistent(self):
        cfg = self.root / "config/corridor/assistant.toml"
        cfg.parent.mkdir(parents=True)
        text = 'enabled = true\nhost = "127.0.0.1"\nport = 1234\n# ayar\n'
        for extra in ("", "execute=1", 'execute="true"', "execute=false"):
            cfg.write_text(text + extra)
            self.assertFalse(client.configuration().execute)
        self.assertTrue(client.save_execute(True).execute)
        self.assertIn(text, cfg.read_text())
        self.assertFalse(client.save_execute(False).execute)


if __name__ == "__main__":
    unittest.main()
