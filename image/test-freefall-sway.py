#!/usr/bin/env python3
"""Real Sway + GTK + Freefall + Goose integration, on a private headless display.

No desktop capture, model account or user app is used. Model replies are
scripted HTTP fixtures; all capture, input, terminal, Goose and MCP are real.
"""
import asyncio
from dataclasses import replace
import importlib.util
import json
import os
from pathlib import Path
import secrets
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
LIB = ROOT / "image/mkosi.extra/usr/lib/corridor"
sys.path[:0] = [str(LIB), str(ROOT / "integrations/laya")]
import home_assistant
import home_freefall
from freefall_desktop import SwayDesktop
from freefall.commands import parse_line
from asistan import goose_loop
from asistan.oturum import Oturum
from asistan.tcp import TcpSunucu

GTK_FIXTURE = '''import gi,json,os
from pathlib import Path
gi.require_version("Gtk", "3.0")
from gi.repository import Gtk,GLib
app=Gtk.Application(application_id="org.corridor.FreefallFixture")
def activate(app):
    win=Gtk.ApplicationWindow(application=app,title="Freefall fixture")
    win.set_default_size(700,400)
    box=Gtk.Box(orientation=Gtk.Orientation.VERTICAL,spacing=16)
    box.set_margin_top(40); box.set_margin_start(40); box.set_margin_end(40)
    entry=Gtk.Entry(); button=Gtk.Button(label="Test düğmesi"); count=[0]; events=[]
    entry.connect("key-press-event",lambda w,e: events.append([e.keyval,int(e.state),e.hardware_keycode]) or False)
    def clicked(*_):
        count[0]+=1
        button.set_label("Tıklandı · "+str(count[0]))
    button.connect("clicked",clicked)
    box.pack_start(entry,False,False,0); box.pack_start(button,False,False,0); win.add(box); win.show_all()
    def report():
        data={"text":entry.get_text(),"clicks":count[0],"events":events}
        for name,widget in (("entry",entry),("button",button)):
            pos=widget.translate_coordinates(win,0,0); b=widget.get_allocation()
            if pos: data[name]=dict(x=pos[0],y=pos[1],width=b.width,height=b.height)
        Path(os.environ["FIXTURE_REPORT"]).write_text(json.dumps(data))
        return True
    GLib.timeout_add(60,report)
app.connect("activate",activate); app.run([])
'''


def until(predicate, seconds=8):
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        try:
            value = predicate()
            if value:
                return value
        except (OSError, ValueError, KeyError):
            pass
        time.sleep(.05)
    raise AssertionError("Fixture zamanında hazır olmadı.")


class Model(BaseHTTPRequestHandler):
    def log_message(self, *_):
        pass

    def do_POST(self):
        req = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        if req.get("model") == "screen-fixture":
            self.server.frames += sum(1 for m in req["messages"] if isinstance(m.get("content"), list)
                                      for p in m["content"] if p.get("type") == "image_url")
            text = self.server.screen.pop(0)
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.end_headers()
            for delta, reason in (({"content": text}, None), ({}, "stop")):
                msg = dict(choices=[dict(index=0, delta=delta, finish_reason=reason)])
                self.wfile.write(b"data: " + json.dumps(msg).encode() + b"\n\n")
            self.wfile.write(b"data: [DONE]\n\n")
            return
        self.server.goose_seen.append(req)
        item = self.server.goose.pop(0)
        if callable(item):
            item = item(req)
        msg = dict(choices=[dict(message=item, finish_reason="tool_calls" if "tool_calls" in item else "stop")])
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.end_headers()
        self.wfile.write(json.dumps(msg).encode())


