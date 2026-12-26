"""CPU-only dictation, explicit model and real ASR-regression contracts."""
import concurrent.futures
import os
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from asistan import ses, izler, goose_loop as loop
from asistan.gunluk import gunluk
from asistan.model_choice import api_config
from asistan.oturum import Oturum


class ImmediatePool:
    def __init__(self, **kw): pass
    def __enter__(self): return self
    def __exit__(self, *exc): pass
    def submit(self, fn, *args):
        future = concurrent.futures.Future()
        future.set_result(fn(*args))
        return future


class Dictation(unittest.TestCase):
    def test_vad_dictates_repeated_utterances_without_planner_or_router(self):
        # 0.4 s noise calibration, speech, VAD silence, two utterances.
        frames = iter(([b'\0\0'*640]*12 + [b'\0\x08'*640]*90 + [b'\0\0'*640]*20)*2)
        def read(_):
            try: return next(frames)
            except StopIteration: raise EOFError
        events = []
        planner = Mock(side_effect=AssertionError('dictation planned'))
        hat = SimpleNamespace(request=Mock(), gonder=events.append,
                server=SimpleNamespace(goose=True, oturum=SimpleNamespace(istemci_plani=planner)))
        voice = ses.Ses(Mock(side_effect=AssertionError('wake-word used')), lambda _: 'dur')
        with patch.object(ses, 'oku', read), patch.object(ses, 'ThreadPoolExecutor', ImmediatePool), \
                patch.object(loop, 'route', side_effect=AssertionError('dictation routed')), \
                patch.object(izler, 'kaydet') as log:
            with self.assertRaises(EOFError): voice.akis(hat, bekle=False, dikte=True)
        self.assertEqual([e['text'] for e in events if e['event'] == 'dictation'], ['dur', 'dur'])
        self.assertTrue(any(e['event'] == 'partial' for e in events))
        self.assertFalse(any(e['event'] in ('text', 'decision') for e in events))
        planner.assert_not_called()
        self.assertEqual(log.call_count, 2)
        self.assertTrue(all(call.args[2] == [] and call.args[3]['executed'] is False for call in log.call_args_list))

    def test_hello_strict_boolean_and_legacy_default(self):
        voice = ses.Ses(Mock(), Mock())
        voice.akis = Mock()
        hat = Mock()
        voice.baslat(hat, dict(ses.ISTEK, dictate=True))
        voice.akis.assert_called_once_with(hat, False, True)
        voice.akis.reset_mock()
        voice.baslat(hat, dict(ses.ISTEK, wake=False))
        voice.akis.assert_called_once_with(hat, False, False)
        for bad in (1, 'true', [], None):
            voice.akis.reset_mock()
            voice.baslat(hat, dict(ses.ISTEK, dictate=bad))
            voice.akis.assert_not_called()


class Models(unittest.TestCase):
    def test_explicit_tier_wins_over_auto_rules_and_card_uncertainty(self):
        for tier in range(4):
            for text in ('saat kaç', 'Ayrıntılı rapor oluştur ve analiz yap'):
                choice = loop.route(dict(text=text, model=f't{tier}'), dict(status='unsure'), details=True)
                self.assertEqual((choice['tier'], choice['reason']), (f'T{tier}', 'explicit_model'))
        self.assertEqual(loop.route(dict(text='saat kaç'), details=True)['tier'], 'T0')

    def test_model_validation_and_security_gates(self):
        for value in ('T2', 'other', 2, {}, None):
            self.assertEqual(loop.route(dict(text='saat kaç', model=value)), 'deny')
        self.assertEqual(loop.route(dict(text='saat kaç', model='t2', source='heard')), 'deny')
        self.assertEqual(loop.route(dict(text='sudo rm x', model='t2')), 'deny')
        self.assertEqual(loop.route(dict(text="Windows'taki Chrome'u kapat", model='t0')), 'deny')
        session = Oturum(Mock(side_effect=AssertionError('unsafe planner invoked')))
        self.assertEqual(session.istemci_plani(dict(text="Windows'taki Chrome'u kapat", model='t0'))['status'], 'rejected')
        req = dict(text='tarayıcıyı kapat', desktop='windows', model='t0')
        self.assertEqual(loop.route(req), 'deny')
        for value in ('t1', 't2', 't3'):
            req['model'] = value
            self.assertEqual(loop.route(req, details=True)['tier'], value.upper())

    def test_api_is_explicit_config_only(self):
        with tempfile.TemporaryDirectory() as root, patch.dict(os.environ, XDG_CONFIG_HOME=root):
            req = dict(text='saat kaç', model='t4')
            self.assertIsNone(api_config())
            self.assertEqual(loop.route(req), 'deny')
            path = Path(root)/'laya-asistan/api.env'
            path.parent.mkdir()
            path.write_text('OPENAI_API_KEY=example\nOPENAI_MODEL=example-model\n')
            self.assertEqual(loop.route(req, details=True)['tier'], 'T4')
            self.assertTrue(Oturum(Mock()).iste(dict(op='health'))['api_configured'])
            path.write_text('OPENAI_API_KEY=example\nOPENAI_MODEL=x\nOPENAI_BASE_URL=http://example.com/v1\n')
            self.assertIsNone(api_config())

    def test_explicit_screen_exposes_only_screen_and_question_tools(self):
        job = loop.Job(Mock(), 'a'*32, 'saat kaç', hands=True, tier='T3', guest=True, screen_only=True)
        schema = dict(type='object', additionalProperties=False)
        job.receive = Mock(return_value=dict(tools={k: schema for k in (
            'ekran_gorevi', 'kullaniciya_sor', 'terminal_calistir', 'ses_durum')}))
        with patch.object(loop, 'Provider'), patch.object(loop.socket, 'socket'), patch.object(job, 'process'):
            job.run()
        self.assertEqual(set(job.tools), {'ekran_gorevi', 'kullaniciya_sor'})

    def test_non_agent_never_silently_downgrades(self):
        planner = Mock()
        session = Oturum(planner)
        self.assertEqual(session.istemci_plani(dict(text='saat kaç', model='t2'))['status'], 'rejected')
        planner.assert_not_called()


