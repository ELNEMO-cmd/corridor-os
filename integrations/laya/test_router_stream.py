"""CPU-only routing, streaming protocol and trace tests; no server or audio device."""
import concurrent.futures
import json
import os
from pathlib import Path
import stat
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from asistan import goose_loop as loop, izler, ses
from asistan.oturum import Oturum


class Routing(unittest.TestCase):
    def test_tiers_and_legacy_contract(self):
        cases = [('tarayıcıyı aç', 'T0'), ('saat kaç', 'T0'), ('sesi kıs', 'T0'),
                 ('Gmail aç ve mail taslağı hazırla', 'T1'),
                 ('şu sitede hesabıma gir', 'T1'), ('ahmet@firma.com adresine toplantıyı yaz', 'T1'), ('YouTube aç', 'T1'),
                 ('sayfayı aç, ara, bul, karşılaştır ve özetle', 'T2'),
                 ('Ayrıntılı analiz yap ve rapor hazırla', 'T2')]
        for text, tier in cases:
            with self.subTest(text=text):
                req = dict(text=text)
                card = dict(status='done', confidence=1, rule='home')
                choice = loop.route(req, card, details=True)
                self.assertEqual(choice['tier'], tier)
                self.assertEqual(loop.route(req, card), 'laya' if tier == 'T0' else 'goose')

    def test_speculation_can_upgrade_and_downgrade(self):
        short = loop.route(dict(text='tarayıcıyı aç'), details=True, partial=True)
        long = loop.route(dict(text='tarayıcıyı aç sonra ara, bul, karşılaştır ve özetle'), details=True, partial=True)
        final = loop.route(dict(text='saat kaç'), dict(status='done', confidence=1), details=True)
        self.assertEqual([short['tier'], long['tier'], final['tier']], ['T0', 'T2', 'T0'])
        self.assertTrue(short['speculative'])
        self.assertFalse(final['speculative'])
        self.assertEqual(loop.route(dict(text='şu düğmeye tıkla'), details=True, partial=True)['tier'], 'T1')
        self.assertEqual(loop.route(dict(text='şu düğmeye tıkla'), details=True, screen=True)['tier'], 'T3')

    def test_invalid_and_limits_preserve_gates(self):
        for req in [dict(text='saat kaç', plan=[]), dict(text='a'*4001), dict(text='ses çal'),
                    dict(text='saat\nkaç'), dict(text='dur')]:
            self.assertEqual(loop.route(req, dict(status='unsure')), 'deny')
        self.assertEqual(loop.route(dict(text='ses çal'), dict(status='offline')), 'laya')
        self.assertEqual(loop.Job(Mock(), 'id', 'x', tier='T2').port, 8006)
        self.assertEqual(loop.Job(Mock(), 'id', 'x', tier='T1').port, 8020)

    def test_t3_uses_existing_screen_bridge_and_records_receipt(self):
        job = loop.Job(Mock(), 'id', 'Ekranda hedefe tıkla', hands=True)
        job.tools = {'ekran_gorevi': {}}
        args = dict(gorev='hedefe tıkla')
        job.sent = [('eller__ekran_gorevi', args)]
        job.receive = Mock(return_value=dict(tool='ekran_gorevi', step=1, code='ok', data='ekran makbuzu'))
        with patch.object(loop, 'kaydet') as log:
            result = job.exchange(dict(op='call', tool='ekran_gorevi', args=args))
        self.assertEqual(job.tier, 'T3')
        self.assertEqual(log.call_args.args[1], 'T3')
        self.assertEqual(result['code'], 'ok')