class SwayIntegration(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        for exe in ("sway", "grim", "wtype", "dbus-daemon"):
            if not shutil.which(exe):
                raise unittest.SkipTest("Eksik test aracı: " + exe)
        cls.tmp = tempfile.TemporaryDirectory(prefix="freefall-sway-")
        cls.root = Path(cls.tmp.name)
        cls.env = dict(os.environ, XDG_RUNTIME_DIR=str(cls.root), SWAYSOCK=str(cls.root / "sway.sock"),
                       WLR_BACKENDS="headless", WLR_RENDERER="pixman", WLR_HEADLESS_OUTPUTS="1",
                       WLR_LIBINPUT_NO_DEVICES="1", FIXTURE_REPORT=str(cls.root / "report.json"),
                       GTK_USE_PORTAL="0", NO_AT_BRIDGE="1", GIO_USE_VFS="local")
        cls.env.pop("DISPLAY", None)
        cls.env.pop("WAYLAND_DISPLAY", None)
        bus_config = cls.root / "bus.conf"
        bus_config.write_text('<busconfig><type>session</type><listen>unix:tmpdir=' + str(cls.root) +
                              '</listen><policy context="default"><allow send_destination="*"/>'
                              '<allow own="*"/><allow eavesdrop="true"/></policy></busconfig>')
        bus = subprocess.check_output(["dbus-daemon", "--config-file=" + str(bus_config), "--fork", "--print-address", "--print-pid"],
                                      env=cls.env, text=True).splitlines()
        cls.env["DBUS_SESSION_BUS_ADDRESS"] = bus[0]
        cls.bus_pid = int(bus[1])
        cfg = cls.root / "sway.conf"
        cfg.write_text("output HEADLESS-1 resolution 1000x700\nseat seat0 fallback true\ndefault_border none\n"
                       "font pango:Sans 12\nfocus_follows_mouse no\n")
        cls.log = (cls.root / "sway.log").open("w")
        cls.sway = subprocess.Popen(["sway", "-c", str(cfg)], env=cls.env, stdout=cls.log, stderr=cls.log)
        try:
            until(lambda: (cls.root / "sway.sock").exists())
            display = until(lambda: next(iter(cls.root.glob("wayland-*")), None))
            cls.env["WAYLAND_DISPLAY"] = display.name.removesuffix(".lock")
            fixture = cls.root / "fixture.py"
            fixture.write_text(GTK_FIXTURE)
            cls.fixture = subprocess.Popen(["/usr/bin/python3", "-B", str(fixture)], env=cls.env,
                                           stdout=cls.log, stderr=cls.log)
            until(lambda: cls.read_report().get("button"))
        except Exception:
            cls.sway.terminate()
            cls.sway.wait(timeout=3)
            print((cls.root / "sway.log").read_text())
            os.kill(cls.bus_pid, signal.SIGTERM)
            cls.tmp.cleanup()
            raise

    @classmethod
    def tearDownClass(cls):
        cls.fixture.terminate()
        cls.fixture.wait(timeout=3)
        cls.sway.terminate()
        cls.sway.wait(timeout=3)
        cls.log.close()
        os.kill(cls.bus_pid, signal.SIGTERM)
        cls.tmp.cleanup()

    @classmethod
    def read_report(cls):
        return json.loads((cls.root / "report.json").read_text())

    def test_action_contract_never_accepts_done_without_a_real_action(self):
        model = ThreadingHTTPServer(("127.0.0.1",0),Model)
        model.screen=['done "İşlem tamamlandı."\n']*3
        model.frames=0
        threading.Thread(target=model.serve_forever,daemon=True).start()
        try:
            settings=home_freefall.Settings(sys.executable,"openai-compatible:screen-fixture",str(self.root),
                                            timeout=30,max_turns=4,terminal=False,screen_mode="act",profile="freefall")
            before=self.read_report()["clicks"]
            with patch.dict(os.environ,dict(self.env,FREEFALL_OPENAI_COMPATIBLE_BASE_URL=f"http://127.0.0.1:{model.server_port}/v1"),clear=True):
                result=home_freefall.request(settings,"ask","Test düğmesine tıkla.",execute=True,confirm=lambda *_: True)
                self.assertEqual(result["status"],"error",result)
                self.assertIn("uygulanmadı",result["message"])
                self.assertEqual(self.read_report()["clicks"],before)
                self.assertGreaterEqual(model.frames,3)
                model.screen=['done "Yalnız gözlem yapıldı."\n']
                result=home_freefall.request(replace(settings,screen_mode="observe"),"ask","Ekranı yalnız oku.",execute=True,confirm=lambda *_: True)
                self.assertEqual(result["status"],"done",result)
                self.assertEqual(self.read_report()["clicks"],before)
                model.screen=['click 500 350\n']
                result=home_freefall.request(replace(settings,screen_mode="observe"),"ask","Yalnız oku; tıklama.",execute=True,confirm=lambda *_: True)
                self.assertEqual(result["status"],"error",result)
                self.assertEqual(self.read_report()["clicks"],before)
                model.screen=['say "Hedef düğme bulunamadı."\n']
                result=home_freefall.request(replace(settings,profile="qwen3-vl"),"ask","Print düğmesine tıkla.",execute=True,confirm=lambda *_: True)
                self.assertEqual(result["status"],"rejected",result)
                self.assertEqual(self.read_report()["clicks"],before)
        finally:
            model.shutdown();model.server_close()

    def test_refused_invalid_and_changed_focus_do_not_click(self):
        b = self.read_report()["button"]
        command = f'click {b["x"]+b["width"]/2} {b["y"]+b["height"]/2}'
        with patch.dict(os.environ, self.env, clear=True):
            binary = home_freefall.native_binary()
            for mode in ("invalid", "refuse", "changed-focus"):
                before = self.read_report()["clicks"]
                req = dict(op="act", text=command + ("\nclick 99999 0" if mode == "invalid" else ""),
                           settings=dict(cwd=str(self.root), execute=True, terminal=False, max_turns=1, timeout=10))
                p = subprocess.Popen([binary,"worker"], stdin=subprocess.PIPE, stdout=subprocess.PIPE)
                try:
                    p.stdin.write((json.dumps(req)+"\n").encode());p.stdin.flush()
                    confirmations = 0
                    for raw in p.stdout:
                        event = json.loads(raw)
                        if event["event"] == "confirm":
                            confirmations += 1
                            if mode == "changed-focus":
                                subprocess.run(["swaymsg","workspace 2"], check=True, stdout=subprocess.DEVNULL)
                            p.stdin.write((json.dumps(dict(op="approve",id=event["id"],approve=mode!="refuse"))+"\n").encode());p.stdin.flush()
                        if event["event"] == "result":
                            self.assertEqual(event["status"], "cancelled" if mode=="refuse" else "error",event)
                            break
                    p.wait(timeout=3)
                    self.assertEqual(confirmations,0 if mode=="invalid" else 1)
                    self.assertEqual(self.read_report()["clicks"], before)
                finally:
                    if p.poll() is None:p.kill();p.wait()
                    p.stdin.close();p.stdout.close()
                    subprocess.run(["swaymsg","workspace 1"], check=True, stdout=subprocess.DEVNULL)
                    time.sleep(.1)

    def test_observation_task_through_goose_has_no_input_actions(self):
        model=ThreadingHTTPServer(("127.0.0.1",0),Model)
        model.frames=0;model.goose_seen=[]
        model.screen=['done "Düğme metni okundu."\n']
        model.goose=[dict(role="assistant",content=None,tool_calls=[dict(id="observe",type="function",
                     function=dict(name="eller__ekran_gorevi",arguments=json.dumps(dict(gorev="Düğmenin yazısını yalnız oku.",mode="observe"))))]),dict(role="assistant",content="BITTI")]
        token="observation-fixture-token-0123456789"
        token_file=self.root/'observation-token';token_file.write_text(token);token_file.chmod(0o600)
        tcp=TcpSunucu(("127.0.0.1",0),Oturum(lambda _:dict(tool="disari",confidence=.35)),token.encode(),8192,goose=True)
        for server in (model,tcp):threading.Thread(target=server.serve_forever,daemon=True).start()
        real=os.environ.get("FREEFALL_REAL_MODELS")=="1"
        settings=home_freefall.Settings(sys.executable,"openai-compatible:screen-fixture",str(self.root),timeout=90,profile="freefall")
        if real:settings=replace(settings,provider="openai-compatible:"+os.environ.get("FREEFALL_TEST_MODEL","hibrit-cpu"),profile=os.environ.get("FREEFALL_TEST_PROFILE","hibrit"),key_file=os.environ.get("FREEFALL_TEST_KEY_FILE", ""))
        endpoint=home_assistant.Endpoint(*tcp.server_address,token_file,True,True,settings)
        approvals=[];before=self.read_report()["clicks"]
        def allow(kind,detail,cancel):
            approvals.append(kind)
            return kind=="session"
        try:
            with patch.dict(os.environ,dict(self.env,FREEFALL_OPENAI_COMPATIBLE_BASE_URL=os.environ.get("FREEFALL_TEST_BASE_URL","http://127.0.0.1:8019/v1") if real else f"http://127.0.0.1:{model.server_port}/v1"),clear=True),patch.object(goose_loop.Job,"port",int(os.environ.get("FREEFALL_TEST_GOOSE_PORT","8020")) if real else model.server_port):
                result=home_assistant.request(endpoint,"/ask",dict(text="Ekrandaki düğmenin üzerindeki yazıyı oku. Hiçbir tıklama, yazma veya başka ekran işlemi yapma."),120,confirm=allow)
            self.assertEqual(result["status"],"done",result)
            self.assertEqual(approvals,["session"])
            self.assertEqual(self.read_report()["clicks"],before)
        finally:
            for server in (tcp,model):server.shutdown();server.server_close()

    def test_capture_type_click_and_goose_terminal_screen_chain(self):
        async def physical():
            desktop = SwayDesktop()
            await desktop.doctor()
            f = await desktop.capture()
            self.assertEqual((f.width, f.height), (1000, 700))
            # Sway tiles this one fixture to fill the output; GTK supplies
            # real widget bounds. No guessed screen coordinates.
            entry = self.read_report()["entry"]
            x, y = entry["x"] + 30, entry["y"] + entry["height"] / 2
            def native_action(text):
                request=dict(op="act",text=text,settings=dict(cwd=str(self.root),execute=True,terminal=False))
                binary=home_freefall.native_binary()
                proc=subprocess.Popen([binary,"worker"],stdin=subprocess.PIPE,stdout=subprocess.PIPE,stderr=subprocess.PIPE)
                try:
                    proc.stdin.write((json.dumps(request)+"\n").encode());proc.stdin.flush()
                    while raw:=proc.stdout.readline():
                        event=json.loads(raw)
                        if event["event"]=="confirm":
                            proc.stdin.write((json.dumps(dict(op="approve",id=event["id"],approve=True))+"\n").encode());proc.stdin.flush()
                        if event["event"]=="result":
                            self.assertEqual(event["status"],"done",event);break
                    proc.wait(timeout=3)
                finally:
                    if proc.poll() is None:proc.kill();proc.wait()
                    proc.stdin.close();proc.stdout.close();proc.stderr.close()
            native_action(f"click {x} {y}")
            native_action('type "gerçek ekran yazısı"')
            native_action('press control+a')
            native_action('type "Freefall hazır"')
            return await desktop.capture()

        with patch.dict(os.environ, self.env, clear=True):
            captured = asyncio.run(physical())
            # Keep one synthetic screenshot as reviewable test evidence.
            artifact = ROOT / ".freefall-test/sway-fixture.jpg"
            artifact.parent.mkdir(exist_ok=True)
            artifact.write_bytes(captured.jpeg)
            try:
                until(lambda: self.read_report()["text"] == "Freefall hazır")
            except AssertionError:
                print("GTK report:", self.read_report())
                print("Sway log:", (self.root / "sway.log").read_text()[-3000:])
                raise
            model = ThreadingHTTPServer(("127.0.0.1", 0), Model)
            model.screen, model.goose, model.goose_seen, model.frames = [], [], [], 0
            token = secrets.token_hex(32)
            token_path = self.root / "token"
            token_path.write_text(token)
            token_path.chmod(0o600)
            session = Oturum(lambda _: dict(tool="disari", confidence=.35))
            tcp = TcpSunucu(("127.0.0.1", 0), session, token.encode(), 8192, goose=True)
            for server in (model, tcp):
                threading.Thread(target=server.serve_forever, daemon=True).start()
            try:
                def tool(name, **args):
                    return dict(role="assistant", content=None, tool_calls=[dict(id="fixture", type="function",
                        function=dict(name="eller__" + name, arguments=json.dumps(args)))])

                model.goose.append(tool("terminal_calistir", argv=["/usr/bin/printf", "goose-terminal-ok"]))

                def after_terminal(req):
                    self.assertIn("goose-terminal-ok", req["messages"][-1]["content"])
                    return tool("ekran_gorevi", gorev="Test düğmesine bir kez tıkla ve doğrula")

                model.goose += [after_terminal, dict(role="assistant", content="BITTI")]
                b = self.read_report()["button"]
                model.screen = [f'click {b["x"]+b["width"]/2} {b["y"]+b["height"]/2}\n',
                                'done "Test düğmesi bir kez tıklandı ve yeni ekran okundu."\n']
                settings = home_freefall.Settings(sys.executable, "openai-compatible:screen-fixture", str(self.root),
                                                  timeout=60, max_turns=4, profile="freefall")
                real_models = os.environ.get("FREEFALL_REAL_MODELS") == "1"
                if real_models:
                    settings = replace(settings, provider="openai-compatible:"+os.environ.get("FREEFALL_TEST_MODEL","hibrit-cpu"), profile=os.environ.get("FREEFALL_TEST_PROFILE","hibrit"), timeout=240,
                                       max_turns=12, key_file=os.environ.get("FREEFALL_TEST_KEY_FILE", ""))
                ep = home_assistant.Endpoint(*tcp.server_address, token_path, True, True, settings)
                before = self.read_report()["clicks"]
                approvals = []
                def authorize(kind, detail, cancel):
                    approvals.append(kind)
                    if kind=="session":return True
                    if kind=="terminal":
                        argv=detail["argv"]
                        allowed=(argv[0]=="/usr/bin/printf" and "goose-terminal-ok" in "".join(argv[1:])
                                 and all(s in ("goose-terminal-ok","goose-terminal-ok\n",r"goose-terminal-ok\n","%s","%s\n",r"%s\n","--") for s in argv[1:]))
                        if not allowed:print("Denied fixture terminal argv:",argv)
                        return allowed
                    parts=detail.get("command","").split()
                    if kind!="screen" or len(parts)<3 or parts[0]!="click" or set(parts[3:]) - {"left","x1"}:return False
                    try:x,y=map(float,parts[1:3])
                    except ValueError:return False
                    return b["x"]<=x<=b["x"]+b["width"] and b["y"]<=y<=b["y"]+b["height"]
                chain_start = time.monotonic()
                with patch.object(goose_loop.Job, "port", int(os.environ.get("FREEFALL_TEST_GOOSE_PORT","8020")) if real_models else model.server_port), patch.dict(os.environ, {
                    "FREEFALL_OPENAI_COMPATIBLE_BASE_URL": os.environ.get("FREEFALL_TEST_BASE_URL", "http://127.0.0.1:8019/v1") if real_models else f"http://127.0.0.1:{model.server_port}/v1"}):
                    result = home_assistant.request(ep, "/ask", {"text":
                        "Terminalde /usr/bin/printf ile goose-terminal-ok yazdır. Sonra ekrandaki Test düğmesi düğmesine bir kez tıkla ve sonucu kontrol et."
                        if real_models else "Önce terminalde kontrol et, sonra ekrandaki test düğmesine tıkla"},
                        400 if real_models else 40, confirm=authorize,
                        progress=print if real_models else lambda _: None)
                self.assertEqual(result["status"], "done", result)
                self.assertIn("goose-terminal-ok", result["result"])
                try:
                    until(lambda: self.read_report()["clicks"] == before + 1)
                except AssertionError:
                    print("Goose result:", result, "approvals:", approvals, "GTK:", self.read_report())
                    raise
                chain_seconds = time.monotonic()-chain_start
                if real_models:
                    print(json.dumps(dict(case="terminal-screen-verification", profile=settings.profile, seconds=chain_seconds, under_10_seconds=chain_seconds<10)))
                    if os.environ.get("FREEFALL_ASSERT_CPU_TARGET") == "1":
                        self.assertLess(chain_seconds, 10)
                    self.assertIn("terminal", approvals)
                    self.assertIn("session", approvals)
                    self.assertIn("screen", approvals)
                else:
                    self.assertEqual(approvals, ["terminal", "session", "screen"])
                    self.assertGreaterEqual(model.frames, 2)
                    self.assertEqual(len(model.goose_seen), 3)
                print("Gerçek Sway: yakalama + Türkçe yazı + Ctrl+A + tıklama; Goose/MCP: terminal → Freefall ekran → sonuç: OK")
            finally:
                for server in (tcp, model):
                    server.shutdown()
                    server.server_close()


if __name__ == "__main__":
    unittest.main()
