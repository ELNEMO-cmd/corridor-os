"""Offline unit and stdio integration tests. Every QGA socket is a temporary fake."""
import base64
import importlib.util
import json
import os
from pathlib import Path
import select
import socket
import struct
import subprocess
import tempfile
import threading
import time
import types
import unittest
from unittest.mock import patch
import zlib

ROOT = Path(__file__).resolve().parents[2]


def load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


bridge = load('computer_bridge', Path(__file__).with_name('bridge.py'))
zorin = load('zorin_guest', Path(__file__).with_name('zorin_guest.py'))
uia = load('computer_uia', ROOT / 'integrations/uia/uia_host.py')


def png(w=3, h=2):
    def chunk(tag, data):
        return struct.pack('>I', len(data)) + tag + data + struct.pack('>I', zlib.crc32(tag+data))
    return b'\x89PNG\r\n\x1a\n' + chunk(b'IHDR', struct.pack('>IIBBBBB', w, h, 8, 2, 0, 0, 0)) + chunk(b'IDAT', zlib.compress((b'\0' + b'\0' * w * 3) * h)) + chunk(b'IEND', b'')


class FakeQga:
    def __init__(self, path):
        self.path = str(path)
        self.calls = []
        self.files = {}
        self.handles = {}
        self.next = 0
        self.text = ''
        self.jobs = {}
        self.save()

    def save(self):
        state = dict(calls=self.calls, files={k:base64.b64encode(v).decode() for k,v in self.files.items()},
                     handles=self.handles, next=self.next, text=self.text, jobs=self.jobs)
        Path(self.path).write_text(json.dumps(state))

    @classmethod
    def restore(cls, path):
        state = json.loads(Path(path).read_text())
        obj = cls.__new__(cls)
        obj.path = path
        obj.calls = state['calls']
        obj.files = {k:base64.b64decode(v) for k,v in state['files'].items()}
        obj.handles = {int(k):v for k,v in state['handles'].items()}
        obj.next = state['next']
        obj.text = state['text']
        obj.jobs = {int(k):v for k,v in state['jobs'].items()}
        return obj

    def close(self):
        pass

    def observation(self):
        return dict(ok=True, runtime_id='stable-control', value=self.text, text=self.text,
                    focused=True, target_id='stable-control', selection_start=0, selection_end=0)

    def daemon_request(self, raw):
        if raw.startswith('SCREENSHOT:'):
            self.files['C:\\corridor-uia\\screen-' + raw[11:] + '.png'] = png()
        elif raw.startswith('OBSERVE:'):
            req = json.loads(raw[8:])
            answer = self.observation()
            answer['id'] = req['id']
            self.files['C:\\corridor-uia\\observe-' + req['id'] + '.json'] = json.dumps(answer).encode()
        else:
            self.files[uia.RESP] = b'WIN|Program Manager|0,0,3,2\nWIN|Test|0,0,3,2\nEL|Run|0,0,2,2|ControlType.Button\n'

    def handle(self, op, a):
        if op == 'guest-sync':
            return {'return': a['id']}
        if op == 'guest-file-open':
            if a['mode'] == 'rb' and a['path'] not in self.files:
                return {'error': {'desc': 'missing'}}
            self.next += 1
            self.handles[self.next] = [a['path'], 0, a['mode']]
            return {'return': self.next}
        if op == 'guest-file-write':
            path, _, _ = self.handles[a['handle']]
            data = base64.b64decode(a['buf-b64'])
            self.files[path] = data
            return {'return': {'count': len(data)}}
        if op == 'guest-file-close':
            path, _, mode = self.handles.pop(a['handle'])
            if mode == 'wb' and path == uia.REQ:
                self.daemon_request(self.files.pop(path).decode())
            elif mode == 'wb' and path == uia.INP:
                req = json.loads(self.files.pop(path))
                if req['cmd'].startswith('text '):
                    self.text = req['cmd'][5:]
                self.files['C:\\corridor-uia\\result-' + req['id'] + '.json'] = json.dumps(dict(id=req['id'], status='completed')).encode()
            return {'return': {}}
        if op == 'guest-file-read':
            h = self.handles[a['handle']]
            data = self.files[h[0]][h[1]:h[1]+a['count']]
            h[1] += len(data)
            return {'return': {'buf-b64': base64.b64encode(data).decode(), 'eof': h[1] >= len(self.files[h[0]])}}
        if op == 'guest-exec':
            if a['path'] == '/usr/bin/python3':
                req = json.loads(a['arg'][-1])
                if req['op'] == 'screenshot':
                    reply = dict(ok=True, png=base64.b64encode(png()).decode())
                elif req['op'] == 'observe':
                    reply = self.observation()
                elif req['op'] == 'input':
                    if req['cmd'].startswith('text '):
                        self.text = req['cmd'][5:]
                    reply = dict(ok=True, status='completed')
                else:
                    reply = dict(ok=True, exact=True, matches=[dict(name='Run',cx=1,cy=1,w=2,h=2)])
                self.next += 1
                self.jobs[self.next] = dict(exited=True, exitcode=0, **{'out-data': base64.b64encode(json.dumps(reply).encode()).decode()})
                return {'return': {'pid': self.next}}
            # Fixed mailbox commands only, never execute anything.
            command = a['arg'][-1]
            if command == f'move /y {uia.REQ_TMP} {uia.REQ}':
                # Atomic publication of a request: the fake daemon answers it like uiad.ps1.
                self.daemon_request(self.files.pop(uia.REQ_TMP).decode())
            else:
                self.files.pop(command.removeprefix('del /q '), None)
            self.next += 1
            self.jobs[self.next] = dict(exited=True, exitcode=0)
            return {'return': {'pid': self.next}}
        if op == 'guest-exec-status':
            return {'return': self.jobs[a['pid']]}
        raise AssertionError(op)


