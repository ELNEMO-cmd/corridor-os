"""Input/observation bridge tests; fake QGA only, no guest connection."""
import base64
import json
from pathlib import Path
import unittest
from unittest.mock import patch
import uia_host as host


class FakeQga:
    def __init__(self, status='completed'):
        self.status = status
        self.files = {host.INP_OUT: b'ok'}  # obsolete ACK must never count
        self.handles = {}
        self.calls = []
        self.writes = []
        self.observation = dict(ok=True, runtime_id='1,2', value='hello', text=None, focused=True)

    def __call__(self, command, args, t):
        assert 0 < t <= 29.01
        self.calls.append((command, args))
        if command == 'guest-exec-status':
            return {'return': {'exited': True, 'exitcode': 0}}
        if command == 'guest-exec':
            if args['arg'] == ['/c', f'move /y {host.REQ_TMP} {host.REQ}']:
                req = json.loads(self.files.pop(host.REQ_TMP).decode().removeprefix('OBSERVE:'))
                answer = dict(self.observation)
                answer.setdefault('id', req['id'])
                self.files['C:\\corridor-uia\\observe-' + req['id'] + '.json'] = json.dumps(answer).encode()
            self.files.pop(args['arg'][1].removeprefix('del /q '), None)
            return {'return': {'pid': 42}}
        if command == 'guest-file-open':
            path = args['path']
            if args['mode'] == 'rb' and path not in self.files:
                return {'error': {'desc': 'missing'}}
            handle = len(self.handles) + 1
            self.handles[handle] = path
            return {'return': handle}
        path = self.handles[args['handle']]
        if command == 'guest-file-write':
            data = base64.b64decode(args['buf-b64'])
            self.files[path] = data
            self.writes.append((path, data))
            return {'return': {'count': len(data)}}
        if command == 'guest-file-close':
            if path == host.INP and path in self.files:
                req = json.loads(self.files.pop(path))
                if self.status is not None:
                    self.files[result_path(req['id'])] = json.dumps(dict(id=req['id'], status=self.status)).encode()
            return {'return': {}}
        if command == 'guest-file-read':
            return {'return': {'buf-b64': base64.b64encode(self.files[path]).decode(), 'eof': True}}
        raise AssertionError(command)


def result_path(request_id):
    return 'C:\\corridor-uia\\result-' + request_id + '.json'