class Trace(unittest.TestCase):
    def test_permissions_masking_and_bounds(self):
        with tempfile.TemporaryDirectory() as d, patch.dict(os.environ, LAYA_TRACE_DIR=d):
            self.assertTrue(izler.kaydet('parola=hidden test@example.com '+ 'x'*2000, 'T1',
                [dict(tool='mail_taslagi', args=dict(kime='test@example.com', govde='private', token='secret'))],
                {'status': 'done'}, 1.2))
            path, = Path(d).glob('*.jsonl')
            self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o600)
            row = json.loads(path.read_text())
            self.assertLessEqual(len(row['metin']), 512)
            for private in ['hidden', 'test@example.com', 'private', 'secret']:
                self.assertNotIn(private, path.read_text())
            self.assertEqual(set(row), {'ts','id','metin','kademe','plan','sonuc','sure','phase','durum','neden'})

    def test_symlink_and_unwritable_fail_closed(self):
        with tempfile.TemporaryDirectory() as d:
            folder = Path(d)/'link'; folder.symlink_to(d, target_is_directory=True)
            with patch.dict(os.environ, LAYA_TRACE_DIR=str(folder)):
                self.assertFalse(izler.kaydet('x','T0',[],{},0))
            filename = Path(d)/(__import__('time').strftime('%Y-%m-%d')+'.jsonl')
            target = Path(d)/'target'; target.write_text('safe'); filename.symlink_to(target)
            with patch.dict(os.environ, LAYA_TRACE_DIR=d):
                self.assertFalse(izler.kaydet('x','T0',[],{},0))
            self.assertEqual(target.read_text(), 'safe')

    def test_t0_plan_and_real_client_receipt_are_distinct(self):
        with tempfile.TemporaryDirectory() as d, patch.dict(os.environ, LAYA_TRACE_DIR=d):
            o = Oturum(lambda _: dict(tool='saat_tarih', confidence=1))
            card = o.istemci_plani(dict(text='saat kaç'))
            receipt = o.sonuc_al(dict(op='tool_result', id=card['id'], steps=[dict(tool='saat_tarih',code='ok')]))
            self.assertTrue(receipt['ok'])
            rows = [json.loads(s) for s in next(Path(d).glob('*.jsonl')).read_text().splitlines()]
            self.assertEqual([r['phase'] for r in rows], ['plan','receipt'])
            self.assertTrue(rows[0]['sonuc']['dry_run'])
            self.assertFalse(rows[1]['sonuc']['dry_run'])

    def test_agent_fast_path_keeps_receipt_trace(self):
        with tempfile.TemporaryDirectory() as d, patch.dict(os.environ, LAYA_TRACE_DIR=d):
            o = Oturum(lambda _: dict(tool='saat_tarih', confidence=1))
            hat = SimpleNamespace(server=SimpleNamespace(oturum=o))
            card = loop.handle(hat, dict(text='saat kaç'))
            receipt = o.sonuc_al(dict(op='tool_result', id=card['id'], steps=[dict(tool='saat_tarih',code='ok')]))
            self.assertTrue(receipt['ok'])
            rows = [json.loads(s) for s in next(Path(d).glob('*.jsonl')).read_text().splitlines()]
            self.assertEqual([r['phase'] for r in rows], ['command','receipt'])
            self.assertEqual(rows[-1]['kademe'], 'T0')