class FakeSocket:
    """File-backed QGA transport. No socket bind or real guest access is possible."""
    def __init__(self, *args):
        self.data = b''
    def __enter__(self):return self
    def __exit__(self, *args):pass
    def settimeout(self, value):pass
    def connect(self, path):
        # Only an explicitly initialized temporary fake is accepted.
        state = json.loads(Path(path).read_text())
        if 'jobs' not in state or 'handles' not in state:
            raise AssertionError('not a fake QGA file')
        self.path = path
    def sendall(self, data):
        req = json.loads(data)
        fake = FakeQga.restore(self.path)
        fake.calls.append(req)
        reply = fake.handle(req['execute'], req.get('arguments', {}))
        fake.save()
        self.data = json.dumps(reply).encode() + b'\n'
    def recv(self, count):
        out, self.data = self.data[:count], self.data[count:]
        return out
    def close(self):pass


class BridgeTests(unittest.TestCase):
    def test_qga_call_discards_stale_reply_with_guest_sync(self):
        """A reply left by an earlier timed-out client must never answer this command."""
        sent = []
        class Scripted:
            def __init__(self, *a): self.out = b''
            def __enter__(self): return self
            def __exit__(self, *a): pass
            def settimeout(self, v): pass
            def connect(self, path): pass
            def sendall(self, data):
                req = json.loads(data); sent.append(req['execute'])
                if req['execute'] == 'guest-sync':
                    # stale result of an older guest-exec arrives first, then 0xff + sync reply
                    self.out += b'{"return": {"pid": 999}}\n' + b'\xff{"return": ' + str(req['arguments']['id']).encode() + b'}\n'
                else:
                    self.out += b'{"return": {"pid": 7}}\n'
            def recv(self, n):
                out, self.out = self.out[:n], self.out[n:]
                return out
        with patch.object(bridge.socket, 'socket', Scripted):
            reply = bridge.QGA('/fake').call('guest-exec', {'path': '/bin/true'})
        self.assertEqual(reply, {'return': {'pid': 7}})
        self.assertEqual(sent, ['guest-sync', 'guest-exec'])

    def test_existing_windows_bridge_failure_never_retries_via_qga(self):
        class LostSocket:
            def __enter__(self): return self
            def __exit__(self, *args): pass
            def settimeout(self, value): pass
            def connect(self, path): pass
            def sendall(self, value): pass
            def recv(self, count): raise TimeoutError('ACK lost after dispatch')
        with patch.object(bridge.Path, 'is_socket', return_value=True), patch.object(bridge.socket, 'socket', return_value=LostSocket()), patch.object(bridge, 'QGA') as qga:
            with self.assertRaises(TimeoutError):
                bridge.handle(dict(desktop='windows', op='input', cmd='click 1 1'), None, '', qga)
            qga.assert_not_called()

    def test_windows_screenshot_uses_interactive_daemon_and_bounded_qga(self):
        with tempfile.TemporaryDirectory() as root:
            fake = FakeQga(Path(root)/'windows.qga')
            self.addCleanup(fake.close)
            qga = bridge.QGA(fake.path)
            with patch.object(uia, 'q', qga.call), patch.object(bridge.socket, 'socket', FakeSocket):
                result = uia.screenshot({})
            self.assertTrue(result['ok'])
            self.assertEqual(base64.b64decode(result['png']), png())
            self.assertFalse(any(c['execute']=='guest-exec' and c['arguments']['path']=='/usr/bin/python3' for c in FakeQga.restore(fake.path).calls))

    def test_extended_windows_inputs_validate_bounds(self):
        for cmd in ('pointer 1919 1199 right 3', 'scroll 10 20 120 -240', 'drag 0 0 1919 1199'):
            self.assertTrue(uia.valid_input(cmd), cmd)
        for cmd in ('pointer 0 0 left 4', 'scroll 0 0 0 1201', 'drag 0 0 -1 0', 'text \x00'):
            self.assertFalse(uia.valid_input(cmd), cmd)

    def test_zorin_routes_only_to_selected_qga_without_shell(self):
        calls = []
        class Fake:
            def __init__(self, path):
                calls.append(path)
            def run(self, source, req):
                calls.append((source, req))
                return dict(ok=True)
        result = bridge.handle(dict(desktop='zorin', op='screenshot'), None, 'source', Fake)
        self.assertTrue(result['ok'])
        self.assertEqual(calls[0], '/run/corridor/zorin.qga')
        with self.assertRaises(ValueError):
            bridge.handle(dict(desktop='host'), None, '', Fake)

    def test_zorin_uncertain_exec_is_never_retried(self):
        qga = bridge.QGA('/never-connect')
        events = []
        def call(cmd, args, **kw):
            events.append(cmd)
            if cmd == 'guest-exec':
                return {'return': {'pid': 1}}
            raise TimeoutError('lost ACK')
        with patch.object(qga, 'call', call):
            with self.assertRaises(TimeoutError):
                qga.run('source', dict(op='input'))
        self.assertEqual(events.count('guest-exec'), 1)


