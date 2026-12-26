#!/usr/bin/env python3
"""Corridor masaüstü genel bakışı."""
import argparse
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, replace
from pathlib import Path
import time
import subprocess
import os
import re
from math import ceil, isqrt, hypot, pi
from core import Window, Desktop, State


class Demo:
    CoreError = ValueError

    def __init__(self):
        self.state = State((), "1")
        for n, mode, apps in [
            (1, "yan", [("firefox", "Research"), ("Alacritty", "Terminal")]),
            (2, "sekme", [("org.gnome.Nautilus", "Documents"), ("code", "Project"),
                          ("org.gnome.TextEditor", "Notes")]),
            (3, "alt", [("spotify", "Music"), ("org.gnome.Calendar", "Calendar")])]:
            self.put(n, [Window(n*10+i, app, title, (0, 0, 1, 1), i == 0, False, False)
                         for i, (app, title) in enumerate(apps)], mode)

    def read_state(self):
        return self.state

    @staticmethod
    def free_number(state):
        used = {d.number for d in state.desktops}
        return next(n for n in range(1, len(used)+2) if n not in used)

    def windows(self, n):
        return next((list(d.windows) for d in self.state.desktops if d.number == n), [])

    def put(self, n, wins, mode=None):
        items = {d.number: d for d in self.state.desktops}
        mode = mode or (items[n].mode if n in items else "yan")
        count = len(wins)
        cols = {"yan": count, "izgara": isqrt(max(0, count-1)) + 1}.get(mode, 1)
        result = []
        for i, w in enumerate(wins):
            rows = (count + cols - 1) // cols
            rect = (i % cols / cols, i // cols / rows, 1/cols, 1/rows)
            result.append(replace(w, rect=(0, 0, 1, 1) if mode == "sekme" else rect,
                                  focused=i == 0))
        items[n] = Desktop(n, mode, tuple(result), str(n) == self.state.focused)
        self.state = State(tuple(items[k] for k in sorted(items)), self.state.focused)

    def move_window(self, wid, src, dest):
        wins = self.windows(src)
        win = next(w for w in wins if w.id == wid)
        wins.remove(win)
        self.put(src, wins)
        self.put(dest, self.windows(dest) + [win])

    def close_window(self, wid, n):
        self.put(n, [w for w in self.windows(n) if w.id != wid])

    def set_mode(self, n, mode):
        self.put(n, self.windows(n), mode)

    def go(self, n):
        self.put(n, self.windows(n))
        self.state = State(tuple(replace(d, focused=d.number == n)
                                 for d in self.state.desktops), str(n))

    def focus_window(self, wid, n):
        self.go(n)
        self.state = replace(self.state, desktops=tuple(
            replace(d, windows=tuple(replace(w, focused=w.id == wid) for w in d.windows))
            if d.number == n else d for d in self.state.desktops))


TEXT = dict(desktop="Desktop {}", new="New desktop", error="Action unavailable",
            arrange="Arrange", empty="No windows")
ACCENT = (0.25, .92, .85, 1)
WHITE = (1, 1, 1, 1)


def fit(box, ratio):
    x, y, w, h = box
    a = min(w, h*ratio)
    b = a/ratio
    return x+(w-a)/2, y+(h-b)/2, a, b


def spread(ratios, width, height):
    def layout(cols):
        rows = ceil(len(ratios)/cols)
        cw, ch = width/cols, height/rows
        for i, ratio in enumerate(ratios):
            row, col = divmod(i, cols)
            offset = (cols-min(cols, len(ratios)-row*cols))/2
            yield fit(((offset+col)*cw+16, row*ch+14, cw-32, ch-62), ratio)
    return max((list(layout(c)) for c in range(1, len(ratios)+1)),
               key=lambda boxes: sum(w*h for x,y,w,h in boxes), default=[])


def selection(boxes, current, key):
    dx, dy = dict(Left=(-1,0), Right=(1,0), Up=(0,-1), Down=(0,1))[key]
    centers = {i:(x+w/2,y+h/2) for i,(x,y,w,h) in boxes.items()}
    if current not in centers:
        return next(iter(boxes), None)
    a,b = centers[current]
    return min(((hypot(x-a,y-b)+abs((x-a)*dy-(y-b)*dx), i)
                for i,(x,y) in centers.items() if (x-a)*dx+(y-b)*dy > 1),
               default=(0,current))[1]


def drop_action(source, target, free):
    if source and target is not None:
        dest = target or free
        if source[0] != dest:
            return ("move_window", source[1], source[0], dest)


def capture(token):
    try:
        data = subprocess.check_output(["grim","-T",token,"-s","0.4","-t","ppm","-"],
                                       timeout=1.5, stderr=subprocess.DEVNULL,
                                       env={k:v for k,v in os.environ.items() if k!="LD_PRELOAD"})
        header = re.match(rb"P6\s+(\d+)\s+(\d+)\s+255\s", data)
        if header:
            width, height = map(int, header.groups())
            pixels = data[header.end():]
            if width and height and len(pixels) == width*height*3:
                return GdkPixbuf.Pixbuf.new_from_bytes(GLib.Bytes.new(pixels),
                    GdkPixbuf.Colorspace.RGB, False, 8, width, height, width*3)
    except (OSError, subprocess.SubprocessError, GLib.Error):
        return None


def panel(cr, box, color, radius=10, stroke=0):
    x,y,w,h = box
    r = min(radius,w/2,h/2)
    cr.new_path()
    for i,(a,b) in enumerate(((x+w-r,y+r),(x+w-r,y+h-r),(x+r,y+h-r),(x+r,y+r))):
        cr.arc(a,b,r,(i-1)*pi/2,i*pi/2)
    cr.close_path()
    if color:
        cr.set_source_rgba(*color)
        if stroke:
            cr.set_line_width(stroke)
            cr.stroke()
        else:
            cr.fill()
    else:
        cr.clip()


def paint(cr, pix, box, cover=False, radius=8):
    x,y,w,h = box
    scale = (max if cover else min)(w/pix.get_width(), h/pix.get_height())
    cr.save()
    panel(cr, box, None, radius)
    cr.translate(x+(w-scale*pix.get_width())/2,y+(h-scale*pix.get_height())/2)
    cr.scale(scale,scale)
    Gdk.cairo_set_source_pixbuf(cr,pix,0,0)
    cr.paint()
    cr.restore()


def label(cr, value, x, y, width, size=14):
    layout = PangoCairo.create_layout(cr)
    layout.set_font_description(Pango.FontDescription(f"Sans Medium {size}px"))
    layout.set_single_paragraph_mode(True)
    layout.set_text(value,-1)
    layout.set_width(int(width*Pango.SCALE))
    layout.set_ellipsize(Pango.EllipsizeMode.END)
    layout.set_alignment(Pango.Alignment.CENTER)
    cr.move_to(x,y-layout.get_pixel_size()[1]/2)
    cr.set_source_rgba(*WHITE)
    PangoCairo.show_layout(cr,layout)


def hit(items, pos):
    a,b = pos
    return next((k for k,(x,y,w,h) in reversed(items.items()) if x<=a<x+w and y<=b<y+h),None)


class Overview:
    def __init__(self, app, core, demo):
        self.core, self.demo = core, demo
        self.pool = ThreadPoolExecutor(max_workers=1)
        self.win = Gtk.ApplicationWindow(application=app, decorated=False)
        if demo:
            self.win.add_css_class("preview")
            self.win.set_default_size(1440, 900)
        else:
            Layer.init_for_window(self.win)
            Layer.set_namespace(self.win, "corridor-overview")
            Layer.set_layer(self.win, Layer.Layer.OVERLAY)
            Layer.set_exclusive_zone(self.win, -1)
            for edge in (Layer.Edge.TOP, Layer.Edge.BOTTOM, Layer.Edge.LEFT, Layer.Edge.RIGHT):
                Layer.set_anchor(self.win, edge, True)
            self.win.connect("close-request", lambda *_: self.hide() or True)
        keys = Gtk.EventControllerKey()
        keys.set_propagation_phase(Gtk.PropagationPhase.CAPTURE)
        keys.connect("key-pressed", self.key)
        self.win.add_controller(keys)
        self.area = Gtk.DrawingArea()
        self.win.add_css_class("overview")
        self.area.set_draw_func(self.draw)
        self.win.set_child(self.area)
        motion = Gtk.EventControllerMotion()
        motion.connect("motion", self.motion)
        self.area.add_controller(motion)
        # GestureClick cancels itself once the pointer moves, so a drop would never arrive.
        click = Gtk.GestureDrag(button=1)
        click.connect("drag-begin", self.press)
        click.connect("drag-update", lambda g,x,y: self.motion(g,self.down[1]+x,self.down[2]+y) if self.down else None)
        click.connect("drag-end", lambda g,x,y: self.release(self.down[1]+x,self.down[2]+y) if self.down else None)
        self.area.add_controller(click)
        scroll = Gtk.EventControllerScroll.new(Gtk.EventControllerScrollFlags.VERTICAL |
                                               Gtk.EventControllerScrollFlags.DISCRETE)
        scroll.connect("scroll", lambda _,x,y: self.step(1 if y>0 else -1) or True)
        self.area.add_controller(scroll)
        self.wall = Gdk.pixbuf_get_from_texture(Gdk.Texture.new_from_filename(
            "/usr/share/corridor/wallpapers/atlas-earthset.jpg"))
        self.shots = ThreadPoolExecutor(3)
        self.pending = {}
        self.cache = {}
        self.symbols = {}
        self.state = State((),"")
        self.open = self.dirty = False
        self.loading = None
        self.timer = self.animation = self.error_until = 0
        self.current = self.selected = self.down = self.drag = None
        self.double, self.last = False, (None,0)
        self.pos = (-1,-1)
        self.strip, self.targets, self.boxes = {}, {}, {}
        self.icons = {}
        for info in Gio.AppInfo.get_all():
            icon = info.get_icon()
            if icon:
                for key in (info.get_id(), info.get_executable(), getattr(info, "get_startup_wm_class", lambda: None)()):
                    if key:
                        self.icons.setdefault(Path(key).name.casefold().removesuffix(".desktop"), icon)
        if demo:
            self.event("toggle")
        else:
            core.subscribe(lambda kind: GLib.idle_add(self.event,kind))

    def event(self, kind):
        if kind == "toggle":
            if self.open:
                return self.hide()
            self.open = True
            self.opening = object()
            # The focused desktop may have changed while hidden.
            self.state = State((), "")
            self.current = self.selected = None
            self.strip, self.targets, self.boxes = {}, {}, {}
            self.pos = (-1,-1)
            if not self.demo:
                Layer.set_keyboard_mode(self.win,Layer.KeyboardMode.EXCLUSIVE)
            self.win.present()
            self.animate()
            self.timer = GLib.timeout_add(1000,self.refresh_images)
        if self.open:
            self.refresh()

    def animate(self):
        if self.animation:
            self.area.remove_tick_callback(self.animation)
        start = time.monotonic()
        def frame(*args):
            t = min(1,(time.monotonic()-start)/.18)
            self.area.set_opacity(1-(1-t)**3 if self.open else (1-t)**2)
            if t < 1:
                return True
            self.animation = 0
            if not self.open:
                self.win.set_visible(False)
                if self.demo:
                    self.win.get_application().quit()
            return False
        frame()
        self.animation = self.area.add_tick_callback(frame)

    def hide(self):
        if not self.open:
            return
        self.open = False
        self.down = self.drag = None
        GLib.source_remove(self.timer)
        if self.loading is not None:
            self.loading.cancel()
            self.loading = None
        self.dirty = False
        for job in list(self.pending.values()):
            job.cancel()
        self.pending.clear()
        self.cache.clear()
        if not self.demo:
            Layer.set_keyboard_mode(self.win,Layer.KeyboardMode.NONE)
        self.animate()

    def refresh(self):
        if not self.open:
            return
        if self.loading is not None:
            self.dirty = True
            return
        self.loading = self.pool.submit(self.core.read_state)
        self.loading.add_done_callback(lambda f: GLib.idle_add(self.loaded,f))

    def loaded(self,f):
        if f is not self.loading:
            return
        self.loading = None
        try:
            self.state = f.result()
        except self.core.CoreError:
            self.error()
        numbers = [d.number for d in self.state.desktops]
        if self.current not in numbers:
            self.current = next((d.number for d in self.state.desktops if d.focused),
                                numbers[0] if numbers else None)
        wins = self.windows()
        if self.selected not in [w.id for w in wins]:
            self.selected = next((w.id for w in wins if w.focused), wins[0].id if wins else None)
        self.refresh_images(False)
        self.area.queue_draw()
        if self.dirty:
            self.dirty = False
            self.refresh()

    def windows(self):
        return next((d.windows for d in self.state.desktops if d.number == self.current),())

    def refresh_images(self, periodic=True):
        tokens = dict.fromkeys(w.preview for d in sorted(self.state.desktops,key=lambda d:d.number!=self.current)
                               for w in d.windows if w.preview)
        self.cache = {k:v for k,v in self.cache.items() if k in tokens}
        for token in tokens:
            if token not in self.pending and (periodic or token not in self.cache):
                job = self.pending[token] = self.shots.submit(capture,token)
                job.add_done_callback(lambda f,k=token: GLib.idle_add(self.received,k,f))
        if periodic and not self.state.desktops:
            self.refresh()
        if self.error_until:
            self.area.queue_draw()
        return self.open

    def received(self,k,f):
        if self.pending.get(k) is not f:
            return
        del self.pending[k]
        if not f.cancelled() and (image := f.result()):
            self.cache[k] = image
            self.area.queue_draw()

    def error(self):
        self.error_until = time.monotonic()+2
        self.area.queue_draw()

    def act(self,name,*args):
        opening = self.opening

        def complete(callback):
            if self.open and self.opening is opening:
                callback()

        def run():
            try:
                getattr(self.core,name)(*args)
            except self.core.CoreError:
                GLib.idle_add(complete, self.error)
            else:
                GLib.idle_add(complete, self.hide if name in ("go","focus_window") else self.refresh)
        self.pool.submit(run)

    def move(self,source,dest):
        action = drop_action(source,dest,self.core.free_number(self.state))
        if action:
            self.act(*action)

    def choose(self,n):
        self.current = n
        self.selected = next((w.id for w in self.windows()),None)
        self.area.queue_draw()

    def step(self,delta):
        nums = [d.number for d in self.state.desktops]
        if self.current in nums:
            self.choose(nums[(nums.index(self.current)+delta)%len(nums)])

    def key(self,_,val,code,mods):
        key = Gdk.keyval_name(val)
        if key == "Escape" or key == "Tab" and mods & Gdk.ModifierType.SUPER_MASK:
            self.hide()
        elif key in ("Left","Right") and mods & Gdk.ModifierType.CONTROL_MASK and mods & Gdk.ModifierType.ALT_MASK:
            self.step(1 if key=="Right" else -1)
        elif key in ("Left","Right","Up","Down"):
            self.selected = selection(self.boxes,self.selected,key)
            self.area.queue_draw()
        elif key in ("Return","KP_Enter") and self.current:
            if self.selected:
                self.act("focus_window",self.selected,self.current)
            else:
                self.act("go",self.current)
        elif self.selected and key and key in "123456789nN":
            self.move((self.current,self.selected),int(key) if key.isdigit() else 0)
        return True

    def motion(self,_,x,y):
        self.pos = x,y
        if self.down:
            target,a,b = self.down
            if target and target[0] in ("win","mini") and hypot(x-a,y-b)>7:
                self.drag = target[1:]
        self.area.queue_draw()

    def press(self,_,x,y):
        target, now = hit(self.targets,(x,y)), time.monotonic()
        self.double = target is not None and target == self.last[0] and now-self.last[1] < .4
        self.last = target, now
        self.down = target,x,y

    def release(self,x,y):
        self.motion(None,x,y)
        target,a,b = self.down
        drag = self.drag
        self.down = self.drag = None
        if drag:
            self.move(drag,hit(self.strip,(x,y)))
        elif hypot(x-a,y-b)>7:
            return
        elif not target:
            self.hide()
        else:
            kind,n,i = target
            if kind in ("mini","desk"):
                if not n or n == self.current or self.double:
                    self.act("go",n or self.core.free_number(self.state))
                else:
                    self.choose(n)
            elif kind == "mode":
                self.act("set_mode",n,i)
            else:
                self.act("close_window" if kind=="close" else "focus_window",i,n)

    def icon(self,cr,w,x,y,size):
        key = w.app_id.casefold()
        if key not in self.symbols:
            theme = Gtk.IconTheme.get_for_display(self.win.get_display())
            icon = self.icons.get(key) or Gio.ThemedIcon.new_with_default_fallbacks(w.app_id or "application-x-executable")
            file = theme.lookup_by_gicon(icon,64,2,Gtk.TextDirection.NONE,Gtk.IconLookupFlags(0)).get_file()
            self.symbols[key] = None
            if file and file.get_path():
                try:
                    self.symbols[key] = GdkPixbuf.Pixbuf.new_from_file_at_scale(file.get_path(),128,128,True)
                except GLib.Error:
                    try:
                        self.symbols[key] = Gdk.pixbuf_get_from_texture(Gdk.Texture.new_from_file(file))
                    except GLib.Error:
                        pass
        if self.symbols[key]:
            paint(cr,self.symbols[key],(x-size/2,y-size/2,size,size),radius=0)
        else:
            label(cr,w.title[:1],x-size/2,y,size,int(size*.65))

    def preview(self,cr,w,box,mini=False):
        x,y,a,b = box
        panel(cr,box,(.14,.17,.22,1),4 if mini else 12)
        if w.preview in self.cache:
            paint(cr,self.cache[w.preview],box,radius=4 if mini else 12)
        else:
            self.icon(cr,w,x+a/2,y+b/2,min(22 if mini else 70,a,b))
        panel(cr,box,(1,1,1,.25),4 if mini else 12,1)

    def draw(self,_,cr,W,H):
        self.strip, self.targets, self.boxes = {}, {}, {}
        paint(cr,self.wall,(0,0,W,H),True,0)
        panel(cr,(0,0,W,H),(.015,.025,.055,.69),0)
        desks = self.state.desktops + (Desktop(0,"",(),False),)
        pitch = min(190,(W-60)/len(desks))
        width = pitch-16
        height = width*H/W
        top = height+96
        for idx,d in enumerate(desks):
            n = d.number
            x = (W-pitch*len(desks))/2+idx*pitch+8
            box = x,30,width,height
            self.strip[n] = self.targets["desk",n,None] = (x-4,26,width+8,height+36)
            paint(cr,self.wall,box,True)
            panel(cr,box,(0,0,0,.32))
            if not n:
                label(cr,"+",x,30+height/2,width,34)
            for w in d.windows:
                a,b,c,e = w.rect
                small = x+a*width,30+b*height,min(c,1-a)*width,min(e,1-b)*height
                if min(small[2:])>1:
                    self.targets["mini",n,w.id] = small
                    self.preview(cr,w,small,True)
            active = n == self.current or self.drag and hit(self.strip,self.pos)==n
            panel(cr,box,ACCENT if active else (1,1,1,.32),9,3 if active else 1)
            label(cr,TEXT["desktop"].format(n) if n else TEXT["new"],x,50+height,width,13)

        wins = self.windows()
        def ratio(w):
            p = self.cache.get(w.preview)
            return p.get_width()/p.get_height() if p else max(.1,w.rect[2])*W/(max(.1,w.rect[3])*H)
        boxes = spread([ratio(w) for w in wins],W-112,H-top-82)
        if not wins:
            label(cr,TEXT["empty"],0,H/2,W,19)
        for w,(a,b,c,e) in zip(wins,boxes):
            x,y = a+56,b+top
            box = self.boxes[w.id] = x,y,c,e
            self.targets["win",self.current,w.id] = (x,y,c,e+36)
            self.preview(cr,w,box)
            close = x+c-24,y-8,32,32
            hover = hit({1:box,2:close},self.pos)
            if hover or w.id==self.selected:
                panel(cr,box,ACCENT if w.id==self.selected else WHITE,12,2)
            if hover and not self.drag:
                self.targets["close",self.current,w.id] = close
                panel(cr,close,(.11,.12,.15,1),16)
                label(cr,"×",close[0],y+7,32,22)
            length = min(max(110,c),W/4-40,34+len(w.title)*9)
            left = x+(c-length)/2
            self.icon(cr,w,left+12,y+e+21,24)
            label(cr,w.title,left+30,y+e+21,length-30)
        if wins:
            label(cr,TEXT["arrange"],W/2-125,H-42,78)
            for i,mode in enumerate(("yan","alt","sekme","izgara")):
                x = W/2-38+i*42
                box = self.targets["mode",self.current,mode] = (x,H-60,36,36)
                panel(cr,box,(1,1,1,.23 if hit({1:box},self.pos) else .09))
                label(cr,("◫","⬒","▤","⊞")[i],x,H-42,36,20)
        if self.drag:
            for d in desks:
                for w in d.windows:
                    if w.id == self.drag[1]:
                        self.preview(cr,w,fit((*self.pos,140,96),ratio(w)))
        if self.error_until>time.monotonic():
            label(cr,TEXT["error"],0,H-15,W)
        else:
            self.error_until = 0


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--demo", action="store_true")
    demo = parser.parse_args().demo
    global Gtk, Gdk, Gio, GLib, Pango, Layer, GdkPixbuf, PangoCairo
    import gi
    gi.require_version("Gtk", "4.0")
    gi.require_version("Gdk", "4.0")
    if not demo:
        gi.require_version("Gtk4LayerShell", "1.0")
        from gi.repository import Gtk4LayerShell as Layer
        import core
    else:
        core = Demo()
    from gi.repository import Gtk, Gdk, Gio, GLib, Pango, GdkPixbuf, PangoCairo
    app = Gtk.Application(application_id="org.corridor.OverviewDemo" if demo else "org.corridor.Overview")
    def activate(app):
        if app.get_windows():
            return
        if not demo and not Layer.is_supported():
            raise SystemExit("Katman desteği yok. LD_PRELOAD=libgtk4-layer-shell.so.0 ile başlatın.")
        provider = Gtk.CssProvider()
        provider.load_from_path(str(Path(__file__).with_suffix(".css")))
        Gtk.StyleContext.add_provider_for_display(Gdk.Display.get_default(), provider,
                                                  Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION)
        app.overview = Overview(app, core, demo)
    app.connect("activate", activate)
    return app.run([])


if __name__ == "__main__":
    raise SystemExit(main())