class Streaming(unittest.TestCase):
    def test_repeated_partials_route_before_plan_and_final_revalidates(self):
        class Pool:
            def __init__(self, **kw): pass
            def __enter__(self): return self
            def __exit__(self, *exc): pass
            def submit(self, fn, *args):
                result = concurrent.futures.Future()
                result.set_result(fn(*args))
                return result
        frames = iter([b'\x00\x00'*640] + [b'\x00\x08'*640]*125 + [b'\x00\x00'*640]*20)
        events, planning = [], []
        def read(_):
            try: return next(frames)
            except StopIteration: raise EOFError
        def decode(pcm):
            return 'saat kaç' if len(pcm) >= 1280*130 else 'Ayrıntılı rapor oluştur ve analiz yap'
        def plan(req):
            planning.append(len(events))
            return dict(status='done', confidence=1, dry_run=True)
        hat = SimpleNamespace(request=Mock(), gonder=events.append,
                  server=SimpleNamespace(goose=True, oturum=SimpleNamespace(istemci_plani=plan)))
        voice = ses.Ses(lambda: lambda _: True, decode)
        with patch.object(ses, 'oku', read), patch.object(ses, 'ThreadPoolExecutor', Pool):
            with self.assertRaises(EOFError): voice.akis(hat)
        partials = [e for e in events if e.get('event') == 'partial']
        self.assertGreaterEqual(len(partials), 2)
        self.assertTrue(all(e['routing']['speculative'] for e in partials))
        self.assertTrue(all(events.index(e) < planning[0] for e in partials))
        decision = next(e for e in events if e.get('event') == 'decision')
        self.assertEqual(decision['routing']['tier'], 'T0')
        self.assertNotIn('agent_route', decision['card'])

    def test_pcm_decoder_uses_numpy_cpu_not_pyav(self):
        import importlib.util
        if not importlib.util.find_spec('numpy'): self.skipTest('numpy venv required')
        import numpy as np
        from asistan.fw_worker import Decoder
        model = Mock()
        model.transcribe.return_value = (iter([SimpleNamespace(text=' saat kaç ')]), None)
        decoder = object.__new__(Decoder); decoder.model = model; decoder.language = 'tr'
        self.assertEqual(decoder(b'\x00\x80\xff\x7f'), 'saat kaç')
        audio = model.transcribe.call_args.args[0]
        self.assertEqual(audio.dtype, np.float32)
        self.assertEqual(audio[0], -1)
        self.assertTrue(model.transcribe.call_args.kwargs['vad_filter'])
        with self.assertRaises(ValueError): decoder(b'x')


class ProtocolBoundary(unittest.TestCase):
    def test_authenticated_typed_partial_never_plans(self):
        from asistan.tcp import TcpHat
        hat = object.__new__(TcpHat)
        hat.server = SimpleNamespace(token=b"a"*32, oturum=Mock())
        hat.satir = Mock(return_value=json.dumps(dict(op="partial", token="a"*32, text="Gmail aç")))
        hat.gonder = Mock()
        hat.handle()
        self.assertEqual(hat.gonder.call_args.args[0]['routing']['tier'], 'T1')
        hat.server.oturum.istemci_plani.assert_not_called()
        hat.satir.return_value = json.dumps(dict(op="partial", token="wrong", text="Gmail aç"))
        hat.handle()
        self.assertEqual(hat.gonder.call_args.args[0]['error'], 'unauthorized')

    def test_t2_port_deadline_and_progress(self):
        import time
        from asistan import goose_provider as provider
        handler = object.__new__(provider.Handler)
        handler.server = SimpleNamespace(active=None)
        job = loop.Job(Mock(), 'id', 'long request', tier='T2')
        job.tools = {'saat_tarih': {'type':'object'}}
        job.steps = 1
        request = dict(tools=[dict(function=dict(name='eller__saat_tarih'))], messages=[])
        connection = Mock()
        def response():
            time.sleep(.04)
            return SimpleNamespace(status=200, read=lambda _:json.dumps(dict(choices=[dict(
                message=dict(content='BITTI'), finish_reason='stop')])).encode())
        connection.getresponse.side_effect = response
        with patch.object(provider, 'HEARTBEAT_SECONDS', .005), patch.object(provider.http.client, 'HTTPConnection', return_value=connection) as http:
            self.assertEqual(handler.step(request, job)['content'], 'BITTI')
        self.assertEqual(http.call_args.args, ('127.0.0.1', 8006))
        self.assertEqual(http.call_args.kwargs['timeout'], 90)
        self.assertTrue(any(c.args[0].get('tier') == 'T2' for c in job.hat.gonder.call_args_list))
        self.assertIsNone(handler.server.active)


if __name__ == '__main__': unittest.main()