class Providers(unittest.TestCase):
    def run_step(self, tier, text, tool=None):
        import json
        from asistan import goose_provider as provider
        handler = object.__new__(provider.Handler)
        handler.server = SimpleNamespace(active=None)
        with patch.object(loop, 'api_config', return_value=dict(host='api.example', port=443,
                path='/v1/chat/completions', key='private-test-key', model='chosen-api-model')):
            job = loop.Job(Mock(), 'id', text, tier=tier)
        name = tool or 'saat_tarih'
        job.tools = {name: {'type': 'object'}}
        job.steps = 1
        req = dict(tools=[dict(function=dict(name='eller__'+name))], messages=[])
        message = (dict(content=None, tool_calls=[dict(function=dict(name='eller__'+name, arguments='{}'))])
                   if tool else dict(content='BITTI'))
        conn = Mock()
        conn.getresponse.return_value = SimpleNamespace(status=200, read=lambda _:json.dumps(dict(
            choices=[dict(message=message, finish_reason='stop')])).encode())
        with patch.object(provider.http.client, 'HTTPConnection', return_value=conn) as local, \
                patch.object(provider.http.client, 'HTTPSConnection', return_value=conn) as api:
            result = handler.step(req, job)
        return result, conn, local, api

    def test_api_uses_configured_https_model_without_local_fallback(self):
        import json
        result, conn, local, api = self.run_step('T4', 'saat kaç')
        self.assertEqual(result['content'], 'BITTI')
        local.assert_not_called()
        self.assertEqual(api.call_args.args, ('api.example', 443))
        args = conn.request.call_args.args
        self.assertEqual(json.loads(args[2])['model'], 'chosen-api-model')
        self.assertEqual(args[3]['Authorization'], 'Bearer private-test-key')

    def test_irreversible_guard_survives_every_manual_model(self):
        for tier in ('T1', 'T2', 'T3', 'T4'):
            with self.subTest(tier=tier), self.assertRaises(ValueError):
                self.run_step(tier, "Windows'taki Chrome'u kapat", tool='kapi_durdur')


class CloseRegressions(unittest.TestCase):
    def test_real_log_errors_and_app_names(self):
        for text, app in (("Tarayıcıyı kapat", 'brave'), ("Brave'i kapat", 'brave'),
                ('terminali kapat', 'alacritty'), ('Alo, Jarvis. Tarayıcı kapat.', 'brave'),
                ('3G kapat.', 'brave'), ('Rigi kapat.', 'brave'), ('breyvac kapat', 'brave')):
            self.assertEqual(gunluk(text), ('pencere_kapat', dict(uygulama=app)), text)
            self.assertEqual(loop.route(dict(text=text, desktop='windows'), details=True)['tier'], 'T3')
        for text in ('3G bağlantısını kapat', 'rigi hakkında bilgi', 'Brave parolalarını göster'):
            result = gunluk(text)
            self.assertFalse(result and result[0] == 'pencere_kapat', text)


if __name__ == '__main__': unittest.main()
