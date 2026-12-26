"""Sway backend for Freefall. Coordinates refer to the exact captured output.

No shell strings, clipboard, root privileges or persistent held keys.
"""
import asyncio
import io
import json
import os
import shutil
import time


class DesktopError(RuntimeError):
    pass


async def command(*argv, timeout=5):
    proc = await asyncio.create_subprocess_exec(*map(str, argv), stdin=asyncio.subprocess.DEVNULL,
                                              stdout=asyncio.subprocess.PIPE,
                                              stderr=asyncio.subprocess.PIPE)
    try:
        out, err = await asyncio.wait_for(proc.communicate(), timeout)
    finally:
        if proc.returncode is None:
            proc.kill()
            await proc.wait()
    if proc.returncode:
        raise DesktopError(f"{argv[0]} başarısız ({proc.returncode}).")
    return out


# Konuklar: Looking Glass + virtio-mouse (göreli). ivme KAPALI ölçümü: 1.3275 konuk-px/birim, 1536x960.
GUESTS = {"windows": dict(w=1536, h=960, gain=1.3275)}


class SwayDesktop:
    def __init__(self, output="", max_edge=1280):
        self.output = output
        self.max_edge = max_edge

    @staticmethod
    async def doctor():
        missing = [exe for exe in ("swaymsg", "grim", "wtype") if not shutil.which(exe)]
        if missing:
            raise DesktopError("Eksik ekran araçları: " + ", ".join(missing))
        if not os.environ.get("SWAYSOCK") or not os.environ.get("WAYLAND_DISPLAY"):
            raise DesktopError("Freefall, laptopun Sway oturumunda çalıştırılmalı.")
        await command("swaymsg", "-r", "-t", "get_version")

    async def output_info(self):
        outputs = json.loads(await command("swaymsg", "-r", "-t", "get_outputs"))
        active = [o for o in outputs if o.get("active")]
        if self.output:
            chosen = [o for o in active if o["name"] == self.output]
        else:
            workspaces = json.loads(await command("swaymsg", "-r", "-t", "get_workspaces"))
            focused = next((w.get("output") for w in workspaces if w.get("focused")), None)
            chosen = [o for o in active if o["name"] == focused]
            if not chosen and len(active) == 1:
                chosen = active
        if len(chosen) != 1:
            raise DesktopError("Yakalanacak ekran belirlenemedi.")
        return chosen[0]

    async def capture(self):
        from PIL import Image
        from freefall.types import Frame

        info = await self.output_info()
        raw = await command("grim", "-o", info["name"], "-t", "png", "-", timeout=8)
        with Image.open(io.BytesIO(raw)) as original:
            image = original.convert("RGB")
        image.thumbnail((self.max_edge, self.max_edge))
        jpg = io.BytesIO()
        image.save(jpg, "JPEG", quality=75)
        geometry = (info["name"], dict(info["rect"]), info.get("scale", 1), info.get("transform", "normal"))
        return Frame(jpg.getvalue(), image.width, image.height, time.monotonic(),
                     label=info["name"], meta={"geometry": geometry})

    async def guest_spec(self):
        workspaces = json.loads(await command("swaymsg", "-r", "-t", "get_workspaces"))
        name = next((w.get("name") for w in workspaces if w.get("focused")), "")
        return GUESTS.get(name)

    async def check_geometry(self, frame):
        info = await self.output_info()
        current = (info["name"], dict(info["rect"]), info.get("scale", 1), info.get("transform", "normal"))
        # A layout/scale/workspace change requires a fresh observation.
        if current != frame.meta["geometry"]:
            raise DesktopError("Ekran düzeni değişti; yeni görüntü gerekli.")

    async def release(self):
        # Virtual devices release their state when each protocol connection closes.
        pass

    async def focus(self):
        tree = json.loads(await command("swaymsg", "-r", "-t", "get_tree"))

        def find(node):
            if node.get("focused") and (node.get("app_id") or node.get("window")):
                return {k: node.get(k) for k in ("id", "app_id", "pid", "name", "window_properties")}
            for child in node.get("nodes", []) + node.get("floating_nodes", []):
                if found := find(child):
                    return found
            return None

        return find(tree)

    async def execute(self, cmd, frame):
        await self.check_geometry(frame)
        v, a = cmd.verb, cmd.args
        if v in {"move", "click", "double", "drag", "scroll"}:
            from freefall_pointer import execute
            guest = await self.guest_spec()
            if guest:
                from types import SimpleNamespace
                cmd = SimpleNamespace(verb=cmd.verb, args=cmd.args, guest=guest)
            await asyncio.to_thread(execute, cmd, frame)
            return
        if v in {"type", "press"}:
            workspaces = json.loads(await command("swaymsg", "-r", "-t", "get_workspaces"))
            focused = next((w.get("output") for w in workspaces if w.get("focused")), None)
            if focused != frame.label:
                raise DesktopError("Klavye odağı yakalanan ekranın dışında; önce hedef ekrana odaklanın.")
        if v == "type" and await self.guest_spec():
            from freefall_keyboard import press
            await asyncio.to_thread(press, [], a["text"])
        elif v == "type":
            await command("wtype", "-s", "100", "--", a["text"], timeout=10)
        elif v == "press":
            from freefall_keyboard import press
            await asyncio.to_thread(press, a["keys"])
        elif v == "open":
            import home_tools
            target = a["text"].strip()
            apps = {"brave": "brave", "browser": "brave", "tarayıcı": "brave",
                    "alacritty": "alacritty", "terminal": "alacritty"}
            name, args = ("uygulama_ac", {"uygulama": apps[target.lower()]}) if target.lower() in apps else (
                "site_ac", {"adres": target})
            result = await asyncio.to_thread(home_tools.run_tool, name, args)
            if not result["ok"]:
                raise DesktopError(result["message"])
        elif v == "wait":
            await asyncio.sleep(min(2, max(0, a["ms"] / 1000)))
        elif v != "move":
            raise DesktopError("Bu ekran komutu desteklenmiyor.")
