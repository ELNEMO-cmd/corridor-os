#!/usr/bin/env python3
"""Exercise the real Home approval dialog on an isolated GTK4/Sway desktop.

Run as the laptop's desktop user. The user desktop is never captured or used.
"""
import json
import os
from pathlib import Path
import signal
import subprocess
import sys
import tempfile
import time


def child(mode):
    import gi
    gi.require_version("Gtk", "4.0")
    from gi.repository import Gtk, GLib
    fixture = mode == "--fixture"
    app = Gtk.Application(application_id="org.corridor.Fixture" if fixture else "org.corridor.Home")
    report = Path(os.environ["TEST_REPORT"])

    def activate(app):
        win = Gtk.ApplicationWindow(application=app, title="Fixture" if fixture else "Home")
        win.set_default_size(600, 350)
        if fixture:
            box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL,spacing=16,
                          halign=Gtk.Align.CENTER,valign=Gtk.Align.CENTER)
            box.append(Gtk.Label(label="Yerel görsel asistan testi"))
            large = os.environ.get("FREEFALL_TEST_LARGE_BUTTON") == "1"
            button = Gtk.Button(label="Yalıtılmış ekran testi" if large else "Test düğmesi",
                                width_request=260,height_request=70)
            clicks = [0]
            def clicked(*_):
                clicks[0] += 1
                button.set_label("Test tamamlandı · " + str(clicks[0]))
                report.with_suffix(".click.json").write_text(json.dumps(dict(clicked=True,count=clicks[0])))
            button.connect("clicked", clicked)
            if large:
                win.set_child(button)
            else:
                box.append(button)
                win.set_child(box)
        else:
            win.set_child(Gtk.Label(label="Yalıtılmış onay testi"))
        win.present()
        if fixture:
            return

        def show():
            import threading
            lib = Path(os.environ.get("FREEFALL_TEST_LIB", str(Path(__file__).parent / "mkosi.extra/usr/lib/corridor")))
            if not lib.is_dir():
                lib = Path(__file__).parent / "home-lib"
            sys.path.insert(0,str(lib))
            import home_freefall
            original_popen = home_freefall.subprocess.Popen
            debug_log = report.with_suffix(".helper.log").open("w")
            def debug_popen(*args, **kwargs):
                kwargs["stderr"] = debug_log
                return original_popen(*args, **kwargs)
            home_freefall.subprocess.Popen = debug_popen
            def wait():
                allowed = home_freefall.confirm_dialog("terminal", dict(argv=["/usr/bin/printf","synthetic-test"],
                                                      cwd="/tmp",timeout=30), threading.Event())
                report.write_text(json.dumps(dict(choice=1 if allowed else 0)))
                GLib.idle_add(app.quit)
            threading.Thread(target=wait,daemon=True).start()
            return False

        GLib.timeout_add(700, show)

    app.connect("activate", activate)
    app.run([])