class InputTests(unittest.TestCase):
    def test_publish_after_close(self):
        replies = [7, {'count': 1}, {}, {'pid': 42}, {'exited': False}, {'exited': True, 'exitcode': 0}]
        with patch.object(host, 'q', side_effect=[{'return': r} for r in replies]) as q:
            host.put(host.REQ, b'x')
        self.assertEqual([c.args[0] for c in q.call_args_list], [
            'guest-file-open', 'guest-file-write', 'guest-file-close',
            'guest-exec', 'guest-exec-status', 'guest-exec-status'])
        tmp = r'C:\corridor-uia\req.tmp'
        self.assertEqual(q.call_args_list[0].args[1], {'path': tmp, 'mode': 'wb'})
        self.assertEqual(q.call_args_list[3].args[1]['arg'], ['/c', f'move /y {tmp} {host.REQ}'])

    def test_failed_move_raises(self):
        replies = [7, {'count': 1}, {}, {'pid': 42}, {'exited': True, 'exitcode': 1}]
        with patch.object(host, 'q', side_effect=[{'return': r} for r in replies]):
            with self.assertRaisesRegex(RuntimeError, 'mailbox move failed'):
                host.put(host.REQ, b'x')

    def test_mailbox_handles_closed_on_failure(self):
        for operation, failure in [(host.get, OSError()), (host.put, OSError()), (host.put, {'return': {'count': 0}})]:
            with patch.object(host, 'q', side_effect=[{'return': 7}, failure, {}]) as q:
                with self.assertRaises((OSError, RuntimeError)):
                    if operation is host.put:
                        host.put(host.REQ, b'x')
                    else:
                        host.get(host.RESP)
                q.assert_called_with('guest-file-close', {'handle': 7}, t=5)

    def test_failed_delete_requires_absent_file(self):
        replies = [{'return': {'pid': 42}}, {'return': {'exited': True, 'exitcode': 1}}]
        with patch.object(host, 'q', side_effect=replies + [{'return': 7}, {}]) as q:
            with self.assertRaisesRegex(RuntimeError, 'mailbox delete failed'):
                host.rm(host.RESP)
            q.assert_called_with('guest-file-close', {'handle': 7}, t=5)
        with patch.object(host, 'q', side_effect=replies + [{'error': {}}]):
            host.rm(host.RESP)

    def test_watchdog_matches_script_argument(self):
        with patch.object(host.time, 'sleep', side_effect=[None, StopIteration]), patch.object(host, 'q') as q:
            with self.assertRaises(StopIteration):
                host.watchdog()
        ps = q.call_args.args[1]['arg'][-1]
        self.assertIn('$_.ProcessId -ne $PID', ps)
        self.assertIn(r"[regex]::Escape('C:\Users\corridor\'+$p[0])", ps)
        self.assertIn(r'(?:^|\s)-File\s+', ps)
        self.assertIn('$_.CommandLine -match $pattern', ps)

    def test_broken_pipe_keeps_accepting(self):
        with patch.object(host, 'socket') as sockets, patch.object(host, 'os'), patch.object(host, 'grp'), patch('threading.Thread'), patch.object(host, 'handle', return_value={}):
            server = sockets.socket.return_value
            client = sockets.client
            client.makefile.return_value.__enter__.return_value.readline.return_value = '{}'
            client.sendall.side_effect = BrokenPipeError()
            server.accept.side_effect = [(client, None), StopIteration]
            with self.assertRaises(StopIteration):
                host.main()
            client.sendall.assert_called_once()
            client.close.assert_called_once()

    def test_surrogate_pair_is_one_input_batch(self):
        source = Path(__file__).with_name('inp.ps1').read_text(encoding='utf-8')
        self.assertIn('char.IsHighSurrogate(c)', source)
        self.assertIn('char.IsLowSurrogate(text[i+1])', source)
        self.assertIn('SendInput(4, new INPUT[]{down,lowDown,lowUp,up}', source)

    def setUp(self):
        host.INPUTS.clear()
        host.PENDING = None

    def test_strict_validation_without_qga(self):
        invalid = [None, 42, '', 'click -1 0', 'click 4001 0', 'click 1 2\n',
                   'click 1 2 extra', 'click +1 0', 'click 1.0 2', 'dclick 1',
                   'keys ', 'keys ' + 'x'*201, 'keys a\x00b', 'keys a\x7fb',
                   'keys a\x85b', 'exec del x']
        with patch.object(host, 'q', side_effect=AssertionError('unexpected QGA')):
            for cmd in invalid:
                self.assertFalse(host.handle({'op': 'input', 'id': 'test', 'cmd': cmd})['ok'], repr(cmd))
            for request_id in [None, '../bad', '', 42, 'x'*81]:
                self.assertFalse(host.guest_input('keys a', request_id)['ok'])
        for cmd in ['click 0 4000', 'dclick 4000 0', 'keys ' + 'ş'*200, 'keys ^a{ENTER}']:
            self.assertTrue(host.valid_input(cmd))

    def test_unicode_text_roundtrip_preserves_literals_newlines_and_whitespace(self):
        fake = FakeQga()
        text = 'İıŞşĞğÜüÖöÇç {} + ^ % ~ ( )\r\nikinci\t😀  '
        with patch.object(host, 'q', fake):
            self.assertTrue(host.guest_input('text ' + text, 'unicode')['ok'])
        self.assertEqual(json.loads(fake.writes[0][1])['cmd'], 'text ' + text)
        self.assertTrue(host.valid_input('text ' + '+'*2000))
        self.assertTrue(host.valid_input('text ' + '😀'*2000))
        self.assertEqual(host.input_budget('text ' + '😀'*2000), 13)
        for text in ['', 'x'*2001, '\0', '\x7f', '\x85', '\ud800']:
            self.assertFalse(host.valid_input('text ' + text))

    def test_observation_deadline_is_bounded_and_validated(self):
        fake = FakeQga()
        with patch.object(host, 'q', fake):
            self.assertTrue(host.observe(dict(timeout_ms=100))['ok'])
        for timeout in [0, -1, 3001, True, '100', None]:
            with patch.object(host, 'q', side_effect=AssertionError('unexpected QGA')):
                self.assertEqual(host.observe(dict(timeout_ms=timeout)), dict(ok=False))

    def test_turkish_labels_retain_distinct_control_names(self):
        self.assertEqual(host.norm('İLERİ (Şimdi)'), host.norm('ileri şimdi'))
        self.assertNotEqual(host.norm('Çıkış'), host.norm('Kış'))
        self.assertEqual(host.norm('A_B + C'), 'a b c')

    def test_complete_keyboard_chords_are_published_as_one_command(self):
        fake = FakeQga()
        with patch.object(host, 'q', fake):
            for i, chord in enumerate(['^a', '{HOME}', '{END}', '{ENTER}', '^+{END}']):
                self.assertTrue(host.guest_input('keys ' + chord, 'key-' + str(i))['ok'])
                self.assertEqual(json.loads(fake.writes[-1][1])['cmd'], 'keys ' + chord)

    def test_observation_preserves_pattern_and_selection_evidence(self):
        fake = FakeQga()
        evidence = dict(toggle=1, selected=True, activation=True, signature='fresh',
                        selection_start=0, selection_end=3, modal=False)
        fake.observation.update(evidence)
        with patch.object(host, 'q', fake):
            result = host.observe(dict(x=10, y=20))
        for key, value in evidence.items():
            self.assertEqual(result[key], value)

    def test_success_and_stale_ack_ignored(self):
        fake = FakeQga()
        with patch.object(host, 'q', fake):
            for i, cmd in enumerate(['click 933 960', 'dclick 10 20', 'keys {(}a{)}{ENTER}']):
                request_id = str(i)
                result = host.handle(dict(op='input', id=request_id, cmd=cmd))
                self.assertEqual(result, dict(id=request_id, ok=True, status='completed', detail='ok'))
                self.assertEqual(json.loads(fake.writes[-1][1]), dict(id=request_id, cmd=cmd))
        self.assertEqual(len(fake.writes), 3)

    def test_pending_mailbox_is_never_overwritten(self):
        fake = FakeQga()
        fake.files[host.INP] = b'{"id":"previous","cmd":"keys a"}'
        with patch.object(host, 'q', fake):
            self.assertEqual(host.guest_input('keys b', 'new')['status'], 'uncertain')
        self.assertEqual(fake.writes, [])

    def test_guest_error_is_private(self):
        with patch.object(host, 'q', FakeQga('failed')):
            result = host.guest_input('keys PRIVATE CONTENT', 'test')
        self.assertEqual(result['status'], 'failed')
        self.assertNotIn('PRIVATE', result['detail'])

    def test_timeout_does_not_accept_stale_ok_or_resend(self):
        fake = FakeQga(None)
        with patch.object(host, 'q', fake), patch.object(host.time, 'monotonic', side_effect=[i/10 for i in range(1000)]), patch.object(host.time, 'sleep'):
            result = host.guest_input('click 1 2', 'test')
            self.assertEqual(result['status'], 'uncertain')
            self.assertFalse(host.guest_input('click 1 2', 'test')['ok'])
            self.assertFalse(host.guest_input('keys second', 'second')['ok'])
        self.assertEqual(len(fake.writes), 1)

    def test_qga_error_or_short_write_fails_closed(self):
        for failure in [OSError('PRIVATE'), TimeoutError('PRIVATE')]:
            self.setUp()
            with patch.object(host, 'q', side_effect=failure):
                result = host.guest_input('keys secret', 'test')
            self.assertEqual(result['status'], 'uncertain')
            self.assertNotIn('PRIVATE', result['detail'])
        self.setUp()
        fake = FakeQga()
        def short(command, args, t):
            reply = fake(command, args, t)
            return {'return': {'count': 0}} if command == 'guest-file-write' else reply
        with patch.object(host, 'q', short):
            self.assertFalse(host.guest_input('click 1 2', 'test')['ok'])
        self.assertEqual(fake.calls[-1][0], 'guest-file-close')

    def test_lost_write_ack_recovered_read_only(self):
        fake = FakeQga()
        def lost(command, args, t):
            reply = fake(command, args, t)
            if command == 'guest-file-write':
                raise TimeoutError('lost ACK')
            return reply
        with patch.object(host, 'q', lost):
            self.assertEqual(host.guest_input('keys a', 'test')['status'], 'uncertain')
            self.assertTrue(host.handle(dict(op='input_result', id='test'))['ok'])
            self.assertTrue(host.guest_input('keys a', 'test')['ok'])
        self.assertEqual(len(fake.writes), 1)

    def test_started_claim_survives_host_restart_without_replay(self):
        fake = FakeQga()
        fake.files[result_path('test')] = b'{"id":"test","status":"started"}'
        with patch.object(host, 'q', fake):
            self.assertEqual(host.guest_input('keys a', 'test')['status'], 'uncertain')
            self.setUp()  # new bridge, same durable guest claim
            self.assertEqual(host.guest_input('keys a', 'test')['status'], 'uncertain')
        self.assertEqual(fake.writes, [])

    def test_wrong_id_and_legacy_ack_are_not_success(self):
        fake = FakeQga()
        with patch.object(host, 'q', fake):
            for content in [b'ok', b'{"id":"other","status":"completed"}', b'{"id":"test","status":"started"}']:
                fake.files[result_path('test')] = content
                self.assertEqual(host.input_result('test')['status'], 'uncertain')
        self.assertEqual(fake.writes, [])

    def test_delayed_long_text_has_scaled_budget(self):
        fake = FakeQga(None)
        clock = [0.0]
        def delayed(command, args, t):
            if command == 'guest-file-open' and args['path'] == result_path('long') and clock[0] > 12:
                fake.files[result_path('long')] = b'{"id":"long","status":"completed"}'
            return fake(command, args, t)
        def pause(seconds):
            clock[0] += seconds
        with patch.object(host, 'q', delayed), patch.object(host.time, 'monotonic', side_effect=lambda: clock[0]), patch.object(host.time, 'sleep', side_effect=pause):
            self.assertTrue(host.guest_input('keys ' + 'x'*200, 'long')['ok'])
        self.assertGreater(clock[0], 12)
        self.assertEqual(len(fake.writes), 1)
        self.assertEqual(host.input_budget('keys ' + 'x'*200), 29)

    def test_fresh_observation_reads_value_text_and_focus(self):
        fake = FakeQga()
        with patch.object(host, 'q', fake):
            first = host.handle(dict(op='observe', x=10, y=20))
            second = host.handle(dict(op='observe'))
        self.assertTrue(first['ok'])
        self.assertEqual(first['value'], 'hello')
        self.assertTrue(first['focused'])
        self.assertNotEqual(first['id'], second['id'])
        self.assertEqual(len(fake.writes), 2)
        self.assertFalse(any('observe-' in path for path in fake.files))

    def test_stale_observation_or_qga_error_is_unreadable(self):
        fake = FakeQga()
        fake.observation['id'] = 'old'
        with patch.object(host, 'q', fake):
            self.assertFalse(host.handle(dict(op='observe'))['ok'])
        with patch.object(host, 'q', side_effect=TimeoutError('PRIVATE')):
            self.assertEqual(host.handle(dict(op='observe')), dict(ok=False))


if __name__ == '__main__':
    unittest.main()


class FindTests(unittest.TestCase):
    def test_duplicate_labels_are_ambiguous(self):
        for query in (dict(label='Save'), dict(task='click Save')):
            for count in (1, 2, 6):
                rows = 'EL|Save|10,20,30,40|Button\n' * count
                with patch.object(host, 'dump', return_value=rows):
                    result = host.handle(dict(op='find', **query))
                self.assertEqual(result['exact'], count == 1)
                self.assertEqual(len(result['matches']), min(count, 5))

    def test_only_enabled_visible_matches_count(self):
        button = dict(name='Save', cx=50, cy=50)
        controls = [button, dict(button, enabled=False), dict(button, cx=-1),
                    dict(button, offscreen=True)]
        with patch.object(host, 'dump'), patch.object(host, 'parse', return_value=(100, 100, [], controls)):
            result = host.handle(dict(op='find', label='Save'))
        self.assertTrue(result['exact'])
        self.assertEqual(result['matches'], [button])