class GuestTests(unittest.TestCase):
    def test_ambiguous_graphical_session_never_drops_into_arbitrary_user(self):
        def run(argv):
            if argv[1] == 'list-sessions':
                return b'1 1000 a seat0\n2 1001 b seat0\n'
            return b'Active=yes\nRemote=no\nType=x11\nUser=1000\nLeader=123\n'
        with patch.object(zorin.os, 'geteuid', return_value=0), patch.object(zorin, 'run', side_effect=run), patch.object(zorin.os, 'setuid') as drop:
            with self.assertRaises(RuntimeError): zorin.session()
            drop.assert_not_called()

    def test_unicode_and_function_keys_reach_only_guest_argv(self):
        with patch.dict(os.environ, {'DISPLAY':':0'}, clear=True), patch.object(zorin, 'accessibility', side_effect=ImportError()), patch.object(zorin, 'run') as run:
            zorin.input_action(dict(cmd='text İı 😀 {}+^%\n'))
            self.assertEqual(run.call_args.args[0], ['xdotool','type','--clearmodifiers','--','İı 😀 {}+^%\n'])
            zorin.input_action(dict(cmd='keys %{F4}', keys=['alt','f4']))
            self.assertEqual(run.call_args.args[0][-1], 'alt+F4')

    def test_wayland_never_falls_back_to_xwayland(self):
        with patch.dict(os.environ, {'WAYLAND_DISPLAY':'wayland-0'}), patch.object(zorin, 'run') as run:
            with self.assertRaises(RuntimeError):
                zorin.physical(['key', 'a'])
            run.assert_not_called()

    def test_prune_only_expired_claims(self):
        with tempfile.TemporaryDirectory() as root, patch.dict(os.environ, {'XDG_RUNTIME_DIR': root}), \
                patch.object(zorin, 'input_action') as send:
            mailbox = Path(root) / 'corridor-input'
            mailbox.mkdir()
            for name, age in [('old', 86460), ('recent', 86340)]:
                path = mailbox / name
                path.touch()
                stamp = time.time() - age
                os.utime(path, (stamp, stamp))
            result = zorin.handle(dict(op='input', id='recent'))
            self.assertEqual(result['status'], 'uncertain')
            self.assertEqual(list(mailbox.iterdir()), [mailbox / 'recent'])
            send.assert_not_called()

    def test_durable_input_claim_prevents_replay_even_after_uncertainty(self):
        with tempfile.TemporaryDirectory() as root, patch.dict(os.environ, {'XDG_RUNTIME_DIR':root}), patch.object(zorin, 'input_action', side_effect=TimeoutError()) as send:
            req = dict(op='input', id='once', cmd='text PRIVATE')
            with self.assertRaises(TimeoutError):
                zorin.handle(req)
            self.assertEqual(zorin.handle(req)['status'], 'uncertain')
            self.assertEqual(send.call_count, 1)
            self.assertNotIn('PRIVATE', (Path(root)/'corridor-input/once').read_text())

    def test_semantic_insert_uses_utf8_byte_length(self):
        inserted = []
        class Node:
            def getState(self): return types.SimpleNamespace(contains=lambda state: True)
            def getRole(self): return 1
            def queryEditableText(self):
                return types.SimpleNamespace(insertText=lambda pos, text, n: inserted.append((pos, text, n)) or True)
            def queryText(self):
                return types.SimpleNamespace(getNSelections=lambda: 0, caretOffset=0, characterCount=0)
        api = types.SimpleNamespace(ROLE_PASSWORD_TEXT=42, STATE_FOCUSED=1)
        with patch.object(zorin, 'accessibility', return_value=api), patch.object(zorin, 'nodes', return_value=[Node()]), patch.object(zorin, 'run') as run:
            zorin.input_action(dict(cmd='text İıŞş 😀'))
        run.assert_not_called()
        self.assertEqual(inserted, [(0, 'İıŞş 😀', len('İıŞş 😀'.encode('utf-8')))])

    def test_semantic_selection_limits(self):
        api = types.SimpleNamespace(ROLE_PASSWORD_TEXT=42, STATE_FOCUSED=1)
        node = unittest.mock.Mock()
        node.getRole.return_value = 1
        t = node.queryText.return_value
        t.characterCount = 3
        editable = node.queryEditableText.return_value
        sent = []
        with patch.object(zorin, 'accessibility', return_value=api), patch.object(zorin, 'nodes', return_value=[node]):
            for count, caret in [(0, -1), (0, 4), (2, 1), (1, 1)]:
                t.getNSelections.return_value = count
                t.getSelection.return_value = (1, 3)
                t.caretOffset = caret
                with self.assertRaisesRegex(RuntimeError, 'Unsupported selection/caret state'):
                    zorin.input_action(dict(cmd='text abc'), sent.append)
            editable.setTextContents.assert_not_called()
            t.getSelection.return_value = (0, 3)
            zorin.input_action(dict(cmd='text abc'), sent.append)
            editable.setTextContents.assert_called_once_with('abc')
            editable.insertText.assert_not_called()
            self.assertEqual(sent, [])

    def test_password_field_refuses_typing_like_windows(self):
        class Node:
            def getState(self): return types.SimpleNamespace(contains=lambda state: True)
            def getRole(self): return 42
        api = types.SimpleNamespace(ROLE_PASSWORD_TEXT=42, STATE_FOCUSED=1)
        with patch.object(zorin, 'accessibility', return_value=api), patch.object(zorin, 'nodes', return_value=[Node()]), patch.object(zorin, 'run') as run:
            with self.assertRaises(RuntimeError):
                zorin.input_action(dict(cmd='text secret'))
        run.assert_not_called()

    def test_fractional_scaling_maps_uniformly_and_refuses_the_rest(self):
        self.assertEqual(zorin.stream_scale((1920, 1200), (0, 0), (1920, 1200)), 1.0)
        self.assertAlmostEqual(zorin.stream_scale((1920, 1200), (0, 0), (2880, 1800)), 2/3)
        for size, pos, shot in [((1920, 1080), (0, 0), (2880, 1800)), ((1920, 1200), (1920, 0), (1920, 1200)),
                                ((), (0, 0), (10, 10)), ((3840, 2400), (0, 0), (1920, 1200))]:
            with self.assertRaises(RuntimeError):
                zorin.stream_scale(size, pos, shot)

    def test_wayland_unicode_without_atspi_is_refused_not_corrupted(self):
        with patch.dict(os.environ, {'WAYLAND_DISPLAY':'wayland-0'}, clear=True), patch.object(zorin, 'accessibility', side_effect=ImportError()):
            sent = []
            with self.assertRaises(RuntimeError):
                zorin.input_action(dict(cmd='text İıŞş'), sent.append)
            self.assertEqual(sent, [])
            zorin.input_action(dict(cmd='text plain ascii'), sent.append)
            self.assertEqual(sent, [['type', '--clearmodifiers', '--', 'plain ascii']])

    def test_wayland_never_activates_by_point(self):
        with patch.dict(os.environ, {'WAYLAND_DISPLAY':'wayland-0'}, clear=True), patch.object(zorin, 'accessibility', side_effect=AssertionError('no AT-SPI hit-test on Wayland')):
            self.assertFalse(zorin.activate(20, 20))

    def test_wayland_tree_exports_no_clickable_points(self):
        class Node:
            name='Close'
            def getRole(self): return 1
            def getRoleName(self): return 'push button'
        api = types.SimpleNamespace(ROLE_PASSWORD_TEXT=42)
        with patch.dict(os.environ, {'WAYLAND_DISPLAY':'wayland-0'}, clear=True), patch.object(zorin,'accessibility',return_value=api), patch.object(zorin,'nodes',return_value=[Node()]), patch.object(zorin,'rect',return_value=(0,0,34,34)):
            found = zorin.tree(dict(op='find', label='Close'))
        self.assertFalse(found['exact'])
        self.assertNotIn('cx', found['matches'][0])
        with patch.dict(os.environ, {'DISPLAY':':0'}, clear=True), patch.object(zorin,'accessibility',return_value=api), patch.object(zorin,'nodes',return_value=[Node(), Node()]), patch.object(zorin,'rect',return_value=(10,10,34,34)):
            self.assertFalse(zorin.tree(dict(op='find', label='Close'))['exact'], 'two matches are ambiguous')

    def test_password_never_queries_text(self):
        class Node:
            def getState(self):
                return types.SimpleNamespace(contains=lambda state:True)
            def getRole(self):
                return 42
            def queryText(self):
                raise AssertionError('password text must never be queried')
        api = types.SimpleNamespace(ROLE_PASSWORD_TEXT=42, STATE_FOCUSED=1)
        with patch.object(zorin,'accessibility',return_value=api), patch.object(zorin,'nodes',return_value=[Node()]), patch.object(zorin,'identity',return_value='control'):
            result = zorin.observe({})
        self.assertIsNone(result['text'])
        self.assertIsNone(result['value'])
        self.assertTrue(result['is_password'])

    def test_utf16_offsets_match_shared_rust_verifier(self):
        class Node:
            def getState(self):return types.SimpleNamespace(contains=lambda state:True)
            def getRole(self):return 1
            def queryText(self):return types.SimpleNamespace(characterCount=3,getText=lambda a,b:'😀ab',getNSelections=lambda:1,getSelection=lambda i:(1,3))
        api = types.SimpleNamespace(ROLE_PASSWORD_TEXT=42,STATE_FOCUSED=1)
        with patch.object(zorin,'accessibility',return_value=api), patch.object(zorin,'nodes',return_value=[Node()]), patch.object(zorin,'identity',return_value='control'):
            result=zorin.observe({})
        self.assertEqual((result['selection_start'],result['selection_end']),(2,4))

    def test_semantic_activation_failure_never_falls_back_physically(self):
        class Node:
            def getRole(self):return 1
            def queryAction(self):return types.SimpleNamespace(nActions=1,doAction=lambda i:False)
        api=types.SimpleNamespace(ROLE_PASSWORD_TEXT=42)
        # X11 session: AT-SPI extents are screen coordinates there (see screen_coordinates()).
        with patch.dict(os.environ,{'DISPLAY':':0'},clear=True),patch.object(zorin,'accessibility',return_value=api),patch.object(zorin,'nodes',return_value=[Node()]),patch.object(zorin,'rect',return_value=(0,0,20,20)),patch.object(zorin,'physical') as physical:
            with self.assertRaises(RuntimeError):zorin.input_action(dict(cmd='click 1 1'))
            physical.assert_not_called()

    def test_screenshot_uses_video_only_mutter_without_sound_or_flash(self):
        remote = types.SimpleNamespace(start=lambda **kw:None,frame=lambda:png())
        with patch.dict(os.environ, {'WAYLAND_DISPLAY':'wayland-0'},clear=True),patch.object(zorin.shutil,'which',return_value=None),patch.object(zorin,'Mutter') as factory,patch.object(zorin,'run') as run:
            factory.return_value.__enter__.return_value = remote
            self.assertTrue(zorin.screenshot()['ok'])
            run.assert_not_called()

    def test_mutter_unicode_chord_pointer_and_scroll_protocol(self):
        remote = zorin.Mutter()
        remote.stream = '/stream'
        events=[]
        with patch.object(remote,'start'),patch.object(remote,'event',side_effect=lambda *v:events.append(v)):
            remote.xdo(['type','--clearmodifiers','--','İ😀\n'])
            self.assertEqual(events[0],('NotifyKeyboardKeysym','(ub)',(0x1000000+ord('İ'),True)))
            self.assertEqual(events[2][2][0],0x1000000+ord('😀'))
            self.assertEqual(events[-1][2],(0xff0d,False))
            events.clear()
            remote.xdo(['key','--clearmodifiers','ctrl+a'])
            self.assertEqual([e[2] for e in events],[(0xffe3,True),(97,True),(97,False),(0xffe3,False)])
            events.clear()
            remote.xdo(['mousemove','--sync','1919','1199','click','--repeat','2','--delay','0','3'])
            self.assertEqual(events[0],('NotifyPointerMotionAbsolute','(sdd)',('/stream',1919.,1199.)))
            self.assertEqual(events[1][2],(273,True))
            self.assertEqual(events[-1][2],(273,False))
            remote.xdo(['click','--repeat','2','5'])
            self.assertEqual(events[-1],('NotifyPointerAxisDiscrete','(ui)',(0,2)))

    def test_mutter_keyboard_failure_releases_modifiers_without_replay(self):
        remote = zorin.Mutter()
        events=[]
        def event(*v):
            events.append(v)
            if v[2]==(97,True): raise TimeoutError('uncertain key')
        with patch.object(remote,'start'),patch.object(remote,'event',side_effect=event):
            with self.assertRaises(TimeoutError):remote.xdo(['key','--clearmodifiers','ctrl+a'])
        self.assertEqual(events[-1][2],(0xffe3,False))
        self.assertEqual(sum(v[2]==(97,True) for v in events),1)

    def test_mutter_session_negotiates_video_and_refuses_scale_mismatch(self):
        calls=[]
        class Bus:
            callback=None
            def signal_subscribe(self,*args):self.callback=args[-2];return 1
            def signal_unsubscribe(self,id):pass
            def call_sync(self,service,path,interface,method,args,*unused):
                calls.append((service,method,args))
                if method=='CreateSession':out=('/remote' if service==zorin.Mutter.RD else '/cast',)
                elif method=='Get':out=('session-id',) if args[1][1]=='SessionId' else ({'size':(1920,1200)},)
                elif method=='RecordMonitor':out=('/stream',)
                elif method=='Start':
                    self.callback(None,None,None,None,None,types.SimpleNamespace(unpack=lambda:(7,)),None);out=()
                else:out=()
                return types.SimpleNamespace(unpack=lambda:out)
        gio=types.SimpleNamespace(bus_get_sync=lambda *args:Bus(),BusType=types.SimpleNamespace(SESSION=0),DBusCallFlags=types.SimpleNamespace(NONE=0),DBusSignalFlags=types.SimpleNamespace(NONE=0))
        glib=types.SimpleNamespace(Variant=lambda sig,values:(sig,values),MainContext=types.SimpleNamespace(default=lambda:types.SimpleNamespace(pending=lambda:False)))
        gi=types.ModuleType('gi');gi.repository=types.ModuleType('gi.repository');gi.repository.Gio=gio;gi.repository.GLib=glib
        with patch.dict(os.sys.modules,{'gi':gi,'gi.repository':gi.repository}),patch.object(zorin.subprocess,'Popen') as spawn,patch.object(zorin.Mutter,'frame',return_value=png(1920, 1200)):
            with zorin.Mutter({'width':1920,'height':1200}) as remote:remote.start(pointer=True)
            self.assertIn('pipewiresrc',spawn.call_args.args[0])
            self.assertNotIn('pulsesrc',spawn.call_args.args[0])
            self.assertTrue(any(method=='Stop' for _,method,_ in calls))
            calls.clear()
            with self.assertRaises(RuntimeError):
                with zorin.Mutter({'width':1280,'height':800}) as remote:remote.start(pointer=True)
            self.assertFalse(any(method.startswith('Notify') for _,method,_ in calls))


