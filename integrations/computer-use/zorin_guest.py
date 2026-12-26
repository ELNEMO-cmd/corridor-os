#!/usr/bin/env python3
"""QGA-injected, one-shot Zorin adapter; runs only in an existing user session.
No shell, session creation, host focus, sound, or input retries. X11 fallback is
xdotool; GNOME Wayland uses Mutter RemoteDesktop/ScreenCast with video-only PipeWire.
"""
import base64
import collections
import fcntl
import json
import os
from pathlib import Path
import pwd
import re
import shutil
import struct
import subprocess
import sys
import tempfile
import time

MAX_PNG = 16 * 1024 * 1024
DEADLINE = None


def budget(seconds):
    remaining = seconds if DEADLINE is None else min(seconds, DEADLINE-time.monotonic())
    if remaining <= 0:
        raise TimeoutError('Guest exchange deadline')
    return remaining


def run(argv, timeout=5):
    return subprocess.run(argv, check=True, stdout=subprocess.PIPE,
                          stderr=subprocess.DEVNULL, timeout=budget(timeout)).stdout


def session():
    if os.geteuid() != 0:
        return
    # Select exactly one active local graphical session; ambiguity fails closed.
    candidates = []
    sessions = run(['loginctl', 'list-sessions', '--no-legend', '--no-pager']).decode().splitlines()
    for row in sessions:
        sid = row.split()[0]
        props = dict(line.split('=', 1) for line in run(['loginctl', 'show-session', sid,
            '-p', 'Active', '-p', 'Remote', '-p', 'Type', '-p', 'User', '-p', 'Leader']).decode().splitlines() if '=' in line)
        if props.get('Active') == 'yes' and props.get('Remote') == 'no' and props.get('Type') in ('x11', 'wayland'):
            props["Id"] = sid
            candidates.append(props)
    if len(candidates) != 1:
        raise RuntimeError('Exactly one active graphical session required')
    props = candidates[0]
    uid = int(props['User'])
    if uid == 0:
        raise RuntimeError('Refusing root desktop')
    user = pwd.getpwuid(uid)
    # Find this session's compositor/shell environment, never choose another user.
    envs = []
    for proc in Path('/proc').iterdir():
        if not proc.name.isdigit():
            continue
        try:
            if proc.stat().st_uid != uid:
                continue
            env = dict(v.split('=', 1) for v in (proc / 'environ').read_bytes().decode().split('\0') if '=' in v)
            if env.get('XDG_SESSION_ID') == props['Id'] and (env.get('DISPLAY') or env.get('WAYLAND_DISPLAY')):
                envs.append(env)
        except (OSError, UnicodeError):
            pass
    # Session ID may not be exported by GNOME. Prefer the selected leader's environment.
    try:
        leader_env = dict(v.split('=', 1) for v in Path('/proc', props['Leader'], 'environ').read_bytes().decode().split('\0') if '=' in v)
        if leader_env.get('DISPLAY') or leader_env.get('WAYLAND_DISPLAY'):
            envs.insert(0, leader_env)
    except (OSError, UnicodeError):
        pass
    if not envs:
        # GNOME 46+ (Zorin 18) runs the session as systemd --user services: no process
        # exports XDG_SESSION_ID, the leader is gdm-session-worker without DISPLAY and
        # gnome-shell itself (the compositor) has no WAYLAND_DISPLAY. The services it
        # starts do. The single active graphical session above belongs to `uid`, so if all
        # of that user's processes agree on ONE display pair it is unambiguous; any
        # disagreement (e.g. an ssh -X session) fails closed.
        shells = []
        for proc in Path('/proc').iterdir():
            if not proc.name.isdigit():
                continue
            try:
                if proc.stat().st_uid != uid:
                    continue
                env = dict(v.split('=', 1) for v in (proc / 'environ').read_bytes().decode().split('\0') if '=' in v)
                if env.get('WAYLAND_DISPLAY') or env.get('DISPLAY'):
                    shells.append(env)
            except (OSError, UnicodeError):
                pass
        waylands = {e['WAYLAND_DISPLAY'] for e in shells if e.get('WAYLAND_DISPLAY')}
        if len(waylands) == 1:
            # Wayland session: the Wayland socket must be unique. Mutter's own X11 helpers
            # use a private DISPLAY (:1), so take the Xwayland DISPLAY most of the session
            # services agree on, from a process that carries both.
            wayland = waylands.pop()
            both = [e for e in shells if e.get('WAYLAND_DISPLAY') == wayland and e.get('DISPLAY')]
            if both:
                common = collections.Counter(e['DISPLAY'] for e in both).most_common(1)[0][0]
                envs = [next(e for e in both if e['DISPLAY'] == common)]
            else:
                envs = [next(e for e in shells if e.get('WAYLAND_DISPLAY') == wayland)]
        elif not waylands and len({e['DISPLAY'] for e in shells}) == 1:
            envs = shells[:1]  # plain X11 session with one display
    if not envs:
        raise RuntimeError('Graphical environment unavailable')
    selected = envs[0]
    safe = {k: selected[k] for k in ('DISPLAY', 'WAYLAND_DISPLAY', 'XAUTHORITY', 'DBUS_SESSION_BUS_ADDRESS', 'XDG_SESSION_TYPE') if k in selected}
    safe.update(HOME=user.pw_dir, USER=user.pw_name, LOGNAME=user.pw_name,
                PATH='/usr/bin:/bin', XDG_RUNTIME_DIR='/run/user/' + str(uid),
                DBUS_SESSION_BUS_ADDRESS='unix:path=/run/user/' + str(uid) + '/bus')
    os.initgroups(user.pw_name, user.pw_gid)
    os.setgid(user.pw_gid)
    os.setuid(uid)
    os.environ.clear()
    os.environ.update(safe)
    os.chdir(user.pw_dir)



