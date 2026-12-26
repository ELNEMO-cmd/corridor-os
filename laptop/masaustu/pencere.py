#!/usr/bin/env python3
"""Corridor window manager. Geometry is in logical output coordinates."""
import fcntl
import json
import os
from pathlib import Path
import re
import signal
import socket
import struct
import subprocess
import time

NUMBER = re.compile('[1-9][0-9]{0,8}')
CHOICE = 'SEÇİLİ'
SKIP = {'org.corridor.home', 'corridor-zorin', 'corridor-windows'}
KEYS = {'Mod4+Up':'max', 'Mod4+Down':'restore', 'Mod4+Left':'left',
        'Mod4+Right':'right', 'Mod1+F5':'restore', 'Mod4+h':'min',
        'Mod1+F4':'close', 'Mod4+Shift+space':'float',
        **{'Mod4+Mod1+'+k:v for k,v in zip(('Left','Right','Down','Up'),
                                           ('left','right','center','tile'))}}
SWIPE = f"exec /usr/bin/bash {Path(__file__).with_name('parmak.sh')} "
SWIPES = {'left':SWIPE+'next', 'right':SWIPE+'previous',
          'up':'exec swaymsg -q -t send_tick "nop corridor-masaustu"'}
HEADER = struct.Struct('<6sII')


def rect(n):
    # Sway reports a window without its title bar, but resize and move count it.
    x,y,w,h = (n['rect'][k] for k in ('x','y','width','height'))
    bar = (n.get('deco_rect') or {}).get('height') or 0
    return x,y-bar,w,h+bar