class StdioTests(unittest.TestCase):
    def setUp(self):
        self.tmp = self.enterContext(tempfile.TemporaryDirectory())
        self.root = Path(self.tmp)
        self.windows = FakeQga(self.root/'windows.qga')
        self.zorin = FakeQga(self.root/'zorin.qga')
        self.addCleanup(self.windows.close)
        self.addCleanup(self.zorin.close)
        binary=Path(os.environ.get('CORRIDOR_ASSISTANT_BIN',ROOT/'assistant-rs/target/debug/corridor-assistant'))
        if not binary.exists():
            self.fail('Build first: cargo build --manifest-path assistant-rs/Cargo.toml --offline')
        wrapper = self.root/'bin'
        wrapper.mkdir()
        launcher = wrapper/'python3'
        launcher.write_text('#!' + str(Path(os.sys.executable).resolve()) + '\n' +
            'import importlib.util,socket,sys\n' +
            'spec=importlib.util.spec_from_file_location("fake_qga",' + repr(str(Path(__file__).resolve())) + ')\n' +
            'm=importlib.util.module_from_spec(spec);spec.loader.exec_module(m)\n' +
            'socket.socket=m.FakeSocket\n' +
            'assert sys.argv[1]=="-c"\n' +
            'exec(compile(sys.argv[2],"embedded_bridge.py","exec"),{"__name__":"__main__"})\n')
        launcher.chmod(0o700)
        env=dict(os.environ,CORRIDOR_UIA_SOCK=str(self.root/'missing-uia.sock'),PATH=str(wrapper)+os.pathsep+os.environ.get('PATH',''),CORRIDOR_WINDOWS_QGA=self.windows.path,CORRIDOR_ZORIN_QGA=self.zorin.path,CORRIDOR_COMPUTER_AUDIT=str(self.root/'audit'),XDG_RUNTIME_DIR=self.tmp)
        self.p=subprocess.Popen([str(binary),'corridor-computer-use'],stdin=subprocess.PIPE,stdout=subprocess.PIPE,stderr=subprocess.PIPE,env=env,bufsize=0)
        self.addCleanup(self.cleanup)
        self.next=0

    def cleanup(self):
        if self.p.poll() is None:
            self.p.stdin.close()
            try:self.p.wait(5)
            except subprocess.TimeoutExpired:self.p.kill();self.p.wait()
        for f in (self.p.stdin,self.p.stdout,self.p.stderr):
            if not f.closed:f.close()

    def send(self,method,params=None):
        self.next+=1
        self.p.stdin.write((json.dumps(dict(jsonrpc='2.0',id=self.next,method=method,params=params or {}))+'\n').encode());self.p.stdin.flush()
        return self.next

    def read(self):
        if not select.select([self.p.stdout],[],[],25)[0]:self.fail('stdio response timeout')
        raw=self.p.stdout.readline()
        self.assertTrue(raw, self.p.stderr.read().decode() if self.p.poll() is not None else 'EOF')
        return json.loads(raw)

    def call(self,name,desktop,**args):
        id=self.send('tools/call',dict(name=name,arguments=dict(desktop=desktop,**args)))
        response=self.read();self.assertEqual(response['id'],id)
        return response['result']

    @staticmethod
    def data(result):return json.loads(result['content'][0]['text'])

    def test_real_stdio_both_doors_unicode_verification_and_audit(self):
        self.send('initialize',dict(protocolVersion='2025-11-25'));self.assertEqual(self.read()['result']['serverInfo']['name'],'corridor-computer-use')
        self.send('tools/list');self.assertEqual(len(self.read()['result']['tools']),11)
        a=self.send('tools/call',dict(name='screenshot',arguments=dict(desktop='windows')))
        b=self.send('tools/call',dict(name='screenshot',arguments=dict(desktop='zorin')))
        replies={}
        for _ in range(2):
            r=self.read();replies[r['id']]=r['result']
        for id,desktop in ((a,'windows'),(b,'zorin')):
            result=replies[id]
            self.assertEqual(struct.unpack('>II',base64.b64decode(result['content'][1]['data'])[16:24]),(3,2))
            obs=self.data(result)
            self.assertEqual((obs['width'],obs['height']),(3,2))
            outcome=self.data(self.call('type',desktop,state_id=obs['state_id'],text='İı Şş 😀 {}+^%'))
            self.assertEqual(outcome['status'],'verified')
            stale=self.call('key',desktop,state_id=obs['state_id'],keys='ctrl+a')
            self.assertTrue(stale['isError'])
        tree=self.data(self.call('find','windows',label='Run'))
        self.assertTrue(tree['exact'])
        listing=self.data(self.call('list_desktops','zorin'))
        self.assertEqual([d['status'] for d in listing['desktops']],['online','online'])
        for name in ('calls.jsonl','events.jsonl'):
            raw=(self.root/'audit'/name).read_text()
            rows=[json.loads(line) for line in raw.splitlines()]
            self.assertTrue(rows)
            self.assertNotIn('Şş',raw)
            self.assertNotIn('png',raw)
            self.assertEqual((self.root/'audit'/name).stat().st_mode & 0o777,0o600)
        self.assertIn('verified',(self.root/'audit/calls.jsonl').read_text())

    def test_malformed_and_oversize_requests_are_bounded_and_audited(self):
        self.p.stdin.write(b'not-json\n' + b'x'*32769+b'\n');self.p.stdin.flush()
        self.assertEqual(self.read()['error']['code'],-32700)
        self.assertEqual(self.read()['error']['code'],-32600)
        self.send('ping');self.assertEqual(self.read()['result'],{})
        self.assertIn('oversize',(self.root/'audit/calls.jsonl').read_text())
        self.assertFalse(FakeQga.restore(self.windows.path).calls)
        self.assertFalse(FakeQga.restore(self.zorin.path).calls)

    def test_busy_windows_does_not_block_zorin(self):
        obs = self.data(self.call('screenshot','windows'))
        waiting = self.send('tools/call',dict(name='wait',arguments=dict(desktop='windows',state_id=obs['state_id'],ms=800)))
        deadline = time.monotonic() + 5
        log = self.root/'audit/events.jsonl'
        while time.monotonic() < deadline:
            if any(row.get('action')=='wait' and row.get('outcome')=='admitted' for row in map(json.loads,log.read_text().splitlines())): break
            time.sleep(.01)
        else: self.fail('Wait action was not admitted')
        busy = self.send('tools/call',dict(name='screenshot',arguments=dict(desktop='windows')))
        other = self.send('tools/call',dict(name='screenshot',arguments=dict(desktop='zorin')))
        replies = {}
        for _ in range(3):
            r = self.read(); replies[r['id']] = r['result']
        self.assertTrue(replies[busy]['isError'])
        self.assertFalse(replies[other]['isError'])
        self.assertEqual(replies[other]['content'][1]['mimeType'],'image/png')
        self.assertEqual(self.data(replies[waiting])['status'],'inconclusive')


if __name__ == '__main__':unittest.main()