def stream_scale(size, position, screenshot):
    """Uniform physical->logical factor for one monitor at the origin, else refuse.

    GNOME fractional scaling (scale-monitor-framebuffer) captures 2880x1800 physical
    pixels while the RemoteDesktop stream of the same monitor is 1920x1200 logical.
    Only an identical x/y ratio of a single stream at (0,0) is mapped; anything else
    (multi-monitor offset, anamorphic mismatch) still refuses input.
    """
    if len(size) != 2 or not all(size) or tuple(position) != (0, 0):
        raise RuntimeError('HiDPI/multi-monitor mapping unsupported; refusing input')
    sx, sy = size[0] / screenshot[0], size[1] / screenshot[1]
    if abs(sx - sy) > 1e-3 or not 0.25 <= sx <= 1.0:
        raise RuntimeError('HiDPI/multi-monitor mapping unsupported; refusing input')
    return sx


class Mutter:
    """GNOME Wayland guest session; private API, never a portal or host input.

    RemoteDesktop input and ScreenCast video are one session. A video-only
    PipeWire consumer negotiates the stream before any absolute motion.
    """
    RD = 'org.gnome.Mutter.RemoteDesktop'
    SC = 'org.gnome.Mutter.ScreenCast'

    def __init__(self, request=None):
        self.request = request or {}
        self.bus = self.rd = self.stream = self.consumer = self.folder = None
        self.node = None
        self.subscription = None
        self.scale = 1.0  # screenshot (physical) pixels -> stream (logical) coordinates

    def __enter__(self): return self

    def __exit__(self, *args):
        if self.consumer:
            self.consumer.terminate()
            try: self.consumer.wait(2)
            except subprocess.TimeoutExpired: self.consumer.kill(); self.consumer.wait()
        if self.rd:
            try: self.call(self.RD, self.rd, self.RD+'.Session', 'Stop')
            except Exception: pass
        if self.subscription is not None:
            self.bus.signal_unsubscribe(self.subscription)
        if self.folder: self.folder.cleanup()

    def call(self, service, path, interface, method, signature=None, values=()):
        args = self.GLib.Variant(signature, values) if signature else None
        return self.bus.call_sync(service, path, interface, method, args, None,
            self.Gio.DBusCallFlags.NONE, max(1,int(budget(3)*1000)), None).unpack()

    def property(self, service, path, interface, name):
        return self.call(service, path, 'org.freedesktop.DBus.Properties', 'Get', '(ss)', (interface,name))[0]

    def start(self, pointer=False):
        if self.rd: return
        from gi.repository import Gio, GLib
        self.Gio, self.GLib = Gio, GLib
        self.bus = Gio.bus_get_sync(Gio.BusType.SESSION, None)
        self.rd = self.call(self.RD, '/org/gnome/Mutter/RemoteDesktop', self.RD, 'CreateSession')[0]
        if pointer:
            sid = self.property(self.RD, self.rd, self.RD+'.Session', 'SessionId')
            cast = self.call(self.SC, '/org/gnome/Mutter/ScreenCast', self.SC, 'CreateSession',
                '(a{sv})', ({'remote-desktop-session-id':GLib.Variant('s',sid)},))[0]
            self.stream = self.call(self.SC, cast, self.SC+'.Session', 'RecordMonitor',
                '(sa{sv})', ('', {'cursor-mode':GLib.Variant('u',0)}))[0]
            def added(connection, sender, path, interface, signal, parameters, user):
                self.node = parameters.unpack()[0]
            self.subscription = self.bus.signal_subscribe(self.SC, self.SC+'.Stream',
                'PipeWireStreamAdded', self.stream, None, Gio.DBusSignalFlags.NONE, added, None)
        self.call(self.RD, self.rd, self.RD+'.Session', 'Start')
        if not pointer: return
        deadline = time.monotonic()+budget(4)
        context = GLib.MainContext.default()
        while self.node is None and time.monotonic()<deadline:
            while context.pending(): context.iteration(False)
            time.sleep(.01)
        if self.node is None: raise TimeoutError('No PipeWire stream')
        self.folder = tempfile.TemporaryDirectory(prefix='corridor-mutter-')
        # Video only: no audio source, sink, sound/flash or interactive portal.
        self.consumer = subprocess.Popen(['gst-launch-1.0','-q','pipewiresrc',
            'path='+str(self.node),'do-timestamp=true','!', 'videoconvert','!',
            'pngenc','!', 'multifilesink','location='+self.folder.name+'/frame-%d.png',
            'max-files=2'], stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
        first = self.frame()  # absolute motion is unsafe before stream negotiation
        params = self.property(self.SC,self.stream,self.SC+'.Stream','Parameters')
        if self.request.get('width'):
            # Pointer coordinates live in the space of the frames the stream delivers
            # (measured live on Zorin 18 at 150 %: 'size' says 1920x1200 logical, frames and
            # motion are 2880x1800 physical). Use the negotiated frame, not the parameter.
            size = struct.unpack('>II', first[16:24]) if first[12:16] == b'IHDR' else ()
            self.scale = stream_scale(size, tuple(params.get('position') or (0, 0)),
                                      (self.request['width'], self.request['height']))

    def frame(self):
        deadline = time.monotonic()+budget(5)
        while time.monotonic()<deadline:
            if self.consumer.poll() is not None: raise RuntimeError('PipeWire consumer failed')
            # Numeric order: as strings, frame-9.png sorted after frame-10.png (stale frame).
            def index(path):
                try: return int(path.stem.rpartition('-')[2])
                except ValueError: return -1
            for path in sorted(Path(self.folder.name).glob('frame-*.png'),key=index,reverse=True):
                try:
                    if path.stat().st_size>MAX_PNG: raise ValueError('PNG limit')
                    data=path.read_bytes()
                    if data.endswith(b'IEND\xaeB`\x82'): return data
                except FileNotFoundError: pass
            time.sleep(.02)
        raise TimeoutError('No video frame')

    def event(self, method, signature, values):
        self.call(self.RD,self.rd,self.RD+'.Session',method,signature,values)

    def key(self, value, down):
        self.event('NotifyKeyboardKeysym','(ub)',(value,down))

    @staticmethod
    def keysym(name):
        names={'ctrl':0xffe3,'control':0xffe3,'alt':0xffe9,'shift':0xffe1,
            'Return':0xff0d,'Tab':0xff09,'Escape':0xff1b,'BackSpace':0xff08,
            'Delete':0xffff,'Insert':0xff63,'Home':0xff50,'End':0xff57,
            'Left':0xff51,'Up':0xff52,'Right':0xff53,'Down':0xff54,
            'Prior':0xff55,'Next':0xff56,'space':32}
        if name in names: return names[name]
        if re.fullmatch(r'F(?:[1-9]|1[0-6])',name): return 0xffbd+int(name[1:])
        if len(name)!=1: raise ValueError('Unknown keysym')
        code=ord(name)
        return code if code<256 else 0x1000000+code

    def xdo(self, argv):
        pointer=argv[0] not in ('type','key')
        self.start(pointer)
        if argv[0]=='type':
            for c in argv[-1].replace('\r\n','\n').replace('\r','\n'):
                key=self.keysym({'\n':'Return','\t':'Tab'}.get(c,c))
                try: self.key(key,True)
                finally: self.key(key,False)
            return
        if argv[0]=='key':
            keys=[self.keysym(k) for k in argv[-1].split('+')]
            pressed=[]
            try:
                for key in keys:
                    pressed.append(key); self.key(key,True)
            finally:
                for key in reversed(pressed): self.key(key,False)
            return
        args=list(argv)
        if args[0]=='mousemove':
            x,y=int(args[2]),int(args[3])
            # Screenshots are physical pixels; the stream is in logical (scaled) units.
            self.event('NotifyPointerMotionAbsolute','(sdd)',(self.stream,x*self.scale,y*self.scale))
            args=args[4:]
            if not args: return
        op=args.pop(0)
        count=1; delay=0
        while args and args[0].startswith('--'):
            option=args.pop(0); value=int(args.pop(0))
            if option=='--repeat': count=value
            elif option=='--delay': delay=value/1000
            else: raise ValueError('Unknown pointer option')
        button=int(args[0])
        if button in (4,5,6,7):
            axis=0 if button in (4,5) else 1
            self.event('NotifyPointerAxisDiscrete','(ui)',(axis,count*(-1 if button in (4,6) else 1)))
            return
        code={1:272,2:274,3:273}[button]
        for _ in range(count):
            if op in ('click','mousedown'):
                try: self.event('NotifyPointerButton','(ib)',(code,True))
                finally:
                    if op=='click': self.event('NotifyPointerButton','(ib)',(code,False))
            elif op=='mouseup': self.event('NotifyPointerButton','(ib)',(code,False))
            else: raise ValueError('Unknown pointer command')
            if delay: time.sleep(delay)


def screenshot():
    with tempfile.TemporaryDirectory(prefix='corridor-screen-') as folder:
        path = str(Path(folder) / 'screen.png')
        if os.environ.get('WAYLAND_DISPLAY') and shutil.which('grim'):
            try:
                run(['grim', '-t', 'png', path])
            except (subprocess.CalledProcessError, subprocess.TimeoutExpired):
                # Read-only fallback: GNOME does not implement grim's wlr protocol.
                with Mutter() as remote:
                    remote.start(pointer=True)
                    Path(path).write_bytes(remote.frame())
        elif not os.environ.get('WAYLAND_DISPLAY') and os.environ.get('DISPLAY'):
            # GDK X11 capture has no shutter sound, flash, or interactive portal.
            import gi
            gi.require_version('Gdk', '3.0')
            from gi.repository import Gdk
            root = Gdk.get_default_root_window()
            width, height = root.get_width(), root.get_height()
            if width > 4096 or height > 4096 or width * height > 8_000_000:
                raise ValueError('Screenshot dimensions')
            pixbuf = Gdk.pixbuf_get_from_window(root, 0, 0, width, height)
            if pixbuf is None:
                raise RuntimeError('X11 capture unavailable')
            pixbuf.savev(path, 'png', [], [])
        elif os.environ.get('WAYLAND_DISPLAY'):
            with Mutter() as remote:
                remote.start(pointer=True)
                Path(path).write_bytes(remote.frame())
        else:
            raise RuntimeError('Screenshot provider unavailable')
        if os.stat(path).st_size > MAX_PNG:
            raise ValueError('PNG limit')
        return dict(ok=True, png=base64.b64encode(Path(path).read_bytes()).decode())


def accessibility():
    import pyatspi
    return pyatspi


ACTIVE_CAP = 1500   # nodes of the active application (searched first)
TOTAL_CAP = 2500    # all applications together


def active_first(api, apps):
    """Applications ordered so the one owning the ACTIVE top-level window comes first.

    A single desktop-wide breadth-first walk of 400 nodes was exhausted by gnome-shell
    and background services on Zorin 18 and never reached the focused editor; desktop
    icons (gjs) then claimed STATE_FOCUSED. The active window decides what the user sees.
    """
    active, rest = [], []
    for app in apps:
        try:
            windows = [app[i] for i in range(min(app.childCount, 50))]
            is_active = any(w.getState().contains(api.STATE_ACTIVE) for w in windows)
        except Exception:
            is_active = False
        (active if is_active else rest).append(app)
    return active, rest


def nodes(api):
    desktop = api.Registry.getDesktop(0)
    yield desktop
    try:
        apps = [desktop[i] for i in range(desktop.childCount)]
    except Exception:
        apps = []
    active, rest = active_first(api, apps)
    total = 1
    for group, cap in ((active, ACTIVE_CAP), (rest, TOTAL_CAP)):
        for app in group:
            queue, count = [app], 0
            while queue and count < cap and total < TOTAL_CAP:
                node = queue.pop(0)
                count += 1
                total += 1
                yield node
                try:
                    if node.getRole() != api.ROLE_PASSWORD_TEXT:
                        room = max(0, min(cap - count, TOTAL_CAP - total) - len(queue))
                        queue.extend(node[i] for i in range(min(node.childCount, room)))
                except Exception:
                    pass


def is_password(node, api):
    return node.getRole() == api.ROLE_PASSWORD_TEXT


def rect(node, api):
    r = node.queryComponent().getExtents(api.DESKTOP_COORDS)
    return r.x, r.y, r.width, r.height


def identity(node):
    # Prefer the D-Bus object path when GI exposes it; toolkit accessible IDs
    # are an alternative. A structural child index is not a stable control ID.
    token = getattr(node, 'path', None) or node.get_accessible_id()
    if not token:
        raise RuntimeError('Stable AT-SPI identity unavailable')
    return str(node.get_process_id()) + ':' + str(token)


def observe(req):
    api = accessibility()
    target = None
    focused = None
    for node in nodes(api):
        try:
            # First focused node wins (active application is walked first), the same
            # rule as input_action(); background desktop icons also claim FOCUSED.
            if focused is None and node.getState().contains(api.STATE_FOCUSED):
                focused = node
            if 'x' in req and 'y' in req and screen_coordinates():
                x, y, w, h = rect(node, api)
                if x <= req['x'] < x+w and y <= req['y'] < y+h:
                    target = node
        except Exception:
            pass
    if focused is None:
        return dict(ok=False)
    secret = is_password(focused, api)
    text = None
    start = end = None
    if not secret:
        try:
            t = focused.queryText()
            text = t.getText(0, min(t.characterCount, 65536))
            if t.getNSelections() == 1:
                start, end = t.getSelection(0)
            else:
                start = end = t.caretOffset
            # AT-SPI reports -1 when there is no caret/selection; never slice from the end.
            start, end = max(0, start), max(0, end)
            # Shared verifier uses UTF-16 offsets; AT-SPI offsets count scalars.
            start = len(text[:start].encode('utf-16-le')) // 2
            end = len(text[:end].encode('utf-16-le')) // 2
        except Exception:
            pass
    return dict(ok=True, runtime_id=identity(focused), value=None, text=text,
        selection_start=start, selection_end=end, focused=target is not None and identity(target)==identity(focused),
        target_id=identity(target) if target is not None else None, is_password=secret)


def tree(req):
    api = accessibility()
    elements = []
    # On Wayland AT-SPI extents are window-relative logical units: names and roles are still
    # useful for discovery, but no point may be exported as clickable (MCP invoke would
    # click an unrelated screenshot position, e.g. near the top-left corner).
    points = screen_coordinates()
    for node in nodes(api):
        try:
            if is_password(node, api):
                continue
            item = dict(name=node.name, type=node.getRoleName())
            if points:
                x, y, w, h = rect(node, api)
                if w <= 0 or h <= 0:
                    continue
                item.update(cx=x+w//2, cy=y+h//2, w=w, h=h)
            elements.append(item)
        except Exception:
            pass
    if req['op'] == 'find':
        label = req.get('label', '').casefold()
        matches = [e for e in elements if e['name'].casefold() == label]
        # Exact only for ONE match with a real screen point (same rule as Windows).
        return dict(ok=True, exact=points and len(matches) == 1, matches=matches[:5])
    return dict(ok=True, elements=elements)


def physical(args):
    if os.environ.get('XDG_SESSION_TYPE') == 'wayland' or os.environ.get('WAYLAND_DISPLAY'):
        raise RuntimeError('Physical input unavailable on Wayland; refusing XWayland fallback')
    return run(['xdotool'] + args)


def screen_coordinates():
    """AT-SPI extents are global screen positions only on X11.

    Live Zorin 18 (GNOME Wayland, GTK4): every widget reports (0, 0, w, h) because
    Wayland clients do not know their screen position, and extents are logical while
    screenshots are physical. Point hit-testing there would match unrelated controls
    near the origin (e.g. another window's Close button).
    """
    return not (os.environ.get('WAYLAND_DISPLAY') or os.environ.get('XDG_SESSION_TYPE') == 'wayland')


def activate(x, y):
    if not screen_coordinates():
        return False  # physical pointer via Mutter, verified on screen
    try:
        api = accessibility()
    except ImportError:
        return False
    candidate = None
    for node in nodes(api):
        try:
            if is_password(node, api):
                continue
            a, b, w, h = rect(node, api)
            if a <= x < a+w and b <= y < b+h:
                action = node.queryAction()
                if action.nActions:
                    candidate = action
        except Exception:
            pass
    if candidate is None:
        return False
    # A throwing/failed semantic action is never followed by a physical retry.
    if not candidate.doAction(0):
        raise RuntimeError('Semantic action failed')
    return True


def input_action(req, inject=None):
    send = inject or physical
    cmd = req['cmd']
    op, _, rest = cmd.partition(' ')
    if op == 'text':
        if not 0 < len(rest) <= 2000:
            raise ValueError('Text limit')
        try:
            api = accessibility()
        except ImportError:
            api = None
        focused = None
        if api:
            for node in nodes(api):
                try:
                    if node.getState().contains(api.STATE_FOCUSED):
                        focused = node
                        break
                except Exception:
                    pass
        if focused is not None and is_password(focused, api):
            # Same policy as Windows inp.ps1: never type into a password field.
            raise RuntimeError('Password field refused')
        if focused is not None:
            try:
                editable = focused.queryEditableText()
                t = focused.queryText()
            except NotImplementedError:
                editable = None
            if editable is not None:
                selections = t.getNSelections()
                if selections == 0:
                    caret = t.caretOffset
                    if 0 <= caret <= t.characterCount:
                        # AT-SPI expects the length in UTF-8 bytes.
                        if not editable.insertText(caret, rest, len(rest.encode('utf-8'))):
                            raise RuntimeError('Semantic text refused')
                        return
                elif selections == 1:
                    a, b = t.getSelection(0)
                    if a == 0 and b == t.characterCount:
                        if not editable.setTextContents(rest):
                            raise RuntimeError('Semantic text refused')
                        return
                raise RuntimeError('Unsupported selection/caret state')
        if not rest.isascii() and (os.environ.get('WAYLAND_DISPLAY') or os.environ.get('XDG_SESSION_TYPE') == 'wayland'):
            # Mutter keysym injection silently drops characters missing from the active
            # layout (live Zorin 18 test: "İıŞşĞğ" vanished, "Ü" became "u"). Corrupted
            # text is worse than no text: require the AT-SPI semantic path for Unicode.
            raise RuntimeError('Unicode text needs AT-SPI EditableText; refusing lossy keysym typing')
        send(['type', '--clearmodifiers', '--', rest])
    elif op == 'keys':
        keys = req['keys']
        if not isinstance(keys, list) or not 1 <= len(keys) <= 5 or any(not re.fullmatch(r'[A-Za-z0-9_]{1,20}', k) for k in keys):
            raise ValueError('Key limit')
        mapping = {'ctrl':'ctrl', 'control':'ctrl', 'return':'Return', 'enter':'Return', 'escape':'Escape', 'esc':'Escape', 'backspace':'BackSpace', 'delete':'Delete', 'tab':'Tab', 'home':'Home', 'end':'End', 'left':'Left', 'right':'Right', 'up':'Up', 'down':'Down', 'pageup':'Prior', 'pagedown':'Next', 'space':'space'}
        chord = '+'.join(mapping.get(k.lower(), k.upper() if re.fullmatch(r'f(?:[1-9]|1[0-6])', k.lower()) else k) for k in keys)
        send(['key', '--clearmodifiers', chord])
    elif op in ('click', 'dclick', 'pointer'):
        parts = rest.split()
        x, y = map(int, parts[:2])
        button, count = (parts[2], int(parts[3])) if op == 'pointer' else ('left', 2 if op=='dclick' else 1)
        if count == 1 and button == 'left' and activate(x, y):
            return
        send(['mousemove', '--sync', str(x), str(y), 'click', '--repeat', str(count), '--delay', '80', str({'left':1,'middle':2,'right':3}[button])])
    elif op == 'scroll':
        x, y, dx, dy = map(int, rest.split())
        send(['mousemove', '--sync', str(x), str(y)])
        for delta, positive, negative in ((dy, 5, 4), (dx, 7, 6)):
            if abs(delta) > 1200:
                raise ValueError('Scroll limit')
            if delta:
                send(['click', '--repeat', str(max(1, (abs(delta)+119)//120)), str(positive if delta>0 else negative)])
    elif op == 'drag':
        x1, y1, x2, y2 = map(int, rest.split())
        send(['mousemove', '--sync', str(x1), str(y1)])
        try:
            send(['mousedown', '1'])
            for i in range(1, 21):
                send(['mousemove', '--sync', str(x1+(x2-x1)*i//20), str(y1+(y2-y1)*i//20)])
                time.sleep(.01)
        finally:
            send(['mouseup', '1'])
    else:
        raise ValueError('Unknown input')


def handle(req):
    op = req['op']
    if op == 'screenshot':
        return screenshot()
    if op in ('dump', 'find'):
        return tree(req)
    if op == 'observe':
        return observe(req)
    if op != 'input' or not re.fullmatch(r'[A-Za-z0-9-]{1,80}', req.get('id', '')):
        raise ValueError('Invalid request')
    # Durable exclusive claim: a lost QGA ACK or host restart cannot replay input.
    root = Path(os.environ['XDG_RUNTIME_DIR']) / 'corridor-input'
    root.mkdir(mode=0o700, exist_ok=True)
    # Serialize pruning so a second cleaner cannot unlink a replacement claim.
    directory = os.open(root, os.O_RDONLY | os.O_DIRECTORY)
    try:
        fcntl.flock(directory, fcntl.LOCK_EX)
        cutoff = time.time() - 86400
        with os.scandir(root) as entries:
            for entry in entries:
                if (re.fullmatch(r'[A-Za-z0-9-]{1,80}', entry.name)
                        and entry.is_file(follow_symlinks=False)
                        and entry.stat(follow_symlinks=False).st_mtime < cutoff):
                    os.unlink(entry.path)
    finally:
        os.close(directory)
    claim = root / req['id']
    try:
        fd = os.open(claim, os.O_CREAT | os.O_EXCL | os.O_WRONLY | os.O_NOFOLLOW, 0o600)
    except FileExistsError:
        return dict(ok=False, status='uncertain')
    with os.fdopen(fd, 'w') as f:
        f.write('started')
        f.flush()
        os.fsync(f.fileno())
    if os.environ.get('WAYLAND_DISPLAY') or os.environ.get('XDG_SESSION_TYPE')=='wayland':
        with Mutter(req) as remote:
            if req['cmd'].partition(' ')[0] not in ('text','keys'):
                remote.start(pointer=True)  # validate native/semantic coordinate agreement first
            input_action(req, remote.xdo)
    else:
        input_action(req)
    return dict(ok=True, status='completed')


if __name__ == '__main__':
    try:
        DEADLINE = time.monotonic()+14
        req = json.loads(sys.argv[1])
        session()
        print(json.dumps(handle(req), ensure_ascii=False))
    except Exception:
        print('{"ok":false,"status":"uncertain"}')
