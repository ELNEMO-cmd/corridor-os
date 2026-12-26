"""Desktop scoping regressions using fake plans and receipts only."""
import sys
from pathlib import Path
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from asistan import desktop, goose_loop as loop
from asistan.oturum import Oturum

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "image/mkosi.extra/usr/lib/corridor"))
import home_agent_context
import home_eller
import home_freefall
import home_assistant
import threading


class Desktop(unittest.TestCase):
    def test_host_allowlists_match(self):
        self.assertEqual(desktop.HOST_TOOLS, home_agent_context.HOST_TOOLS)

    def test_routing_guest_and_home(self):
        for door in ("windows", "zorin"):
            for text in ("Chrome'u aç", "tarayıcıyı aç", "GitHub aç", "mail taslağı hazırla", "terminali aç"):
                req = dict(text=text, desktop=door)
                choice = loop.route(req, dict(status="done", confidence=1), details=True, hands=True)
                self.assertEqual((choice['route'], choice['tier']), ('goose', 'T3'), text)
                self.assertEqual(loop.route(req, details=True, partial=True)['tier'], 'T3')
            for text in ("sesi kıs", "parlaklığı %30 yap", "Windows kapısını aç", "Zorin kapısına geç"):
                self.assertFalse(desktop.guest_screen(dict(text=text, desktop=door)), text)
        for req in (dict(text="saat kaç", desktop="host"), dict(text="saat kaç", desktop={}),
                    dict(text="Chrome aç", desktop="windows", context={"desktop": "windows"})):
            self.assertEqual(loop.route(req), "deny")
        for target in ({}, dict(desktop="ultra")):
            self.assertEqual(loop.route(dict(text="tarayıcıyı aç", **target), dict(status="done", confidence=1)), "laya")

    def test_planner_cannot_offer_guest_host_plan_or_confirmation(self):
        o = Oturum(lambda _: dict(tool="uygulama_ac", confidence=1))
        for door in ("windows", "zorin"):
            for text in ("tarayıcıyı aç", "GitHub aç", "terminali aç"):
                card = o.istemci_plani(dict(text=text, desktop=door))
                self.assertEqual(card['status'], 'rejected')
                self.assertEqual(card['plan'], [])
            for text, tool in (("Windows kapısını aç", "kapi_baslat"), ("Zorin kapısına geç", "kapi_gec")):
                card = o.istemci_plani(dict(text=text, desktop=door))
                self.assertEqual((card['status'], card['needs_confirm'], card['tool']), ('done', False, tool))
        self.assertFalse(o.bekleyen)

    def test_context_retains_legacy_validation(self):
        o = Oturum(lambda _: dict(tool="uygulama_ac", confidence=1))
        for ctx in ({"uygulama": "brave"}, {"kapi": "windows"}, {"yol": "/tmp/a"}):
            card = o.istemci_plani(dict(text="saat kaç", desktop="ultra", context=ctx))
            self.assertNotEqual(card['status'], 'rejected')
        for ctx in ({"desktop": "windows"}, {"kapi": "windows", "uygulama": "brave"}, "windows"):
            self.assertEqual(o.istemci_plani(dict(text="saat kaç", context=ctx))['status'], 'rejected')

    def test_catalogue_guest_blocks_all_host_app_url_and_terminal_tools(self):
        hands = SimpleNamespace(terminal=True)
        text = "Brave tarayıcı terminal aç GitHub aç mail taslağı hazırla webde martı ara pencereleri göster sesi kıs"
        for door in ("windows", "zorin"):
            catalog = home_eller.catalog(text, hands, door)
            self.assertIn("ekran_gorevi", catalog)
            self.assertIn("ses_degistir", catalog)
            for name in ("uygulama_ac", "site_ac", "mail_taslagi", "web_ara", "terminal_calistir", "pencere_listele"):
                self.assertNotIn(name, catalog)
                self.assertFalse(home_eller.allowed(text, catalog, name, {}))
        self.assertIn("terminal_calistir", home_eller.catalog(text, hands))
        self.assertIn("site_ac", home_eller.catalog(text, hands))

    def test_guest_without_screen_never_falls_back_to_host(self):
        hat = SimpleNamespace(server=SimpleNamespace(oturum=Oturum(lambda _: dict(tool="uygulama_ac", confidence=1))))
        with patch.object(loop.Job, 'run') as run:
            card = loop.handle(hat, dict(text="tarayıcıyı aç", desktop="windows"))
        self.assertEqual(card['status'], 'rejected')
        run.assert_not_called()

    def test_server_filters_even_unrestricted_client_catalogue(self):
        schema = dict(type="object", additionalProperties=False)
        for door in ("windows", "zorin"):
            job = loop.Job(Mock(), 'a'*32, 'Chrome aç', hands=True, tier='T3', desktop=door, guest=True)
            job.receive = Mock(return_value=dict(tools={k: schema for k in (
                'ekran_gorevi', 'terminal_calistir', 'site_ac', 'mail_taslagi', 'uygulama_ac', 'ses_durum')}))
            with patch.object(loop, 'Provider'), patch.object(loop.socket, 'socket'), patch.object(job, 'process') as process:
                job.run()
            self.assertEqual(set(job.tools), {'ekran_gorevi', 'ses_durum'})
            process.assert_called_once()

    def test_request_carries_desktop_and_keeps_context(self):
        ep = home_assistant.Endpoint('127.0.0.1', 1234, Path('/tmp/fake-token'), True, True,
                                    SimpleNamespace())
        payload = dict(text="Chrome'u aç", desktop="windows", context={"uygulama": "brave"})
        import json
        with patch.object(home_assistant, 'read_token', return_value='x'*64), patch.object(
                home_assistant.socket, 'create_connection') as connect, patch.object(
                home_assistant, 'response_lines', return_value=iter([dict(status='thinking'),
                dict(status='agent', hands=2)])), patch.object(home_freefall, 'runtime') as runtime, patch.object(
                home_eller, 'run', return_value={}) as run:
            home_assistant.request(ep, '/ask', payload, 10)
        wire = json.loads(connect.return_value.__enter__.return_value.sendall.call_args.args[0])
        self.assertEqual(wire['desktop'], 'windows')
        self.assertEqual(wire['context'], payload['context'])
        self.assertEqual(run.call_args.kwargs['active_desktop'], 'windows')

    def test_local_screen_receipt_and_host_call_veto(self):
        import json
        start = dict(status='agent', id='a'*32, dry_run=True, hands=2, tier='T3')
        settings = home_freefall.Settings('/usr/bin/python3', 'fake:test', '/tmp', terminal=True)
        for tool, args in (('ekran_gorevi', dict(gorev="Chrome'u aç")),
                           ('uygulama_ac', dict(uygulama='brave')),
                           ('terminal_calistir', dict(argv=['/bin/true']))):
            sock = Mock()
            events = iter([dict(status='tool', id=start['id'], dry_run=True, step=1, tool=tool, args=args),
                           dict(status='done', id=start['id'], dry_run=True)])
            with patch.object(home_freefall, 'request', return_value=dict(status='done', message='Konuk Chrome açıldı.')) as screen, patch.object(
                    home_eller.tools, 'run_tool') as host:
                result = home_eller.run(sock, events, start, "Chrome'u aç", threading.Event(),
                    Mock(), None, 1000000000, hands=settings, active_desktop='windows')
            host.assert_not_called()
            if tool == 'ekran_gorevi':
                self.assertEqual(result['status'], 'done')
                self.assertIn('Aktif masaüstü windows', screen.call_args.args[2])
                self.assertFalse(screen.call_args.args[0].terminal)
            else:
                self.assertEqual(result['status'], 'rejected')
                screen.assert_not_called()


if __name__ == '__main__':
    unittest.main()