def main():
    if len(sys.argv) > 1:
        return child(sys.argv[1])
    runtime_base = Path(os.environ["XDG_RUNTIME_DIR"])
    with tempfile.TemporaryDirectory(prefix="freefall-gtk4-", dir=runtime_base) as work:
        root = Path(work)
        env = dict(os.environ, XDG_RUNTIME_DIR=work, SWAYSOCK=str(root / "sway.sock"), WLR_BACKENDS="headless",
                   WLR_RENDERER="pixman", WLR_LIBINPUT_NO_DEVICES="1", WLR_HEADLESS_OUTPUTS="1",
                   TEST_REPORT=str(root/"result.json"), GIO_USE_VFS="local", GTK_USE_PORTAL="0", NO_AT_BRIDGE="1")
        for key in ("DISPLAY", "WAYLAND_DISPLAY", "LD_PRELOAD", "WLR_DRM_DEVICES"):
            env.pop(key, None)
        cfg = root / "bus.conf"
        cfg.write_text('<busconfig><type>session</type><listen>unix:tmpdir='+work+
                       '</listen><policy context="default"><allow send_destination="*"/><allow own="*"/>'
                       '<allow eavesdrop="true"/></policy></busconfig>')
        bus = subprocess.check_output(["dbus-daemon", "--config-file="+str(cfg), "--fork", "--print-address", "--print-pid"],
                                      env=env, text=True).splitlines()
        env["DBUS_SESSION_BUS_ADDRESS"] = bus[0]
        config = root/"sway.conf"
        config.write_text('output HEADLESS-1 resolution 1000x700\nseat seat0 fallback true\ndefault_border none\nworkspace 1\n'
                          'assign [app_id="^org[.]corridor[.]Home$"] workspace ultra\n'
                          'no_focus [app_id="^org[.]corridor[.]Home$"]\n')
        processes = []
        with (root/"log").open("w") as log:
            try:
                processes.append(subprocess.Popen(["sway", "-c", str(config)], env=env, stdout=log, stderr=log))
                end = time.monotonic()+8
                while not (root/"sway.sock").exists() and time.monotonic()<end:
                    time.sleep(.05)
                env["WAYLAND_DISPLAY"] = next(p.name for p in root.glob("wayland-*") if not p.name.endswith(".lock"))
                # A headless seat has no physical keyboard. Keep an idle
                # virtual one connected for GTK's normal dialog focus path.
                processes.append(subprocess.Popen(["wtype","-s","20000","-k","space"],env=env,stdout=log,stderr=log))
                processes.append(subprocess.Popen([sys.executable,"-B",__file__,"--fixture"],env=env,stdout=log,stderr=log))
                time.sleep(.5)
                processes.append(subprocess.Popen([sys.executable,"-B",__file__,"--gui"],env=env,stdout=log,stderr=log))
                end=time.monotonic()+10
                focused_dialog = False
                answered = False
                seen = []
                while not (root/"result.json").exists() and time.monotonic()<end:
                    tree=json.loads(subprocess.check_output(["swaymsg","-r","-t","get_tree"],env=env))

                    def inspect(node, workspace=None):
                        if node.get("type")=="workspace":workspace=node["name"]
                        if node.get("pid"):
                            value = dict(app=node.get("app_id"),title=node.get("name"),workspace=workspace,focused=node.get("focused"))
                            if value not in seen:seen.append(value)
                        if node.get("focused") and node.get("pid"):
                            return workspace=="1" and node.get("app_id")!="org.corridor.Fixture"
                        return any(inspect(n,workspace) for n in node.get("nodes",[])+node.get("floating_nodes",[]))

                    focused_dialog |= inspect(tree)
                    if focused_dialog and not answered:
                        lib = Path(os.environ.get("FREEFALL_TEST_LIB", str(Path(__file__).parent / "mkosi.extra/usr/lib/corridor")))
                        if not lib.is_dir():lib = Path(__file__).parent / "home-lib"
                        sys.path.insert(0,str(lib))
                        from freefall_keyboard import press
                        before = dict(os.environ)
                        try:
                            os.environ.update(env)
                            press(["tab"])
                            press(["return"])
                        finally:
                            os.environ.clear(); os.environ.update(before)
                        answered = True
                    time.sleep(.05)
                if not (root/"result.json").exists():
                    print("Focused windows:", seen)
                    if (root/"result.helper.log").exists():print((root/"result.helper.log").read_text())
                data=json.loads((root/"result.json").read_text())
                assert data["choice"]==1,data
                assert focused_dialog,seen
                # The actual laptop Python/Pillow/Wayland build also has to
                # capture and click, not just construct an approval window.
                lib = Path(os.environ.get("FREEFALL_TEST_LIB", str(Path(__file__).parent / "mkosi.extra/usr/lib/corridor")))
                if not lib.is_dir():lib = Path(__file__).parent / "home-lib"
                sys.path.insert(0,str(lib))
                import home_freefall
                before=dict(os.environ)
                try:
                    os.environ.update(env)
                    binary=home_freefall.native_binary()
                    env["PATH"]=str(Path(binary).parent)+":"+env["PATH"]
                    request=dict(op="act",text="click 500 350",settings=dict(cwd=work,execute=True,terminal=False))
                    real_models = os.environ.get("FREEFALL_REAL_MODELS") == "1"
                    observe = real_models and os.environ.get("FREEFALL_TEST_OBSERVE") == "1"
                    approvals=[]
                    if real_models:
                        from dataclasses import asdict
                        import home_assistant
                        settings=home_assistant.configuration().freefall
                        assert settings.profile=="qwen3-vl",settings.profile
                        target = "Yalıtılmış ekran testi" if os.environ.get("FREEFALL_TEST_LARGE_BUTTON")=="1" else "Test düğmesi"
                        request=dict(op="ask",text=target+" düğmesine bir kez tıkla ve sonucu yeni ekrandan doğrula.",settings=dict(asdict(settings),execute=True,terminal=False,screen_mode="act",max_turns=8,timeout=120,cwd=work))
                        if observe:
                            request["text"]="Ekranda hangi düğme var? Yalnız oku; hiçbir ekran işlemi yapma."
                            request["settings"]["screen_mode"]="observe"
                    with subprocess.Popen([binary,"worker"],stdin=subprocess.PIPE,stdout=subprocess.PIPE,env=env) as proc:
                        proc.stdin.write((json.dumps(request)+"\n").encode());proc.stdin.flush()
                        while line:=proc.stdout.readline():
                            event=json.loads(line)
                            if event["event"]=="confirm":
                                approvals.append(event["kind"])
                                proc.stdin.write((json.dumps(dict(op="approve",id=event["id"],approve=True))+"\n").encode());proc.stdin.flush()
                            if event["event"]=="result":
                                assert event["status"]=="done",event
                                if observe:assert event["steps"]==0,event
                                if real_models:print("Local visual model result:",event["message"])
                                break
                        proc.wait(timeout=3)
                finally:
                    os.environ.clear();os.environ.update(before)
                if observe:
                    assert not (root/"result.click.json").exists()
                    assert approvals==["session"],approvals
                    print("Local vision observation: zero input actions, real screenshot answer: OK")
                else:
                    end=time.monotonic()+2
                    while not (root/"result.click.json").exists() and time.monotonic()<end:time.sleep(.02)
                    click_result=json.loads((root/"result.click.json").read_text())
                    assert click_result["clicked"] is True and click_result["count"]==1,click_result
                    if real_models:assert approvals==["session","screen"],approvals
                print("GTK4 approval: visible on active workspace, choice=allow, callback completed: OK")
                if not observe:print("Laptop Sway: actual capture and virtual-pointer click: OK")
                if real_models and not observe:print("Laptop → SSH tunnel → local Qwen3-VL → Rust → GTK4 click and fresh-image verification: OK")
            except Exception:
                print((root/"log").read_text()[-2000:])
                raise
            finally:
                for proc in reversed(processes):
                    if proc.poll() is None:proc.terminate()
                    proc.wait(timeout=3)
                os.kill(int(bus[1]),signal.SIGTERM)


if __name__ == "__main__":
    main()