def place(area, mode='open', index=0, size=None):
    x,y,w,h = area
    if mode == 'max':
        return area
    if mode == 'left':
        return x,y,w//2,h
    if mode == 'right':
        return x+w//2,y,w-w//2,h
    a,b = size or ((round(w*.7), round(h*.8)) if mode == 'center'
                   else (round(w*.82), round(h*.84)))
    d = 0 if size else (0,1,-1,2,-2)[index%5]*min(22,w//25,h//30)
    return x+(w-a)//2+d,y+(h-b)//2+d,a,b


def roomy(area, box):
    """A size worth going back to: a window as big as the screen gets the normal size instead."""
    if box[2]*box[3] > .92*area[2]*area[3]:
        return place(area)
    # A window dragged over the edge, or remembered from a larger screen, comes back inside this one.
    size = tuple(min(s,a) for s,a in zip(box[2:],area[2:]))
    return tuple(max(o,min(p,o+a-s)) for o,p,a,s in zip(area[:2],box[:2],area[2:],size))+size


def reachable(area, box):
    """Enough of the title is on the screen to take the window by the mouse, and it is not larger than the screen."""
    x,y,w,h = box
    return (min(x+w,area[0]+area[2])-max(x,area[0]) >= min(120,w) and area[1] <= y <= area[1]+area[3]-40
            and w <= area[2] and h <= area[3])


def dialog(n, others):
    """A small extra window of an application that already has one."""
    if (n.get('window_properties') or {}).get('window_type') in ('dialog','utility','splash'):
        return True
    return any(o['id']!=n['id'] and o.get('pid')==n.get('pid') and rect(n)[2]*rect(n)[3] < .4*rect(o)[2]*rect(o)[3] for o in others)


def overlap(area, boxes, dock):
    x,y,w,h = area
    a,b = dock
    return (any(j < y+55 and j+n > y for i,j,m,n in boxes),
            any(j+n > y+h-b and j < y+h and i < x+(w+a)//2 and i+m > x+(w-a)//2
                for i,j,m,n in boxes))


def saved(n):
    for mark in n.get('marks', []):
        match = re.fullmatch(fr'_ada_{n["id"]}_(left|right|max)_(-?[0-9]{{1,7}})_(-?[0-9]{{1,7}})_([1-9][0-9]{{0,6}})_([1-9][0-9]{{0,6}})', mark)
        if match:
            return mark, match[1], tuple(map(int,match.groups()[1:]))
    return None,None,None


def minimized(n):
    for mark in n.get('marks', []):
        m = re.fullmatch(fr'_mini_{n.get("id")}_([1-9][0-9]{{0,8}})', mark)
        if m:
            return m[1]


def windows(tree):
    def walk(n, floating=False):
        props = n.get('window_properties') or {}
        if any((v or '').lower() in SKIP for v in
               (n.get('app_id'),props.get('class'),props.get('instance'))):
            return
        if n.get('type') in ('con','floating_con') and (n.get('app_id') or n.get('window') or n.get('shell')):
            yield n, floating
        for c in n.get('nodes', []):
            yield from walk(c, floating)
        for c in n.get('floating_nodes', []):
            yield from walk(c, True)
    for output in tree['nodes']:
        for ws in output.get('nodes', []):
            if ws['type']=='workspace' and NUMBER.fullmatch(ws['name']):
                for n,f in walk(ws):
                    yield (ws['name'],n['id']), (n,f,rect(ws))


def grab(area, box, original, x):
    """Where a snapped window goes when its title is pulled: the same part of the title stays under the pointer."""
    w,h = roomy(area,original)[2:]
    return round(box[0]+x-w*x/box[2]),box[1],w,h


def landing(area, x, y):
    """What a drop at this point of the screen means."""
    if y <= area[1]+2:
        return 'max'
    if x <= area[0]+2:
        return 'left'
    if x >= area[0]+area[2]-3:
        return 'right'


def command(key, item, action, index=0):
    ws,cid = key
    n,f,area = item
    if not NUMBER.fullmatch(ws) or type(cid)!=int or cid<=0 or n['id']!=cid:
        raise ValueError(key)
    prefix = f'[con_id={cid} workspace="^{ws}$"] '
    old,mode,original = saved(n)
    box = rect(n)
    if action == 'close':
        return prefix+'kill'
    if action == 'min':
        return prefix+f'mark --add _mini_{cid}_{ws}, move scratchpad'
    if action == 'toggle':
        action = 'restore' if mode=='max' else 'max'
    ops = ['fullscreen disable'] if n.get('fullscreen_mode') else []
    if old:
        ops.append('unmark '+old)
    if action in ('tile','float'):
        ops.append('floating '+('disable' if action=='tile' else 'toggle'))
    elif action == 'clear':
        pass
    elif action == 'restore' and not original:
        pass
    else:
        ops.append('floating enable')     # the title bar is Sway's default; e.g. Brave draws its own
        if n.get('border')=='normal':     # the frame is for resizing with the mouse; snapped windows need none
            ops.append('border normal '+('0' if action in ('left','right','max') else '3'))
        if action in ('left','right','max'):
            initial = roomy(area,original or (box if f else place(area)))
            ops.append(f'mark --add _ada_{cid}_{action}_'+'_'.join(map(str,initial)))
        if action == 'restore':
            target = roomy(area,original)
        elif action == 'fit':
            target = roomy(area,box)
        elif action == 'drag':
            target = (box[0]+(box[2]-original[2])//2,box[1],*original[2:])
        elif action == 'dialog':
            ops.append('move position center')
            target = None
        else:
            target = place(area,action,index)
        if target:
            x,y,w,h = target
            ops += [f'resize set width {w} px height {h} px',f'move absolute position {x} px {y} px']
    return prefix+', '.join(ops) if ops else ''


def connect():
    sock = socket.socket(socket.AF_UNIX)
    sock.settimeout(2)
    sock.connect(os.environ['SWAYSOCK'])
    return sock


def packet(kind, value):
    data = value.encode()
    return HEADER.pack(b'i3-ipc',len(data),kind)+data


class Manager:
    def ipc(self,kind,value=''):
        self.sock.sendall(packet(kind,value))
        _,size,_ = HEADER.unpack(self.read(HEADER.size))
        result = json.loads(self.read(size))
        if kind==0 and not all(r['success'] for r in result):
            print(result,flush=True)
        return result

    def read(self, size):
        data = bytearray()
        while len(data)<size:
            chunk = self.sock.recv(size-len(data))
            if not chunk:
                raise ConnectionError('Sway disconnected')
            data.extend(chunk)
        return data

    def layer(self, width, height, left=False):
        # Not fully transparent (CSS below): GTK never maps a surface without content.
        win = Gtk.Window(decorated=False,resizable=not left,css_classes=['ada'])  # a strip must stretch to both sides
        L.init_for_window(win)
        L.set_keyboard_mode(win,L.KeyboardMode.NONE)
        L.set_layer(win,L.Layer.OVERLAY if not left else L.Layer.TOP)
        L.set_exclusive_zone(win,-1)
        for side in ([L.Edge.TOP,L.Edge.LEFT] if left else [L.Edge.TOP,L.Edge.LEFT,L.Edge.RIGHT]):
            L.set_anchor(win,side,True)
        win.set_default_size(width,height)
        return win

    def __init__(self):
        self.sock = connect()
        self.events = connect()
        self.events.sendall(packet(2,'["window","workspace","binding","mode","tick","shutdown"]'))
        self.events.setblocking(False)
        self.buffer = bytearray()
        self.previous = {}
        self.known = None
        self.context = None
        self.motion = {}
        self.ignore = set()
        self.quiet = {}
        self.want = {}
        self.fit = {}
        self.blocked = set()
        self.dock = (1100,120)
        self.bars = self.target = self.bound = None
        self.timer = self.deadline = 0
        self.loop = GLib.MainLoop()
        self.controls = self.layer(84,20,True)
        self.pressed = self.pull = None
        self.last = None,0
        bar = Gtk.Box()
        self.handle = Gtk.Box(hexpand=True,css_classes=['handle'])
        pull = Gtk.GestureDrag(button=1)
        pull.connect('drag-begin',self.pull_begin)
        pull.connect('drag-update',self.pull_move)
        pull.connect('drag-end',self.pull_end)
        self.handle.add_controller(pull)
        row = self.row = Gtk.Box(homogeneous=True,width_request=84)
        bar.append(self.handle)
        bar.append(row)
        self.controls.set_child(bar)
        for label,action in [('minimize','min'),('maximize','toggle'),('close','close')]:
            btn = Gtk.Button(icon_name=f'window-{label}-symbolic',focusable=False)
            press = Gtk.GestureClick()
            press.set_propagation_phase(Gtk.PropagationPhase.CAPTURE)
            press.connect('pressed',self.remember)
            btn.add_controller(press)
            btn.connect('clicked',lambda _,a=action:self.act(a,self.pressed if self.pressed==self.target else None))
            row.append(btn)
            if action=='toggle':
                self.maxbtn = btn
        self.trigger = self.layer(1,2)
        self.exit = self.layer(1,40)      # tall enough to catch a fast pointer leaving the bar
        for win,height in ((self.trigger,2),(self.exit,40)):
            win.set_child(Gtk.Box(width_request=1,height_request=height))
        L.set_margin(self.exit,L.Edge.TOP,56)
        for win,delay in ((self.trigger,None),(self.exit,.4)):
            motion = Gtk.EventControllerMotion()
            motion.connect('enter',lambda *_,d=delay:self.reveal(d))
            win.add_controller(motion)
        self.sides = []
        for action,side in (('left',L.Edge.LEFT),('right',L.Edge.RIGHT)):
            win = self.layer(2,1)
            L.set_anchor(win,L.Edge.LEFT,action=='left')
            L.set_anchor(win,L.Edge.RIGHT,action=='right')
            L.set_anchor(win,L.Edge.BOTTOM,True)
            win.set_child(Gtk.Box(width_request=2,height_request=1))
            motion = Gtk.EventControllerMotion()
            motion.connect('enter',lambda *_,a=action:self.drop(a))
            win.add_controller(motion)
            self.sides.append(win)
        GLib.io_add_watch(self.events.fileno(),GLib.IO_IN|GLib.IO_HUP,self.receive)
        self.ipc(10,'ada-query')
        self.update()

    def pull_begin(self,_,x,y):
        key = self.target
        item = dict(windows(self.ipc(4))).get(key)
        self.pull = None
        if not item:
            return
        now = time.monotonic()
        double = self.last[0]==key and now-self.last[1]<.4
        self.last = (None,0) if double else (key,now)
        self.pull = dict(key=key,item=item,box=rect(item[0]),x=x,y=y,double=double,moved=False,at=None)

    def pull_move(self,_,dx,dy):
        p = self.pull
        if not p or not p['moved'] and abs(dx)+abs(dy)<7:
            return
        n,_f,area = p['item']
        prefix = f'[con_id={p["key"][1]} workspace="^{p["key"][0]}$"] '
        if not p['moved']:
            p['moved'] = True
            self.last = None,0
            self.row.set_opacity(0)
            self.want.pop(p['key'],None)
            p['start'] = p['box'][:2]
            mark,_m,original = saved(n)
            if mark:
                p['start'] = grab(area,p['box'],original,p['x'])
                w,h = p['start'][2:]
                frame = 'border normal 3, ' if n.get('border')=='normal' else ''
                self.ipc(0,prefix+f'unmark {mark}, {frame}resize set width {w} px height {h} px')
                self.want[p['key']] = [(w,h),f'resize set width {w} px height {h} px',3,time.monotonic()+.3]
            for win in self.sides:
                win.set_visible(False)
        at = round(p['start'][0]+dx),max(area[1],round(p['start'][1]+dy))
        if at!=p['at']:
            p['at'] = at
            self.ipc(0,prefix+f'move absolute position {at[0]} px {at[1]} px')

    def pull_end(self,_,dx,dy):
        p,self.pull = self.pull,None
        self.row.set_opacity(1)
        if not p:
            return
        key,area = p['key'],p['item'][2]
        self.quiet[key] = time.monotonic()+.7
        if p['moved']:
            action = landing(area,p['box'][0]+p['x']+dx,p['box'][1]+p['y']+dy)
            item = dict(windows(self.ipc(4))).get(key)
            if action and item:
                # Come back to where the drag started, not to the edge.
                self.run(key,item,action,start=p['start'])
        elif p['double']:
            self.act('toggle',key)
        self.schedule(20)

    def remember(self,*_):
        self.pressed = self.target

    def reveal(self,delay):
        if self.motion and not delay:
            return self.drop('max')
        self.deadline = time.monotonic()+(delay or 12)
        self.schedule(10)

    def drop(self,action):
        """The pointer enters an edge strip only when the drag ends there: Sway keeps it during a drag."""
        key = self.focus
        if key in self.motion:
            self.motion.pop(key)
            self.act(action,key)

    def act(self,action,key=None):
        if not key or self.blocked:
            return
        item = dict(windows(self.ipc(4))).get(key)
        if (item and item[0].get('focused') and self.ipc(12)['name']=='default'
                and any(w['focused'] and w['name']==key[0] for w in self.ipc(1))):
            if action=='toggle' or action=='close' or action=='min':
                previous = self.previous.get(key)
                if not previous or previous[0].get('pid')!=item[0].get('pid'):
                    return
            self.run(key,item,action)
            self.schedule(30)

    def run(self,key,item,action,index=0,start=None):
        line = command(key,item,action,index)
        if start:
            size = start[2:] or rect(item[0])[2:]     # a slow client may still have its snapped size
            line = re.sub(fr'_ada_{key[1]}_{action}_\S+?(?=,)',f'_ada_{key[1]}_{action}_'+'_'.join(map(str,roomy(item[2],(*start[:2],*size)))),line)
        if line:
            self.ignore.add(key)
            self.quiet[key] = time.monotonic()+.7  # a slow client is not a drag
            self.motion.pop(key,None)
            self.ipc(0,line)
            size = re.search(r'resize set width (\d+) px height (\d+) px(?:, move .*)?$',line)
            if size:
                self.want[key] = [tuple(map(int,size.groups())),size[0],3,time.monotonic()+.3]
            else:
                self.want.pop(key,None)

    def schedule(self,ms):
        if self.timer:
            if self.due <= time.monotonic()+ms/1000:
                return
            GLib.source_remove(self.timer)
        self.due = time.monotonic()+ms/1000
        self.timer = GLib.timeout_add(ms,self.update)

    def receive(self,*_):
        data = self.events.recv(65536)
        if not data:
            self.loop.quit()
            return False
        self.buffer.extend(data)
        dirty = False
        while len(self.buffer)>=14:
            _,size,kind = HEADER.unpack_from(self.buffer)
            if len(self.buffer)<14+size:
                break
            event = json.loads(self.buffer[14:14+size])
            del self.buffer[:14+size]
            if kind in (0x80000000,0x80000002):
                self.context = None
            if kind==0x80000007:
                p = event.get('payload','')
                if p.startswith('ada-size '):
                    m = re.fullmatch(r'ada-size ([0-9]{1,5}) ([0-9]{1,5})',p)
                    if m:
                        self.dock = tuple(map(int,m.groups()))
                elif p in ('ada-dock on','ada-home on','ada-dock off','ada-home off'):
                    source,state = p.split()
                    (self.blocked.add if state=='on' else self.blocked.discard)(source)
                elif p=='ada-ready':
                    self.bars = None
                else:
                    continue
            elif kind==0x80000005:
                op = event['binding']['command']
                if op == 'nop ada-close' and not self.focus and not self.blocked:
                    # A window that is not managed here, on the Home screen for one: the system's own Alt+F4 knows what to do.
                    subprocess.Popen(['/usr/lib/corridor/close-host-window'],stdin=subprocess.DEVNULL,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
                elif op == 'nop ada-super':
                    self.tapped = time.monotonic()
                elif op == 'nop ada-super-up':
                    # Sway sends this only when no other key was pressed in between. A window dragged with Super held takes longer than a tap.
                    if time.monotonic()-self.tapped < .45:
                        self.ipc(0,'exec gapplication action org.corridor.Home apps')
                elif op in {'nop ada-'+a for a in KEYS.values()}:
                    self.act(op[8:],self.focus)
            elif kind==0x80000006:
                self.loop.quit()
                return False
            if event.get('change')=='close' and self.known is not None:
                self.known.discard(event['container']['id'])
            if event.get('change')=='mark':
                self.chosen(event['container'])
            if event.get('change')=='reload':
                self.bound = None
            dirty = True
        if dirty:
            self.schedule(25)
        return True

    def chosen(self,n):
        """The user's pick for the assistant is let go after three minutes; Home and the doors cannot be picked."""
        if CHOICE not in n.get('marks',[]):
            return
        if n.get('app_id') in SKIP:
            self.ipc(0,f'[con_id={n["id"]}] unmark {CHOICE}')
            return
        if self.choice:
            GLib.source_remove(self.choice)
        def over():
            self.choice = 0
            self.ipc(0,f'unmark {CHOICE}')
            return False
        self.choice = GLib.timeout_add_seconds(180,over)

    choice = 0
    tapped = 0

    def show_bars(self,top,bottom,ws):
        now = time.monotonic()
        if not top or self.bars and self.bars[2]!=ws:
            self.deadline = 0
        peek = now < self.deadline or 'ada-home' in self.blocked
        self.trigger.set_visible(top and not peek)
        self.exit.set_visible(top and peek)
        state = (top and not peek,bottom,ws)
        if not self.bars or self.bars[0]!=state[0]:
            try:
                pid = int((RUNTIME/'ada-waybar.pid').read_text())
                if pid>1 and Path(f'/proc/{pid}/exe').resolve()==Path('/usr/bin/waybar').resolve():
                    os.kill(pid,signal.SIGUSR2 if state[0] else signal.SIGUSR1)
            except (ValueError,OSError):
                pass
        if state!=self.bars:
            self.ipc(10,f'ada-bars {int(state[0])} {int(bottom)}')
            self.bars = state

    def update(self):
        self.timer = 0
        if self.pull and self.pull['moved']:
            self.schedule(100)       # the title strip has the pointer; do not move or hide it
            return False
        now = time.monotonic()
        if self.context is None:
            ws = next((w['name'] for w in self.ipc(1) if w['focused']),'')
            self.context = ws,self.ipc(12)['name']=='default'
        ws,default = self.context
        if default and not self.bound:
            self.ipc(0,'; '.join(f'bindsym --no-repeat {k} nop ada-{a}' for k,a in KEYS.items()))
            for k,v in SWIPES.items():
                self.ipc(0,f'bindgesture swipe:3:{k} {v}')
            self.bound = True
        tree = self.ipc(4)
        items = dict(windows(tree))
        startup = self.known is None
        if startup:
            self.known = set()
        for output in tree['nodes']:
            for space in output.get('nodes',[]):
                if space.get('name')=='__i3_scratch':
                    self.known.update(n['id'] for n in space.get('floating_nodes',[]) if minimized(n))
        self.focus = None
        boxes = []
        poll = full = False
        self.ignore = set()
        self.quiet = {k:t for k,t in self.quiet.items() if t>now}
        for key,item in items.items():
            n,f,area = item
            if key[0]==ws:
                full |= bool(n.get('fullscreen_mode'))
                bounds = area
                boxes.append(rect(n))
            if key[0]==ws and n.get('focused'):
                self.focus = key
            if n.get('fullscreen_mode'):
                continue
            want = self.want.get(key)
            if want and now>=want[3]:
                # A slow client can answer an older request and put its old size back.
                if key[0]!=ws or not f or key in self.motion or not want[2] or max(abs(a-b) for a,b in zip(want[0],rect(n)[2:]))<3:
                    del self.want[key]
                else:
                    want[2:] = want[2]-1,now+.4
                    self.quiet[key] = now+.7
                    self.ipc(0,f'[con_id={key[1]} workspace="^{key[0]}$"] {want[1]}')
            prev = self.previous.get(key)
            if key[0]!=ws and not f:
                continue      # an absolute move would pull it to the visible desktop; it is placed when shown
            if key[1] not in self.known and n.get('scratchpad_state') in (None,'none'):
                self.known.add(key[1])
                if not (startup and f):
                    others = [i[0] for k,i in items.items() if k[0]==key[0]]
                    if key[0]==ws:
                        self.run(key,item,'dialog' if dialog(n,others) else 'open',len(others)-1)
                continue
            if key[0]!=ws or not f:
                continue
            poll = True
            changed = self.fit.get(key)!=area
            self.fit[key] = area
            if changed:                # first seen, or the display scale changed: snapped windows follow, others stay inside
                mode = saved(n)[1]
                if mode or not reachable(area,rect(n)):
                    self.run(key,item,mode or 'fit')
                    continue
            if (prev and prev[1] and not prev[0].get('fullscreen_mode') and now>=self.quiet.get(key,0)
                    and rect(prev[0])!=rect(n) and not (saved(n)[0] and saved(n)[0]!=saved(prev[0])[0])):
                before,after = rect(prev[0]),rect(n)
                if before[2:]==after[2:]:
                    self.motion[key] = now
                elif saved(n)[0] and abs(after[2]-place(area,saved(n)[1])[2])>40:
                    self.run(key,item,'clear')     # resized by hand; a slow client ends at the snapped size
            elif key in self.motion and now-self.motion[key]>=.35:
                # Resizing during a drag would tear the window from the pointer, so go back to the old size now.
                self.motion.pop(key)
                if saved(n)[0]:
                    self.run(key,item,'drag')
        self.previous = items
        self.want = {k:v for k,v in self.want.items() if k in items}
        self.fit = {k:v for k,v in self.fit.items() if k in items}
        self.motion = {k:v for k,v in self.motion.items() if k in items and k[0]==ws}
        top,bottom = overlap(bounds,boxes,self.dock) if boxes and not full else (False,False)
        self.show_bars(top,bottom,ws)
        for win in self.sides:
            win.set_visible(bool(self.motion))
        if self.motion:
            self.trigger.set_visible(True)
        key = self.focus
        self.target = key if default and not full and not self.blocked and key not in self.motion and key not in self.ignore else None
        if self.target and not items[key][1]:
            self.target = None
        if self.target:
            n,_,area = items[key]
            x,y,w,h = rect(n)
            height = n.get('deco_rect',{}).get('height') or n.get('window_rect',{}).get('y',0)
            if 0<height<=64 and w>=120 and x+w>area[0]+84 and x<area[0]+area[2] and y>=area[1]:
                self.maxbtn.set_icon_name('window-restore-symbolic' if saved(n)[1]=='max' else 'window-maximize-symbolic')
                L.set_margin(self.controls,L.Edge.TOP,y-area[1])
                L.set_margin(self.controls,L.Edge.LEFT,x-area[0])
                self.controls.set_default_size(w,height)
                self.controls.set_size_request(w,height)
            else:
                self.target = None
        if top and not self.bars[0]:
            self.target = None
        self.controls.set_visible(bool(self.target))
        if poll or self.ignore or self.motion or self.want or now<self.deadline:
            delay = 40 if self.motion or self.ignore else 100 if self.want else (250 if poll else 12000)
            if now<self.deadline:
                delay = min(delay,max(10,int(1000*(self.deadline-now))))
            self.schedule(delay)
        return False


if __name__=='__main__':
    import gi
    gi.require_version('Gtk','4.0')
    gi.require_version('Gtk4LayerShell','1.0')
    from gi.repository import Gtk, Gdk, GLib, Gtk4LayerShell as L
    RUNTIME = Path(os.environ['XDG_RUNTIME_DIR'])
    lock = (RUNTIME/'ada-wm.lock').open('a')
    fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
    Gtk.init()
    css = Gtk.CssProvider()
    css.load_from_data(b'window.ada {background: rgba(0,0,0,.01);} .handle {background: rgba(0,0,0,.01);} .ada image {-gtk-icon-size:12px;} .ada button {min-width:0;min-height:0;padding:0;border:none;border-radius:0;background:#16222e;color:#f2f6fa;} .ada button:hover {background:#31505e;} .ada button:last-child:hover {background:#ae424b;}')
    Gtk.StyleContext.add_provider_for_display(Gdk.Display.get_default(),css,800)
    manager = Manager()
    manager.loop.run()
