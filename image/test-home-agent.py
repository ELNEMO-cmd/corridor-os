#!/usr/bin/env python3
"""Exercise the headless Home agent state machine against HTTP and TCP fixtures."""

import http.client
import importlib.util
import io
import json
import os
import queue
import socket
import socketserver
import tempfile
import sys
import threading
import types
import unittest
from collections import deque
from pathlib import Path
from unittest import mock

image = Path(__file__).resolve().parent
sys.path.insert(0, str(image / "mkosi.extra/usr/lib/corridor"))
repository = types.ModuleType("gi.repository")
repository.GLib = mock.MagicMock(SOURCE_REMOVE=False)
repository.Gdk = repository.Gtk = repository.Pango = mock.MagicMock()
repository.GdkPixbuf = repository.Gio = mock.MagicMock()
repository.Gdk.ModifierType = types.SimpleNamespace(CONTROL_MASK=4, ALT_MASK=8, SUPER_MASK=64)
with mock.patch.dict(sys.modules, {
    "gi": types.SimpleNamespace(repository=repository), "gi.repository": repository,
    "home_glass": types.SimpleNamespace(GlassBox=type("GlassBox", (), {})),
    "home_orb": mock.MagicMock(), "home_motion": mock.MagicMock(), "home_widgets": mock.MagicMock(),
}):
    import home_agent
    import home_settings
    import home_assistant
    from home_agent import AgentCard, AgentClient, DANGEROUS, validate_reply
    from home_preferences import valid_agent_url

spec = importlib.util.spec_from_file_location("ajan_mock", image / "ajan-mock-server.py")
fixture = importlib.util.module_from_spec(spec)
spec.loader.exec_module(fixture)


class RecordingAgent(fixture.MockAgent):
    def __init__(self):
        super().__init__(delay=.2)
        self.calls = []

    def ask(self, text):
        self.calls.append(("/ask", text))
        return super().ask(text)

    def decide(self, path, data):
        self.calls.append((path, data))
        return super().decide(path, data)


class ResponseStream(io.BytesIO):
    def __init__(self, response, timeout):
        super().__init__()
        self.response = response
        self.timeout = timeout

    def readline(self, size=-1):
        if self.response is not None:
            try:
                self.write(self.response.get(timeout=self.timeout))
            except queue.Empty:
                raise TimeoutError from None
            self.seek(0)
            self.response = None
        return super().readline(size)


class InMemoryHTTP:
    """Transport fixture for sandboxes without sockets."""

    def __init__(self, agent, timeout):
        self.agent = agent
        self.timeout = timeout
        self.request = bytearray()

    def sendall(self, data):
        self.request.extend(data)

    def makefile(self, _mode):
        response = queue.Queue()
        wire = io.BytesIO()
        peer = types.SimpleNamespace(makefile=lambda *_: io.BytesIO(self.request), sendall=wire.write)

        def serve():
            fixture.Handler(peer, ("127.0.0.1", 0), types.SimpleNamespace(agent=self.agent))
            response.put(wire.getvalue())

        threading.Thread(target=serve, daemon=True).start()
        return ResponseStream(response, self.timeout)

    def close(self):
        pass


class CardCase(unittest.TestCase):
    def setUp(self):
        self.enterContext(mock.patch.object(home_agent, "current_desktop", return_value="ultra"))
        self.callbacks = queue.Queue()
        patches = mock.patch.multiple(repository.GLib, idle_add=self.enqueue, timeout_add=mock.Mock(return_value=1))
        patches.start()
        self.addCleanup(patches.stop)
        self.card = object.__new__(AgentCard)
        card = self.card
        card.address = self.address
        card.history = deque(maxlen=20)
        card.reply = card.command = None
        card.state = "idle"
        card.offline = card.busy = False
        card.generation = card.deadline = 0
        card.entry = mock.Mock()
        card.entry.get_text.return_value = ""
        card.entry.get_visible.return_value = False
        card.entry.set_visible.side_effect = lambda value: setattr(card.entry.get_visible, "return_value", value)
        card.layer = mock.Mock()
        card.top = mock.Mock()
        card.get_visible = mock.Mock(return_value=True)
        card.render = mock.Mock()
        card.buttons = []

    def enqueue(self, callback, *args):
        self.callbacks.put((callback, args))

    def submit(self, text):
        self.card.entry.get_text.return_value = text
        self.card.submit()
        self.assertTrue(self.card.busy)

    def complete(self):
        callback, args = self.callbacks.get(timeout=2)
        self.assertTrue(self.card.busy)
        self.assertFalse(callback(*args))
        self.assertFalse(self.card.busy)

    def ask(self, text):
        self.submit(text)
        self.complete()
        return self.card.reply

    def prepare_layer(self):
        card = self.card
        card.feedback = mock.Mock()
        card.wave = mock.Mock()
        card.actions = mock.Mock()
        card.orb = mock.Mock()
        card.tick_id = 0
        card.layer.get_visible.return_value = True
        card.layer.get_mapped.return_value = False
        del card.render
        return card

class PresentationTests(CardCase):
    address = None

    def setUp(self):
        super().setUp()
        self.card = self.prepare_layer()
        self.card.composer = mock.Mock()
        self.card.composer.get_child_revealed.return_value = False

    def test_entry_initially_hidden_click_opens_and_empty_expires(self):
        card = self.card
        card.render()
        self.assertFalse(card.entry.get_visible())
        card.show_entry()
        self.assertTrue(card.entry.get_visible())
        card.entry.grab_focus.assert_called_once()
        card.expire_entry()
        self.assertFalse(card.entry.get_visible())
        self.assertFalse(card.entry_requested)

    def test_listening_card_click_hands_microphone_over_to_editor(self):
        card = self.card
        card.voice = stream = mock.Mock()
        card.mic = card.dot = mock.Mock()
        card.voice_state = "listening"
        card.wake_session = True
        card.render()
        self.assertFalse(card.entry_open)
        card.show_entry()
        stream.stop.assert_called_once()
        self.assertIsNone(card.voice)
        self.assertFalse(card.wake_session)
        self.assertTrue(card.entry_open)
        card.entry.grab_focus.assert_called_once()

    def test_reveal_focus_requires_explicit_entry_click(self):
        card = self.card
        card.entry_requested = card.entry_open = True
        card.composer.get_child_revealed.return_value = True
        card.composer_settled()
        card.entry.grab_focus.assert_not_called()
        card.show_entry()
        card.entry.grab_focus.reset_mock()
        card.composer_settled()
        card.entry.grab_focus.assert_called_once()
        card.entry.grab_focus.reset_mock()
        card.composer_settled()
        card.entry.grab_focus.assert_not_called()

    def test_draft_survives_idle_and_focus_leave(self):
        card = self.card
        card.entry.get_text.return_value = "Sesi azalt"
        card.render()
        card.expire_entry()
        card.entry_left()
        self.assertTrue(card.entry.get_visible())
        card.entry.set_text.assert_not_called()

    def test_reverse_close_restores_card_focus_without_empty_entry(self):
        card = self.card
        card.render()
        card.show_entry()
        card.close()
        card.layer.target = 0
        card.layer.grab_focus.reset_mock()
        card.entry.grab_focus.reset_mock()
        card.open()
        self.assertFalse(card.entry_requested)
        self.assertFalse(card.entry_open)
        self.assertFalse(card.entry.get_visible())
        card.layer.set_sensitive.assert_called_with(True)
        card.layer.animate_to.assert_called_with(1)
        card.layer.grab_focus.assert_called_once()
        card.entry.grab_focus.assert_not_called()

    def test_empty_entry_focus_leave_preserves_destination(self):
        card = self.card
        card.render()
        card.show_entry()
        card.layer.grab_focus.reset_mock()
        card.entry_left()
        self.assertTrue(card.entry_requested)
        self.assertTrue(card.entry_open)
        card.layer.grab_focus.assert_not_called()

    def test_empty_entry_timeout_restores_focus_only_from_entry(self):
        card = self.card
        card.render()
        for focused in (True, False):
            card.show_entry()
            focus = mock.Mock()
            focus.is_ancestor.return_value = focused
            card.layer.get_root.return_value.get_focus.return_value = focus
            card.layer.grab_focus.reset_mock()
            card.expire_entry()
            self.assertEqual(card.layer.grab_focus.call_count, int(focused))

    def test_open_draft_restores_entry_focus(self):
        card = self.card
        card.entry.get_text.return_value = "Taslak"
        card.render()
        card.close()
        card.layer.target = 0
        card.entry.grab_focus.reset_mock()
        card.open()
        self.assertTrue(card.entry_open)
        card.entry.grab_focus.assert_called_once()
        card.entry.get_text.return_value = ""
        card.entry_changed()
        self.assertTrue(card.entry_timer)
        card.layer.get_root.return_value.get_focus.return_value = None
        card.entry_timeout()
        self.assertFalse(card.entry_open)

    def test_typing_during_voice_thinking_does_not_create_hidden_draft(self):
        card = self.card
        card.voice_state = "thinking"
        card.render()
        with mock.patch.object(repository.Gdk, "keyval_to_unicode", return_value=ord("ş")), \
                mock.patch.object(repository.Gdk, "ModifierType", CONTROL_MASK=4, ALT_MASK=8, SUPER_MASK=64):
            self.assertFalse(card.key_pressed(ord("ş")))
        card.entry.set_text.assert_not_called()
        self.assertFalse(card.entry_requested)

    def test_modified_confirmation_keys_do_not_activate_actions(self):
        card = self.card
        card.state = "unsure"
        card.buttons = [mock.Mock()]
        card.reply = dict(alternatives=[dict(tool="ses")])
        with mock.patch.multiple(repository.Gdk, KEY_1=49, KEY_3=51, KEY_Escape=27), \
                mock.patch.object(repository.Gdk, "ModifierType", CONTROL_MASK=4, ALT_MASK=8, SUPER_MASK=64):
            for modifier in (4, 8, 64):
                self.assertFalse(card.key_pressed(49, modifier))
        card.buttons[0].emit.assert_not_called()

    def test_typing_reveals_entry_without_stealing_shortcuts(self):
        card = self.card
        card.render()
        with mock.patch.object(repository.Gdk, "keyval_to_unicode", return_value=ord("ş")), \
                mock.patch.object(repository.Gdk, "ModifierType", CONTROL_MASK=4, ALT_MASK=8, SUPER_MASK=64):
            self.assertFalse(card.key_pressed(ord("ş"), 4))
            self.assertFalse(card.entry.get_visible())
            self.assertTrue(card.key_pressed(ord("ş")))
        card.entry.set_text.assert_called_once_with("ş")
        self.assertTrue(card.entry.get_visible())

    def test_voice_events_classes_and_stale_stream(self):
        card = self.card
        card.mic = card.dot = mock.Mock()
        card.voice = stream = mock.Mock()
        card.open = mock.Mock()
        card.voice_event(stream, dict(event="connected"))
        card.layer.add_css_class.assert_any_call("voice-enabled")
        card.show_entry()
        stream.stop.assert_called_once()
        # A later explicit command-microphone session owns the voice events.
        card.voice = stream
        for event, state in ((dict(event="listening"), "listening"),
                             (dict(event="transcript", text="Saati söyle"), "listening"),
                             (dict(event="thinking"), "thinking"),
                             (dict(event="speaking", text="Saat on iki"), "speaking"),
                             (dict(event="spoken"), "idle")):
            card.voice_event(stream, event)
            self.assertEqual(card.state, state)
            card.layer.add_css_class.assert_any_call("agent-" + state)
            self.assertFalse(card.entry.get_visible())
            self.assertFalse(card.entry_requested)
        card.voice_event(stream, dict(event="wake"))
        card.voice_event(stream, dict(event="retry"))
        self.assertIsNone(card.voice_state)
        card.voice_event(stream, dict(event="disabled"))
        self.assertIsNone(card.voice)
        card.voice_event(stream, dict(event="speaking"))
        self.assertIsNone(card.voice_state)

    def test_microphone_visibility_follows_current_configuration(self):
        card = self.card
        card.mic = card.dot = mock.Mock()
        card.render()
        card.mic.set_visible.assert_called_with(False)
        card.address = home_assistant.Endpoint("127.0.0.1", 8765, Path("/unused-token"))
        card.render()
        card.mic.set_visible.assert_called_with(True)

    def test_repeated_wake_replaces_voice_deadline(self):
        card = self.card
        card.mic = card.dot = mock.Mock()
        card.voice = stream = mock.Mock()
        card.open = mock.Mock()
        card.voice_event(stream, dict(event="wake"))
        old_deadline = card.voice_deadline
        with mock.patch.object(repository.GLib, "source_remove") as remove:
            card.voice_event(stream, dict(event="wake"))
        remove.assert_called_once_with(old_deadline)

    def test_speech_notification_preserves_manual_confirmation(self):
        card = self.card
        card.voice = stream = mock.Mock()
        card.reply = dict(status="confirm")
        card.voice_event(stream, dict(event="speaking", text="Önce onay gerekli"))
        self.assertIsNone(card.voice_state)
        self.assertTrue(card.pending())

    def test_reduced_motion_meter_does_not_schedule_redraws(self):
        card = self.card
        card.voice = stream = mock.Mock()
        card.dot = mock.Mock()
        with mock.patch.object(home_agent, "animations", return_value=False):
            card.voice_event(stream, dict(event="level", level=.8))
        card.orb.queue_draw.assert_not_called()
        card.dot.queue_draw.assert_not_called()


    def test_all_styles_share_voice_and_entry_states(self):
        card = self.card
        card.status = mock.Mock()
        for style in home_agent.AGENT_STYLES:
            card.style = style
            for state in ('idle', 'listening', 'thinking', 'speaking'):
                card.voice_state = None if state == 'idle' else state
                card.render()
                self.assertEqual(card.state, state)
                card.layer.add_css_class.assert_any_call('agent-' + state)
                card.wave.set_visible.assert_called_with(state != 'idle' or style == 'd')
                card.status.set_label.assert_called_with({
                    'idle': 'Nasıl yardımcı olayım?', 'listening': 'Dinliyorum…',
                    'thinking': 'Düşünüyorum…', 'speaking': 'Konuşuyorum…'}[state])
                self.assertFalse(card.entry_open)
            card.voice_state = None
            card.render()
            card.show_entry()
            self.assertTrue(card.entry_open)
            card.expire_entry()

    def test_trigger_handoff_and_edge_visibility(self):
        card = self.card
        card.trigger = mock.Mock()
        card.edge = mock.Mock()
        for style in home_agent.AGENT_STYLES:
            card.style = style
            card.layer.get_visible.return_value = False
            card.open()
            card.top.set_visible.assert_called_with(False)
            card.trigger.set_opacity.assert_called_with(0)
            card.trigger.set_can_target.assert_called_with(False)
            card.edge.set_visible.assert_called_with(style == 'b')
            card.hide_card()
            card.trigger.set_opacity.assert_called_with(1)
            card.edge.set_visible.assert_called_with(False)

    def test_overlay_layer_anchors_bar_space_and_keyboard_contract(self):
        card = self.card
        app, shell, window = mock.Mock(), mock.Mock(), mock.Mock()
        with mock.patch.object(repository.Gtk, "Window", return_value=window):
            self.assertIs(card.attach_overlay(app, shell), window)
        shell.set_layer.assert_called_once_with(window, shell.Layer.OVERLAY)
        self.assertEqual(shell.set_anchor.call_args_list, [
            mock.call(window, shell.Edge.TOP, True), mock.call(window, shell.Edge.RIGHT, False)])
        shell.set_exclusive_zone.assert_called_once_with(window, 0)
        shell.set_keyboard_mode.assert_called_once_with(window, shell.KeyboardMode.ON_DEMAND)
        shell.set_margin.assert_any_call(window, shell.Edge.TOP, 12)
        shell.set_margin.assert_any_call(window, shell.Edge.RIGHT, 0)
        window.set_child.assert_called_once_with(card.layer)
        window.present.assert_not_called()

    def test_overlay_open_render_and_hide_preserve_external_focus(self):
        card = self.card
        card.overlay_window = mock.Mock()
        card.overlay_window.is_active.return_value = False
        card.layer.get_visible.return_value = False
        card.trigger = card.edge = mock.Mock()
        card.open()
        card.layer.get_visible.return_value = True
        card.render()
        card.focus_card()
        card.hide_card()
        card.overlay_window.set_visible.assert_any_call(True)
        card.overlay_window.set_visible.assert_called_with(False)
        card.overlay_window.present.assert_not_called()
        card.entry.grab_focus.assert_not_called()
        card.layer.grab_focus.assert_not_called()
        card.top.grab_focus.assert_not_called()
        self.assertTrue(all(not button.grab_focus.called for button in card.buttons))

    def test_overlay_click_explicitly_opens_and_focuses_composer(self):
        card = self.card
        card.overlay_window = mock.Mock()
        card.render()
        card.show_entry()
        self.assertTrue(card.entry_open)
        card.entry.grab_focus.assert_called_once()

    def test_overlay_all_styles_keep_top_position_without_screen_edge(self):
        card = self.card
        card.overlay_window = mock.Mock()
        card.header = card.controls = card.status = card.mic = card.panel = mock.Mock()
        card.dot = mock.Mock()
        card.edge = mock.Mock()
        for style in home_agent.AGENT_STYLES:
            card.apply_style(style)
            card.layer.set_valign.assert_called_with(repository.Gtk.Align.START)
            card.layer.set_margin_top.assert_called_with(0)
            card.layer.set_margin_bottom.assert_called_with(0)
            card.edge.set_visible.assert_called_with(False)
            card.orb.set_content_width.assert_called_with(home_agent.AGENT_STYLES[style]["orb"])

    def test_overlay_idle_timeout_hides_but_busy_voice_and_confirmation_wait(self):
        card = self.card
        card.overlay_window = mock.Mock()
        card.close = mock.Mock()
        for busy, voice, reply in ((True, None, None), (False, "listening", None),
                                   (False, None, {"status": "confirm"}), (False, None, None)):
            card.busy, card.voice_state, card.reply = busy, voice, reply
            card.schedule_dismiss()
            callback = repository.GLib.timeout_add.call_args.args[1]
            callback()
            self.assertEqual(card.close.call_count, int(not busy and not voice and not reply))

    def test_overlay_completion_schedules_short_dismissal(self):
        card = self.card
        card.overlay_window = mock.Mock()
        card.finish(dict(status="done", message="Tamamlandı"))
        self.assertEqual(repository.GLib.timeout_add.call_args.args[0], 4000)
        card.close()
        self.assertEqual(card.dismiss_timer, 0)

    def test_global_shortcut_available_in_both_sway_modes(self):
        config = (image / "mkosi.extra/usr/share/corridor/sway.conf").read_text()
        binding = "bindsym --inhibited --no-repeat Ctrl+Mod4+j exec gapplication action org.corridor.Home show-agent"
        default, passthrough = config.split("mode corridor-pass-through {", 1)
        self.assertIn(binding, default)
        self.assertIn(binding, passthrough)
        self.assertIn('no_focus [app_id="^org[.]corridor[.]Home$"]', config)


class WakeTests(CardCase):
    address = None

    def setUp(self):
        super().setUp()
        card = self.prepare_layer()
        card.composer = mock.Mock()
        card.composer.get_child_revealed.return_value = False
        card.address = home_assistant.Endpoint("127.0.0.1", 8765, Path("/unused-token"))
        card.mic = card.dot = mock.Mock()
        card.style = "a"
        card.edge = mock.Mock()
        card.trigger = mock.Mock()
        card.get_visible.return_value = False
        card.layer.get_visible.return_value = False

    def test_default_off_never_starts_microphone(self):
        with mock.patch.object(home_agent.home_voice, "Stream") as stream:
            self.card.ensure_wake()
            self.card.visibility_changed()
        stream.assert_not_called()
        self.assertIsNone(self.card.voice)

    def test_enabled_starts_hidden_and_survives_visibility_changes(self):
        card = self.card
        card.wake_enabled = True
        card.offline = True
        with mock.patch.object(home_agent.home_voice, "Stream") as stream:
            card.ensure_wake()
            card.ensure_wake()
            card.visibility_changed()
        stream.assert_called_once()
        stream.return_value.start.assert_called_once()
        stream.return_value.stop.assert_not_called()
        card.top.set_visible.assert_called_with(True)

    def test_wake_opens_all_styles_and_idle_hides_without_stopping(self):
        card = self.card
        card.wake_enabled = True
        card.voice = stream = mock.Mock()
        for style in home_agent.AGENT_STYLES:
            card.style = style
            card.offline = True
            card.layer.get_visible.return_value = False
            card.voice_event(stream, dict(event="wake"))
            card.layer.set_visible.assert_called_with(True)
            self.assertEqual(card.state, "listening")
            self.assertTrue(card.wake_session)
            card.voice_event(stream, dict(event="idle", reason="timeout"))
            card.layer.set_visible.assert_called_with(False)
            self.assertFalse(card.wake_session)
            self.assertIsNone(card.voice_state)
        stream.stop.assert_not_called()

    def test_wake_overlay_survives_hidden_home_without_keyboard_focus(self):
        card = self.card
        card.overlay_window = mock.Mock()
        card.overlay_window.is_active.return_value = False
        card.wake_enabled = True
        card.voice = stream = mock.Mock()
        card.voice_event(stream, dict(event="wake"))
        card.overlay_window.set_visible.assert_called_with(True)
        card.layer.get_visible.return_value = True
        card.voice_event(stream, dict(event="partial", text="Pili göster"))
        self.assertEqual(card.command, "Pili göster")
        self.assertEqual(card.state, "listening")
        card.entry.grab_focus.assert_not_called()
        card.layer.grab_focus.assert_not_called()
        card.voice_event(stream, dict(event="idle", reason="timeout"))
        card.overlay_window.set_visible.assert_called_with(False)
        stream.stop.assert_not_called()

    def test_client_timeout_reconnects_and_ignores_stale_events(self):
        card = self.card
        card.wake_enabled = True
        card.voice = old = mock.Mock()
        card.voice_event(old, dict(event="wake"))
        expired = repository.GLib.timeout_add.call_args.args[1]
        with mock.patch.object(home_agent.home_voice, "Stream") as stream:
            expired()
        old.stop.assert_called_once()
        stream.return_value.start.assert_called_once()
        self.assertFalse(card.wake_session)
        card.voice_event(old, dict(event="wake"))
        self.assertIsNone(card.voice_state)
        card.layer.set_visible.assert_called_with(False)

    def test_retry_hides_card_keeps_stream_and_privacy(self):
        card = self.card
        card.wake_enabled = True
        card.voice = stream = mock.Mock()
        card.voice_event(stream, dict(event="wake"))
        card.voice_event(stream, dict(event="retry"))
        stream.stop.assert_not_called()
        card.layer.set_visible.assert_called_with(False)
        card.top.set_visible.assert_called_with(True)

    def test_disabled_hides_without_a_restart_loop(self):
        card = self.card
        card.wake_enabled = True
        card.voice = stream = mock.Mock()
        card.voice_event(stream, dict(event="wake"))
        with mock.patch.object(home_agent.home_voice, "Stream") as stream_type:
            card.voice_event(stream, dict(event="disabled"))
        stream_type.assert_not_called()
        stream.stop.assert_called_once()
        card.layer.set_visible.assert_called_with(False)
        self.assertIsNone(card.voice)

    def test_completed_command_hides_and_returns_to_wake(self):
        card = self.card
        card.wake_enabled = True
        card.voice = stream = mock.Mock()
        card.voice_event(stream, dict(event="wake"))
        card.voice_event(stream, dict(event="thinking"))
        card.voice_event(stream, dict(event="text", text="Saat kaç?"))
        reply = fixture.reply("done", "Saat 12", result="12:00", dry_run=True)
        card.voice_event(stream, dict(event="decision", card=reply))
        card.layer.set_visible.assert_called_with(False)
        self.assertFalse(card.wake_session)
        self.assertIsNone(card.voice_state)
        stream.stop.assert_not_called()

    def test_confirmation_stays_visible_and_ignores_new_wake(self):
        card = self.card
        card.wake_enabled = True
        card.voice = stream = mock.Mock()
        card.voice_event(stream, dict(event="wake"))
        card.voice_event(stream, dict(event="thinking"))
        card.voice_event(stream, dict(event="text", text="Dosyayı sil"))
        # Preserve a manual confirmation rather than hiding or answering it by voice.
        with mock.patch.object(card, "accept", side_effect=lambda reply: card.finish(reply)):
            reply = fixture.reply("confirm", "Onay gerekli", dry_run=True, plan=[])
            card.voice_event(stream, dict(event="decision", card=reply))
        self.assertTrue(card.pending())
        card.layer.set_visible.assert_called_with(True)
        card.voice_event(stream, dict(event="wake"))
        card.voice_event(stream, dict(event="idle"))
        self.assertTrue(card.pending())
        stream.stop.assert_not_called()

    def test_reconnect_uses_bounded_backoff_without_capture(self):
        notify = mock.Mock()
        capture = mock.Mock()
        stream = home_agent.home_voice.Stream(self.card.address, notify, source=capture)
        waits = []
        def wait(delay):
            waits.append(delay)
            if len(waits) == 8:
                stream.stopped.set()
        with mock.patch.object(stream, "session", side_effect=ConnectionRefusedError), \
                mock.patch.object(stream.stopped, "wait", side_effect=wait):
            stream.run()
        self.assertEqual(waits, [1, 2, 4, 8, 16, 32, 60, 60])
        capture.assert_not_called()
        self.assertTrue(all(call.args == ({"event": "retry"},) for call in notify.call_args_list))

    def test_setting_persists_and_turning_off_stops_stream(self):
        card = self.card
        with tempfile.TemporaryDirectory() as work, mock.patch.dict(os.environ, XDG_CONFIG_HOME=work), \
                mock.patch.object(home_agent.home_voice, "Stream") as stream:
            self.assertFalse(home_agent.wake_enabled())
            card.change_wake(True)
            self.assertTrue(home_agent.wake_enabled())
            stream.return_value.start.assert_called_once()
            card.change_wake(False)
            stream.return_value.stop.assert_called_once()
            self.assertFalse(home_agent.wake_enabled())
            home_agent.wake_preference_path().write_text("invalid")
            self.assertFalse(home_agent.wake_enabled())


class StylePreferenceTests(unittest.TestCase):
    def test_style_file_and_safe_fallback(self):
        with tempfile.TemporaryDirectory() as work, mock.patch.dict(os.environ, XDG_CONFIG_HOME=work):
            path = Path(work)/'corridor/agent-style'
            self.assertEqual(home_agent.agent_style(), 'a')
            path.parent.mkdir()
            for value, expected in [('a', 'a'), ('b', 'b'), ('c', 'c'), ('d', 'd'),
                                    (' B\n', 'b'), ('unknown', 'a'), ('', 'a')]:
                path.write_text(value)
                self.assertEqual(home_agent.agent_style(), expected)
            path.write_bytes(b'\xff')
            self.assertEqual(home_agent.agent_style(), 'a')


class StyleSelectorTests(unittest.TestCase):
    class Widget:
        def __init__(self):
            self.parent = None
            self.children = []
            self.queue_draw = mock.Mock()
            self.set_orientation = mock.Mock()
            self.set_content_width = mock.Mock()
            self.set_content_height = mock.Mock()

        def get_parent(self):
            return self.parent

        def append(self, child):
            assert child.parent is None, "Widget is already parented"
            self.children.append(child)
            child.parent = self

        def remove(self, child):
            self.children.remove(child)
            child.parent = None

        def insert_child_after(self, child, sibling):
            self.append(child)
            self.children.remove(child)
            self.children.insert(self.children.index(sibling) + 1, child)

    class Toggle:
        def __init__(self, **_):
            self.active = False
            self.group = [self]
            self.callbacks = []

        def get_active(self):
            return self.active

        def set_active(self, value):
            if self.active == value:
                return
            if value:
                for peer in self.group:
                    if peer is not self:
                        peer.set_active(False)
            self.active = value
            for callback, args in self.callbacks:
                callback(self, *args)

        def set_group(self, peer):
            self.group = peer.group
            self.group.append(self)

        def connect(self, signal, callback, *args):
            if signal == "toggled":
                self.callbacks.append((callback, args))
            return len(self.callbacks)

        def set_sensitive(self, value):
            pass

    def setUp(self):
        self.card = object.__new__(AgentCard)
        card = self.card
        card.style = "a"
        card.layer = mock.Mock()
        card.layer.get_visible.return_value = True
        card.edge = mock.Mock()
        card.render = mock.Mock()
        card.reply = {"status": "confirm", "message": "Pending action"}
        card.busy = True
        card.panel, card.header, card.controls = (self.Widget() for _ in range(3))
        card.orb, card.wave, card.status, card.mic = (self.Widget() for _ in range(4))
        card.panel.append(card.header)
        card.arrange_style()
        self.settings = object.__new__(home_settings.Settings)
        self.settings.change_agent_style = card.apply_style
        self.settings.change_mode = None
        self.settings.change_wake = mock.Mock()
        self.settings.syncing = False
        self.settings.preferences = {"agent_visible": True}
        self.settings.page_layout = self.settings.section = mock.Mock()

    def build_selector(self):
        with mock.patch.object(repository.Gtk, "CheckButton", side_effect=self.Toggle), \
                mock.patch.object(home_agent.home_assistant, "configuration", return_value=None):
            self.settings.agent_page(mock.Mock())
        self.settings.agent_notice = mock.Mock()

    def test_wake_switch_applies_and_restores_after_save_failure(self):
        with tempfile.TemporaryDirectory() as work, mock.patch.dict(os.environ, XDG_CONFIG_HOME=work):
            self.build_selector()
            switch = mock.Mock()
            switch.get_active.return_value = True
            self.settings.select_wake(switch)
            self.settings.change_wake.assert_called_once_with(True)
            self.settings.change_wake.side_effect = OSError
            self.settings.select_wake(switch)
            switch.set_active.assert_called_once_with(False)
            self.assertFalse(self.settings.syncing)

    def test_selector_persists_and_applies_every_layout_immediately(self):
        with tempfile.TemporaryDirectory() as work, mock.patch.dict(os.environ, XDG_CONFIG_HOME=work):
            self.build_selector()
            path = Path(work) / "corridor/agent-style"
            self.assertFalse(path.exists())
            self.assertTrue(self.settings.agent_style_buttons["a"].get_active())
            original_reply = self.card.reply
            for style in ("b", "c", "d", "a", "d", "b"):
                self.settings.agent_style_buttons[style].set_active(True)
                self.assertEqual(path.read_text(), style + "\n")
                self.assertEqual(home_agent.agent_style(), style)
                self.assertEqual(self.card.style, style)
                self.card.layer.add_css_class.assert_called_with("agent-style-" + style)
                for key in home_agent.AGENT_STYLES:
                    self.card.layer.remove_css_class.assert_any_call("agent-style-" + key)
                geometry = home_agent.AGENT_STYLES[style]
                self.card.layer.set_margin_top.assert_called_with(geometry["top"])
                self.card.layer.set_margin_bottom.assert_called_with(geometry["bottom"])
                self.card.layer.set_valign.assert_called_with(
                    repository.Gtk.Align.END if style == "d" else repository.Gtk.Align.START)
                self.card.orb.set_content_width.assert_called_with(geometry["orb"])
                self.card.orb.set_content_height.assert_called_with(geometry["orb"])
                self.card.edge.set_visible.assert_called_with(style == "b")
                expected = ([self.card.orb, self.card.wave, self.card.status, self.card.mic] if style == "d"
                            else [self.card.orb, self.card.status, self.card.wave, self.card.mic] if style == "c"
                            else [self.card.orb, self.card.controls])
                self.assertEqual(self.card.header.children, expected)
                self.assertIs(self.card.wave.parent, self.card.header if geometry["horizontal"] else self.card.panel)
                self.assertIs(self.card.reply, original_reply)
                self.assertTrue(self.card.busy)
                self.assertIsNone(self.card.layer.texture)
                self.assertEqual(len(list(path.parent.iterdir())), 1)

    def test_invalid_preference_selects_and_applies_a(self):
        with tempfile.TemporaryDirectory() as work, mock.patch.dict(os.environ, XDG_CONFIG_HOME=work):
            path = Path(work) / "corridor/agent-style"
            path.parent.mkdir()
            path.write_text("invalid")
            self.build_selector()
            self.assertTrue(self.settings.agent_style_buttons["a"].get_active())
            self.card.apply_style("invalid")
            self.assertEqual(self.card.style, "a")
            self.card.layer.add_css_class.assert_called_with("agent-style-a")
            self.card.layer.get_visible.return_value = False
            self.card.apply_style("b")
            self.card.edge.set_visible.assert_called_with(False)

    def test_write_failure_restores_selection_and_keeps_live_style(self):
        with tempfile.TemporaryDirectory() as work, mock.patch.dict(os.environ, XDG_CONFIG_HOME=work):
            self.build_selector()
            with mock.patch.object(home_settings, "save_agent_style", side_effect=OSError("Read only")):
                self.settings.agent_style_buttons["c"].set_active(True)
            self.assertTrue(self.settings.agent_style_buttons["a"].get_active())
            self.assertFalse(self.settings.agent_style_buttons["c"].get_active())
            self.assertEqual(self.card.style, "a")
            self.card.render.assert_not_called()
            self.assertFalse((Path(work) / "corridor/agent-style").exists())

    def test_invalid_save_preserves_previous_file(self):
        with tempfile.TemporaryDirectory() as work, mock.patch.dict(os.environ, XDG_CONFIG_HOME=work):
            home_agent.save_agent_style("d")
            with self.assertRaises(ValueError):
                home_agent.save_agent_style("invalid")
            self.assertEqual(home_agent.agent_style(), "d")


class AgentTests(CardCase):
    @classmethod
    def setUpClass(cls):
        cls.agent = RecordingAgent()
        try:
            server = fixture.MockServer(("127.0.0.1", 0))
        except PermissionError:
            print("Loopback TCP blocked; testing HTTP with an in-memory transport.", file=sys.stderr)
            cls.port = 8765
            cls.offline_address = "http://127.0.0.1:8766"
            def connect(connection):
                if connection.port != cls.port:
                    raise ConnectionRefusedError
                connection.sock = InMemoryHTTP(cls.agent, connection.timeout)

            transport = mock.patch.object(http.client.HTTPConnection, "connect", connect)
            transport.start()
            cls.addClassCleanup(transport.stop)
        else:
            cls.port = server.server_port
            server.agent = cls.agent
            thread = threading.Thread(target=server.serve_forever)
            thread.start()
            cls.addClassCleanup(server.server_close)
            cls.addClassCleanup(thread.join)
            cls.addClassCleanup(server.shutdown)
            offline = socket.socket()
            offline.bind(("127.0.0.1", 0))
            cls.offline_address = f"http://127.0.0.1:{offline.getsockname()[1]}"
            cls.addClassCleanup(offline.close)
        cls.address = f"http://127.0.0.1:{cls.port}"

    def setUp(self):
        super().setUp()
        self.agent.calls.clear()

    def test_confirmation_focus_target_and_explicit_action(self):
        card = self.prepare_layer()
        path = "/Belgeler/" + "uzun/" * 80 + "Rapor.pdf"
        card.command = "Dosyayı sil"
        card.reply = fixture.reply("confirm", "Silinsin mi?", "dosya_sil", args={"path": path})
        with mock.patch.object(repository.Gtk, "Button", side_effect=[mock.Mock(), mock.Mock()]) as button:
            card.render()
            self.assertEqual(button.call_args_list, [mock.call(label="Vazgeç"), mock.call(label="Dosyayı sil")])
        card.buttons[0].grab_focus.assert_called_once()
        card.buttons[1].grab_focus.assert_not_called()
        self.assertIn("path · " + path, [call.kwargs["label"] for call in repository.Gtk.Label.call_args_list])
        self.assertFalse(self.agent.calls)

    def test_choice_keyboard_and_escape(self):
        card = self.prepare_layer()
        card.state = "unsure"
        card.buttons = [mock.Mock() for _ in range(3)]
        keys = dict(KEY_1=49, KEY_3=51, KEY_Escape=27, KEY_Up=100, KEY_Down=101,
                    KEY_Left=102, KEY_Right=103)
        with mock.patch.multiple(repository.Gdk, **keys):
            self.assertTrue(card.key_pressed(50))
            card.buttons[1].emit.assert_called_once_with("clicked")
            self.assertTrue(card.key_pressed(101))
            card.buttons[1].grab_focus.assert_called_once()
            card.state = "confirm"
            self.assertFalse(card.key_pressed(50))
            card.entry.get_text.return_value = ""
            card.get_mapped = mock.Mock(return_value=False)
            self.assertTrue(card.key_pressed(27))
            card.layer.set_visible.assert_called_once_with(False)

    def test_motion_only_while_open_online_and_enabled(self):
        card = self.prepare_layer()
        card.state = "idle"
        card.sync_motion()
        card.orb.add_tick_callback.assert_not_called()
        card.layer.get_mapped.return_value = True
        with mock.patch.object(home_agent, "animations", return_value=True) as motion:
            card.orb.add_tick_callback.return_value = 7
            card.sync_motion()
            card.orb.add_tick_callback.assert_called_once()
            motion.return_value = False
            card.sync_motion()
            card.orb.remove_tick_callback.assert_called_once_with(7)
            motion.return_value = True
            card.state = "offline"
            card.sync_motion()
            card.orb.add_tick_callback.assert_called_once()

    def test_health_done_and_unicode_long_input(self):
        self.card.start("/health")
        self.complete()
        self.assertFalse(self.card.offline)
        command = "gpu " + "yükünü görüntüler misin? İıŞşÖöÇç " * 1200
        reply = self.ask(command)
        self.assertEqual((reply["status"], reply["tool"]), ("done", "gpu_bilgi"))
        self.assertIn("%42", reply["result"])
        self.assertEqual(self.agent.calls, [("/ask", command.strip())])
        self.assertEqual(self.card.history[0][0], command.strip())

    def test_confirm_requires_explicit_approval_and_records_denial(self):
        for approve, status in ((False, "rejected"), (True, "done")):
            reply = self.ask("şu dosyayı sil")
            self.assertTrue(reply["dangerous"])
            self.assertTrue(reply["needs_confirm"])
            self.assertEqual(reply["status"], "confirm")
            self.assertIsNone(reply["result"])
            self.assertEqual(self.agent.calls[-1], ("/ask", "şu dosyayı sil"))
            self.card.submit()
            self.card.decide("/choose", tool="dosya_sil")
            self.assertFalse(self.card.busy)
            if approve:
                self.card.decide("/confirm", approve=True)
                self.card.decide("/confirm", approve=True)
            else:
                self.assertTrue(self.card.escape())
            self.complete()
            self.assertEqual(self.card.reply["status"], status)
            self.assertEqual(self.agent.calls[-1], ("/confirm", {"id": reply["id"], "approve": approve}))
        self.assertEqual(len(self.agent.calls), 4)
        self.assertEqual(len(self.card.history), 2)

    def test_unsure_chooses_by_id_and_dangerous_choice_needs_confirmation(self):
        for tool, status in (("hava_bilgi", "done"), ("dosya_sil", "confirm")):
            reply = self.ask("bunu göster")
            self.assertEqual(reply["status"], "unsure")
            self.assertLess(reply["confidence"], .7)
            self.card.decide("/choose", tool="bilinmeyen")
            self.assertFalse(self.card.busy)
            self.card.decide("/choose", tool=tool)
            self.complete()
            self.assertEqual(self.agent.calls[-1], ("/choose", {"id": reply["id"], "tool": tool}))
            self.assertEqual(self.card.reply["status"], status)
        self.assertIsNone(self.card.reply["result"])
        self.assertEqual(len(self.card.history), 2)

    def test_rejected_escalated_and_error(self):
        for text, status in (("annemi ara", "rejected"), ("çok adım", "escalate"), ("hata", "error")):
            with self.subTest(status=status):
                reply = self.ask(text)
                self.assertEqual(reply["status"], status)
                self.assertTrue(reply["message"])
                self.assertFalse(self.card.offline)

    def test_unavailable_and_health_retry_never_resubmits(self):
        self.card.address = self.offline_address
        self.assertEqual(self.ask("gpu")["status"], "error")
        self.assertTrue(self.card.offline)
        self.card.address = self.address
        self.card.start("/health")
        self.complete()
        self.assertFalse(self.card.offline)
        self.assertEqual(self.agent.calls, [])
        self.assertEqual(len(self.card.history), 1)

    def test_http_timeout_and_late_reply_after_clear(self):
        with self.assertRaises(TimeoutError):
            AgentClient(self.address, timeout=.03).request("/ask", {"text": "gpu zaman aşımı"})
        self.submit("gpu zaman aşımı")
        self.card.clear_history()
        callback, args = self.callbacks.get(timeout=2)
        callback(*args)
        self.assertFalse(self.card.history)
        self.assertIsNone(self.card.reply)

    def test_ui_deadline_marks_offline_and_ignores_late_reply(self):
        self.submit("gpu zaman aşımı")
        milliseconds, expire = repository.GLib.timeout_add.call_args.args
        self.assertEqual(milliseconds, 20_000)
        self.assertFalse(expire())
        self.assertTrue(self.card.offline)
        self.assertFalse(self.card.busy)
        callback, args = self.callbacks.get(timeout=2)
        self.assertFalse(callback(*args))
        self.assertEqual(self.card.reply["status"], "error")
        self.assertEqual(len(self.card.history), 1)

    def test_history_limit_and_clear(self):
        for index in range(24):
            self.ask(f"gpu {index}")
        self.assertEqual([command for command, _ in self.card.history], [f"gpu {n}" for n in range(23, 3, -1)])
        self.card.clear_history()
        self.assertFalse(self.card.history)

    def test_rejects_unconfirmed_dangerous_completion_and_low_confidence_auto_result(self):
        for tool in DANGEROUS:
            data = fixture.reply("done", "", tool, result="Geçersiz")
            data["dangerous"] = False
            for path, payload in (("/ask", {"text": "test"}), ("/choose", {"id": data["id"], "tool": tool}),
                                  ("/confirm", {"id": data["id"], "approve": False})):
                with self.subTest(tool=tool, path=path), self.assertRaises(ValueError):
                    validate_reply(data, path, payload)
        with self.assertRaises(ValueError):
            validate_reply(fixture.reply("done", "", "gpu_bilgi", .6, result="Geçersiz"), "/ask", {"text": "gpu"})

    def test_url_preferences_accept_origins_and_reject_credentials_paths_and_bad_ports(self):
        self.assertTrue(valid_agent_url(self.address))
        self.assertTrue(valid_agent_url("https://[::1]:8765/"))
        for address in ("ftp://agent.local", "http://agent.local:0", "http://agent.local:65536",
                        "http://agent.local/ask", "http://user@agent.local", "http://[bogus]", ""):
            with self.subTest(address=address):
                self.assertFalse(valid_agent_url(address))


def line(data):
    return json.dumps(data, ensure_ascii=False).encode() + b"\n"


THINKING = line({"status": "thinking"})
HEALTH = line({"ok": True, "status": "idle", "dry_run": True})


class FakeDaemon(socketserver.StreamRequestHandler):
    def handle(self):
        req = json.loads(self.rfile.readline(8193))
        if req.pop("token", None) != self.server.token:
            self.wfile.write(line({"status": "rejected", "error": "unauthorized"}))
            return
        self.server.calls.append(req)
        reply = self.server.replies.get(timeout=2)
        try:
            if callable(reply):
                reply(self)
            else:
                self.wfile.write(reply)
        except OSError:
            pass


class MemorySocket:
    """Duplex fixture stream for sandboxes that also block socketpair I/O."""

    def __init__(self):
        self.incoming = queue.Queue()
        self.pending = b""
        self.timeout = None
        self.closed = False

    def settimeout(self, value):
        self.timeout = value

    def sendall(self, data):
        self.peer.incoming.put(bytes(data))

    def recv(self, size):
        if not self.pending:
            try:
                self.pending = self.incoming.get(timeout=self.timeout)
            except queue.Empty:
                raise TimeoutError from None
        data, self.pending = self.pending[:size], self.pending[size:]
        return data

    def makefile(self, *_args, **_kwargs):
        peer = self

        class Reader(io.RawIOBase):
            def readable(self):
                return True

            def readinto(self, buffer):
                data = peer.recv(len(buffer))
                buffer[:len(data)] = data
                return len(data)

        return io.BufferedReader(Reader())

    def shutdown(self, *_):
        self.incoming.put(b"")
        self.peer.incoming.put(b"")

    def close(self):
        if not self.closed:
            self.closed = True
            self.peer.incoming.put(b"")

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.close()


class ContextAndQuestionTests(CardCase):
    address = None

    def setUp(self):
        super().setUp()
        self.prepare_layer()
        self.card.composer = mock.Mock()
        self.card.composer.get_child_revealed.return_value = False

    def test_context_fullscreen_and_browser_ancestors(self):
        from home_agent_context import agent_context
        leaf = dict(focused=True, app_id="game", fullscreen_mode=0)
        parent = dict(fullscreen_mode=1, floating_nodes=[leaf])
        tree = dict(nodes=[dict(type="workspace", name="windows", nodes=[parent])])
        self.assertEqual(agent_context(tree, "windows"), (False, True))
        for app in ("brave-browser", "org.mozilla.firefox", "chromium", "firefox-esr"):
            leaf["app_id"] = app
            self.assertEqual(agent_context(tree, "windows"), (False, False))
        leaf.pop("app_id")
        leaf.update(window=12, window_properties={"class": "Brave-browser"})
        self.assertEqual(agent_context(tree, "windows"), (False, False))
        leaf["window_properties"]["class"] = "vlc"
        self.assertEqual(agent_context(tree, "windows"), (False, True))
        parent["fullscreen_mode"] = 0
        self.assertEqual(agent_context(tree, "windows"), (False, False))
        tree["nodes"][0]["name"] = "ultra"
        tree["nodes"].append(dict(type="workspace", name="zorin", nodes=[dict(fullscreen_mode=1)]))
        self.assertEqual(agent_context(tree, "ultra"), (False, False))
        self.assertEqual(agent_context({"nodes": []}, "ultra"), (True, False))

    def test_context_compact_restore_and_hidden_open(self):
        card = self.card
        card.style = "a"
        card.overlay_window = mock.Mock()
        card.overlay_shell = mock.Mock()
        card.header = card.controls = card.status = card.mic = card.panel = mock.Mock()
        card.scroll = card.edge = mock.Mock()
        card.dot = mock.Mock()
        card.set_context(False, False)
        card.orb.set_content_width.assert_called_with(48)
        card.actions.set_visible.assert_called_with(False)
        card.wave.set_visible.assert_called_with(False)
        for style, geometry in home_agent.AGENT_STYLES.items():
            card.apply_style(style)
            card.orb.set_content_width.assert_called_with(geometry["orb"] // 2)
        card.apply_style("a")
        card.set_context(False, True)
        card.open()
        card.overlay_window.set_visible.assert_called_with(False)
        card.set_context(True, False)
        card.orb.set_content_width.assert_called_with(96)
        card.overlay_shell.set_anchor.assert_called_with(card.overlay_window, card.overlay_shell.Edge.RIGHT, False)
        card.overlay_window.set_visible.assert_called_with(True)

    def begin_question(self):
        card = self.card
        card.address = home_assistant.Endpoint("127.0.0.1", 1234, Path("/tmp/token"), True, True)
        card.mic = card.dot = mock.Mock()
        card.scroll = mock.Mock()
        card.busy = True
        card.health = False
        card.running = threading.Event()
        card.open = mock.Mock()
        result = []
        worker = threading.Thread(target=lambda: result.append(card.ask_user("Hangi mail adresini kullanayım?", card.running)))
        worker.start()
        fn, args = self.callbacks.get(timeout=2)
        fn(*args)
        self.addCleanup(lambda: (card.cancel_question(), worker.join(timeout=2)))
        return card, worker, result

    def test_question_typed_resumes_same_worker(self):
        with mock.patch.object(home_agent.home_voice, "Stream") as stream:
            card, worker, result = self.begin_question()
            self.assertFalse(stream.call_args.kwargs["wake"])
            self.assertTrue(card.entry_open)
            card.entry.get_text.return_value = "test@example.org"
            card.submit()
            worker.join(timeout=2)
            self.assertEqual(result, ["test@example.org"])
            self.assertTrue(card.busy)
            self.assertIsNone(card.question)
            stream.return_value.stop.assert_called_once()

    def test_question_voice_partial_and_final_without_plan(self):
        with mock.patch.object(home_agent.home_voice, "Stream") as stream:
            card, worker, result = self.begin_question()
            voice = stream.return_value
            card.voice_event(voice, dict(event="partial", text="test at"))
            self.assertEqual(card.question_heard, "test at")
            card.voice_event(voice, dict(event="text", text="test@example.org"))
            worker.join(timeout=2)
            self.assertEqual(result, ["test@example.org"])
            card.voice_event(voice, dict(event="decision", card={}))
            self.assertTrue(card.busy)

    def test_question_escape_timeout_and_spoken_cancel(self):
        for action in (lambda c: c.escape(), lambda c: c.question_expired(),
                       lambda c: c.voice_event(c.voice, dict(event="idle", reason="cancelled"))):
            with mock.patch.object(home_agent.home_voice, "Stream"):
                card, worker, result = self.begin_question()
                action(card)
                worker.join(timeout=2)
                self.assertEqual(result, [None])
                self.assertIsNone(card.question)
                self.assertEqual(card.state, "cancelled")

    def test_question_cancelled_before_ui_callback_never_listens(self):
        with mock.patch.object(home_agent.home_voice, "Stream") as stream:
            card = self.card
            cancel = threading.Event()
            cancel.set()
            worker = threading.Thread(target=card.ask_user, args=("Adres?", cancel))
            worker.start()
            fn, args = self.callbacks.get(timeout=2)
            fn(*args)
            worker.join(timeout=2)
            stream.assert_not_called()
            self.assertIsNone(card.question)


class TcpTests(CardCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        try:
            self.server = socketserver.TCPServer(("127.0.0.1", 0), FakeDaemon)
        except PermissionError:
            # Exercise the same handlers/framing/authentication in memory
            # when the sandbox cannot open a listening fixture socket.
            self.server = types.SimpleNamespace(server_address=("127.0.0.1", 8765),
                serve_forever=lambda *_: None, server_close=lambda: None, shutdown=lambda: None)
            workers = []

            def connect(address, timeout=None, **_kwargs):
                if address != self.server.server_address:
                    raise ConnectionRefusedError
                client, peer = MemorySocket(), MemorySocket()
                client.peer, peer.peer = peer, client
                client.settimeout(timeout)

                def serve():
                    with peer:
                        FakeDaemon(peer, ("127.0.0.1", 0), self.server)

                worker = threading.Thread(target=serve, daemon=True)
                workers.append(worker)
                worker.start()
                return client

            select_real = home_assistant.select.select

            def select_ready(readers, writers, errors, timeout=None):
                if len(readers) != 1 or not isinstance(readers[0], MemorySocket):
                    return select_real(readers, writers, errors, timeout)
                stream = readers[0]
                with stream.incoming.not_empty:
                    if not stream.pending and not stream.incoming._qsize():
                        stream.incoming.not_empty.wait(timeout)
                    ready = bool(stream.pending or stream.incoming._qsize())
                return (readers if ready else [], [], [])

            self.enterContext(mock.patch.object(home_assistant.select, "select", select_ready))
            self.enterContext(mock.patch.object(home_assistant.socket, "create_connection", connect))
            self.addCleanup(lambda: [worker.join(timeout=3) for worker in workers])
        self.server.token = "a" * 64
        self.server.calls = []
        self.server.replies = queue.Queue()
        thread = threading.Thread(target=self.server.serve_forever, args=(.01,))
        thread.start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(thread.join)
        self.addCleanup(self.server.shutdown)
        self.path = self.root / "token"
        self.path.write_text(self.server.token + "\n")
        self.path.chmod(0o600)
        self.address = home_assistant.Endpoint(*self.server.server_address, self.path)
        super().setUp()
        self.card.checked = True
        self.prepare_layer()

    def respond(self, status, **kw):
        card = fixture.reply(status, "Önizleme", request_id="1" * 32, dry_run=True, **kw)
        self.server.replies.put(line(card) if self.card.pending() else THINKING + line(card))

    def activate_real(self):
        self.enterContext(mock.patch.dict(os.environ, PATH=str(self.root), XDG_STATE_HOME=str(self.root)))
        self.card.address = home_assistant.Endpoint(*self.server.server_address, self.path, execute=True)
        self.card.consumed = deque(maxlen=128)
        self.card.entry.get_text.return_value = ""

    def process(self):
        fn, args = self.callbacks.get(timeout=2)
        self.assertFalse(fn(*args))

    def test_goose_progress_and_local_receipt(self):
        self.activate_real()
        self.card.address = home_assistant.Endpoint(*self.server.server_address, self.path, True, True)
        seen = []
        uid = "a" * 32

        def exchange(hat):
            base = dict(id=uid, dry_run=True)
            hat.wfile.write(THINKING + line(dict(base, status="agent")))
            seen.append(json.loads(hat.rfile.readline()))
            hat.wfile.write(line(dict(base, status="tool", step=1, tool="pil_bilgi", args={})))
            seen.append(json.loads(hat.rfile.readline()))
            hat.wfile.write(line(dict(base, status="done", error=None)))

        self.server.replies.put(exchange)
        with mock.patch.object(home_agent.home_tools, "run_tool", return_value=dict(
                ok=True, code="ok", message="Pil %60")) as run:
            self.submit("Önce pili kontrol et, %20 altındaysa parlaklığı %40 yap")
            self.process()
            self.assertIn("düşünüyor", self.card.progress)
            self.process()
            self.assertIn("1. adım", self.card.progress)
            self.process()
            self.assertIn("Pil %60", self.card.progress)
            self.process()
            self.assertEqual(self.card.state, "done")
            self.assertEqual(self.card.reply["result"], "1. Pil %60")
            self.assertTrue(self.server.calls[0]["agent"])
            self.assertIn("pil_bilgi", seen[0]["tools"])
            self.assertEqual(seen[1], dict(op="observation", id=uid, step=1, tool="pil_bilgi",
                                           code="ok", data="Pil %60 · Koşul doğrulanmadı, başka araç çağırma."))
            run.assert_called_once()

    def test_goose_question_answer_then_mail_receipt(self):
        self.activate_real()
        self.card.address = home_assistant.Endpoint(*self.server.server_address, self.path, True, True)
        seen = []
        uid = "c" * 32

        def exchange(hat):
            base = dict(id=uid, dry_run=True)
            hat.wfile.write(THINKING + line(dict(base, status="agent")))
            seen.append(json.loads(hat.rfile.readline()))
            hat.wfile.write(line(dict(base, status="tool", step=1, tool="kullaniciya_sor", args={"soru": "Hangi adres?"})))
            seen.append(json.loads(hat.rfile.readline()))
            hat.wfile.write(line(dict(base, status="tool", step=2, tool="mail_taslagi", args={
                "kime": "test@example.org", "konu": "Selam", "govde": "Merhaba"})))
            seen.append(json.loads(hat.rfile.readline()))
            hat.wfile.write(line(dict(base, status="done", error=None)))

        self.server.replies.put(exchange)
        with mock.patch.object(self.card, "ask_user", return_value="test@example.org") as ask, mock.patch.object(
                home_agent.home_tools, "run_tool", return_value=dict(ok=True, code="ok", message="Taslak açıldı.")) as run:
            self.submit("Mail taslağı hazırla")
            for _ in range(5):
                self.process()
            self.assertEqual(self.card.state, "done")
            self.assertEqual(seen[1]["data"], "test@example.org")
            self.assertEqual(seen[2]["code"], "ok")
            ask.assert_called_once()
            run.assert_called_once()
            self.assertEqual(run.call_args.args[1]["kime"], "test@example.org")
            self.assertEqual(len(self.server.calls), 1)

    def test_goose_voice_handoff_and_dur(self):
        self.activate_real()
        card = self.card
        card.address = home_assistant.Endpoint(*self.server.server_address, self.path, True, True)
        card.mic = card.dot = mock.Mock()
        card.voice = stream = mock.Mock()
        closed = threading.Event()

        def wait(hat):
            hat.wfile.write(THINKING + line(dict(status="agent", id="b" * 32, dry_run=True)))
            hat.rfile.readline()
            if not hat.rfile.read(1):
                closed.set()

        self.server.replies.put(wait)
        reply = fixture.reply("rejected", "Plan yok", request_id="2" * 32, dry_run=True, agent_route=True)
        for event in [dict(event="wake"), dict(event="thinking"), dict(event="text", text="Önce pili göster"),
                      dict(event="decision", card=reply)]:
            card.voice_event(stream, event)
        self.process()
        self.assertEqual(self.server.calls[0]["source"], "heard")
        self.assertTrue(card.busy)
        card.voice_event(stream, dict(event="wake"))
        card.voice_event(stream, dict(event="idle", reason="cancelled"))
        self.assertTrue(closed.wait(2))
        self.process()
        self.assertEqual(card.state, "cancelled")

    def test_real_typed_once_and_no_confirmation(self):
        self.activate_real()
        step = dict(tool="ses_kapat_ac", args={"sessiz": True})
        card = self.card
        with mock.patch.object(home_agent.home_tools, "run_tool", return_value=dict(
                ok=True, code="ok", message="Ses kapalı.")) as run:
            self.respond("confirm", **step, plan=[step], **{"exec": "client"})
            self.submit("sesi kapat")
            card.submit()
            self.process()
            self.assertEqual(card.state, "thinking")
            self.assertFalse(card.pending())
            self.process()
            self.assertEqual(card.state, "done")
            self.assertEqual(card.reply["message"], "Çalıştırıldı")
            self.assertEqual(card.reply["result"], "Ses kapalı.")
            self.respond("confirm", **step, plan=[step], **{"exec": "client"})
            self.assertEqual(self.ask("tekrar")["status"], "rejected")
            run.assert_called_once()
            self.assertEqual([r["op"] for r in self.server.calls], ["ask", "ask"])

    def test_real_voice_runs_locally_and_rejects_legacy(self):
        self.activate_real()
        card = self.card
        card.mic = card.dot = mock.Mock()
        card.voice = stream = mock.Mock()
        step = dict(tool="site_ac", args=dict(adres="github.com"))
        result = fixture.reply("confirm", "Plan", **step, dry_run=True, plan=[step], **{"exec": "client"})
        with mock.patch.object(home_agent.home_tools, "run_tool", return_value=dict(
                ok=True, code="ok", message="Brave açılışı istendi.")) as run:
            card.voice_event(stream, dict(event="wake"))
            card.voice_event(stream, dict(event="thinking"))
            card.voice_event(stream, dict(event="text", text="github.com’a git"))
            card.voice_event(stream, dict(event="decision", card=result))
            self.process()
            self.assertEqual(card.state, "done")
            self.assertIs(card.voice, stream)
            self.respond("confirm", **step, plan=[step])
            self.assertEqual(self.ask("eski daemon")["status"], "rejected")
            run.assert_called_once()

    def test_esc_and_dur_prevent_late_execution(self):
        self.activate_real()
        card = self.card
        step = dict(tool="saat_tarih", args={})
        with mock.patch.object(home_agent.home_tools, "run_tool") as run:
            for escape in (True, False):
                self.respond("done", **step, result="Önizleme", plan=[step], **{"exec": "client"})
                self.submit("Saat kaç?")
                if escape:
                    card.escape()
                else:
                    card.entry.get_text.return_value = "Dur!"
                    card.submit()
                self.process()
                self.assertEqual(card.state, "cancelled")
            run.assert_not_called()

    def test_dry_even_when_server_marks_client(self):
        step = dict(tool="kapi_durdur", args=dict(kapi="windows"))
        with mock.patch.object(home_agent.home_tools, "run_tool") as run:
            self.respond("confirm", **step, plan=[step], **{"exec": "client"})
            result = self.ask("Windows'u durdur")
            self.assertIn("Önizleme", result["message"])
            self.assertEqual(self.card.state, "done")
            run.assert_not_called()

    def test_voice_privacy_and_stale_events(self):
        card = self.card
        card.mic = mock.Mock()
        card.dot = mock.Mock()
        card.entry.get_text.return_value = ""
        with mock.patch.object(home_agent.home_voice, "Stream") as stream_type:
            card.toggle_voice()
            stream = stream_type.return_value
            stream.start.assert_called_once()
            card.voice_event(stream, dict(event="connected"))
            self.assertEqual(card.mic_label, "Dinleme açık")
            card.voice_event(stream, dict(event="wake"))
            card.voice_event(stream, dict(event="level", level=.7))
            self.assertEqual((card.state, card.level), ("listening", .7))
            card.voice_event(stream, dict(event="partial", text="Fire"))
            self.assertEqual(card.command, "Fire")
            card.voice_event(stream, dict(event="thinking"))
            self.assertEqual(card.state, "thinking")
            card.escape()
            stream.stop.assert_called_once()
            card.voice_event(stream, dict(event="text", text="eski"))
            self.assertIsNone(card.command)
            self.assertEqual(card.state, "idle")
            self.assertIsNone(card.voice)

    def test_voice_confirmation_is_manual(self):
        card = self.card
        card.mic = mock.Mock()
        card.dot = mock.Mock()
        card.entry.get_text.return_value = ""
        card.voice = stream = mock.Mock()
        card.voice_event(stream, dict(event="wake"))
        card.voice_event(stream, dict(event="thinking"))
        card.voice_event(stream, dict(event="text", text="taslak.pdf sil"))
        reply = fixture.reply("confirm", "Önizleme", tool="dosya_sil", dry_run=True,
                              plan=[{"tool": "dosya_sil", "args": {"yol": "taslak.pdf"}}])
        card.voice_event(stream, dict(event="decision", card=reply))
        self.assertEqual(card.state, "confirm")
        self.assertEqual(card.command, "taslak.pdf sil")
        stream.stop.assert_called_once()
        self.assertEqual(self.server.calls, [])

    def test_ask_thinking_decision(self):
        text = "Saat kaç? $(örnek)"
        self.respond("done", tool="saat_tarih", result="Önizleme · saat tarih")
        self.submit(text)
        self.assertEqual(self.card.state, "thinking")
        self.complete()
        self.assertEqual(self.card.state, "done")
        self.assertEqual(self.server.calls, [{"op": "ask", "text": text, "source": "typed", "desktop": "ultra"}])

    def test_guest_typed_request_scope_and_old_server_host_plan_veto(self):
        self.activate_real()
        for door in ("windows", "zorin"):
            step = dict(tool="uygulama_ac", args=dict(uygulama="brave"))
            self.respond("confirm", **step, plan=[step], **{"exec": "client"})
            with mock.patch.object(home_agent, "current_desktop", return_value=door), mock.patch.object(
                    home_agent.home_tools, "run_tool") as run:
                self.ask("Chrome'u aç")
            self.assertEqual(self.server.calls[-1]["desktop"], door)
            self.assertIn("host planı uygulanmadı", self.card.reply["message"])
            run.assert_not_called()
            self.card.offline = False

    def test_guest_voice_does_not_apply_unscoped_audio_plan(self):
        self.activate_real()
        card = self.card
        card.mic = card.dot = mock.Mock()
        card.voice = stream = mock.Mock()
        step = dict(tool="uygulama_ac", args=dict(uygulama="brave"))
        result = fixture.reply("confirm", "Plan", **step, dry_run=True, plan=[step], **{"exec": "client"})
        with mock.patch.object(home_agent, "current_desktop", return_value="windows"), mock.patch.object(
                card, "start") as start, mock.patch.object(card, "accept") as accept:
            for event in (dict(event="wake"), dict(event="text", text="Chrome'u aç"), dict(event="decision", card=result)):
                card.voice_event(stream, event)
        start.assert_called_once_with("/ask", dict(text="Chrome'u aç", source="heard"))
        accept.assert_not_called()

    def test_choose_and_confirm(self):
        self.respond("unsure", alternatives=[{"tool": "dosya_sil", "confidence": .5}])
        self.ask("taslak.pdf sil")
        self.card.decide("/choose", tool="baska")
        self.assertFalse(self.card.busy)
        self.respond("confirm", tool="dosya_sil", args={"yol": "taslak.pdf"},
                     plan=[{"tool": "dosya_sil", "args": {"yol": "taslak.pdf"}}])
        self.card.decide("/choose", tool="dosya_sil")
        self.complete()
        self.assertEqual(self.card.state, "confirm")
        self.card.decide("/confirm", approve=1)
        self.assertFalse(self.card.busy)
        self.respond("done", tool="dosya_sil", result="Önizleme")
        self.card.decide("/confirm", approve=True)
        self.card.decide("/confirm", approve=True)
        self.complete()
        self.assertEqual(self.card.state, "done")
        self.assertEqual(self.server.calls[1:], [
            {"op": "choose", "id": "1" * 32, "tool": "dosya_sil"},
            {"op": "confirm", "id": "1" * 32, "approve": True}])

    def test_invalid_confirmation_and_options_never_enable_actions(self):
        for bad in (fixture.reply("confirm", "Onay?", "dosya_sil", plan=[]),
                    fixture.reply("unsure", "Hangi işlem?", alternatives=[
                        {"tool": "a", "confidence": .2}] * 4)):
            with self.assertRaises(ValueError):
                home_assistant.validate_card(bad)

    def test_cancel_dry_run(self):
        self.respond("confirm", tool="dosya_sil", args={"yol": "a.pdf"},
                     plan=[{"tool": "dosya_sil", "args": {"yol": "a.pdf"}}])
        self.ask("a.pdf sil")
        self.respond("rejected")
        self.card.escape()
        self.complete()
        self.assertEqual(self.card.state, "rejected")
        self.assertIs(self.server.calls[-1]["approve"], False)

    def test_disconnect_retry_only_health(self):
        self.server.replies.put(THINKING)
        self.ask("Saat kaç?")
        self.assertEqual(self.card.state, "offline")
        for seconds, response in ((1, b""), (2, b"broken\n"), (4, HEALTH)):
            delay, retry = repository.GLib.timeout_add.call_args.args
            self.assertEqual(delay, seconds * 1000)
            self.server.replies.put(response)
            self.assertFalse(retry())
            self.complete()
        self.assertEqual(self.card.state, "idle")
        self.assertEqual(self.card.retry_delay, 1)
        self.assertEqual([r["op"] for r in self.server.calls], ["ask", "health", "health", "health"])

    def test_wrong_token_and_rotation(self):
        self.path.write_text("b" * 64)
        self.card.start("/health")
        self.complete()
        self.assertEqual(self.card.state, "offline")
        self.assertIn("Token", self.card.reply["message"])
        self.assertNotIn("b" * 64, str(self.card.reply))
        self.path.write_text(self.server.token)
        self.server.replies.put(HEALTH)
        self.card.start("/health")
        self.complete()
        self.assertEqual(self.card.state, "idle")
        self.path.chmod(0o644)
        with self.assertRaises(home_assistant.AssistantError):
            home_assistant.read_token(self.path)

    def test_invalid_responses(self):
        for response in (b"?\n", b"[]\n", b" " * home_assistant.MAX_RESPONSE + HEALTH,
                         line({"ok": True, "status": "idle", "dry_run": False}),
                         line({"ok": False, "status": "offline", "dry_run": True})):
            self.server.replies.put(response)
            self.card.start("/health")
            self.complete()
            self.assertEqual(self.card.state, "offline")

    def test_config_disabled_by_default(self):
        with mock.patch.object(home_assistant, "SYSTEM_CONFIG", self.root / "system.toml"), \
                mock.patch.dict(os.environ, XDG_CONFIG_HOME=str(self.root)):
            config = self.root / "corridor/assistant.toml"
            config.parent.mkdir()
            self.assertIsNone(home_assistant.configuration())
            for content in ("?", "enabled=false", "enabled=true\nport=true"):
                config.write_text(content)
                self.assertIsNone(home_assistant.configuration())
            self.card.address = None
            self.card.offline = True
            self.card.render()
            self.card.check_once()
            self.assertFalse(self.card.busy)
            self.assertIn("Asistan yapılandırılmadı",
                          [call.kwargs["label"] for call in repository.Gtk.Label.call_args_list])
            config.write_text(f'enabled=true\nhost="127.0.0.1"\nport={self.address.port}\n'
                              f'token_file="{self.path}"')
            self.assertEqual(home_assistant.configuration(), self.address)
            base = config.read_text()
            for flag, enabled in [('1', False), ('"true"', False), ('false', False), ('true', True)]:
                config.write_text(base + "\nagent=" + flag)
                self.assertIs(home_assistant.configuration().agent, enabled)


class RouterPreviewTests(CardCase):
    address = types.SimpleNamespace(agent=True)

    def test_edit_debounces_preview_without_starting_plan(self):
        card = self.card
        card.question = None
        card.entry_open = True
        card.entry_timer = 0
        card.entry.get_text.return_value = "Gmail aç ve taslak hazırla"
        card.schedule_dismiss = mock.Mock()
        card.start = mock.Mock()
        card.entry_changed()
        args = repository.GLib.timeout_add.call_args.args
        self.assertGreaterEqual(args[0], 350)
        self.assertEqual(args[1], card.preview_route)
        card.start.assert_not_called()

    def test_preview_discards_stale_result(self):
        card = self.card
        card.entry.get_text.return_value = "yeni metin"
        result = dict(routing=dict(tier="T2", speculative=True))
        with mock.patch.object(home_assistant, "request", return_value=result) as request:
            card.preview_route("eski metin")
            callback, args = self.callbacks.get(timeout=2)
            callback(*args)
        request.assert_called_once_with(self.address, "/partial", {"text":"eski metin"}, 3)
        self.assertFalse(hasattr(card, "speculative_route"))

    def test_heartbeat_preserves_step_number_and_completion_receipt(self):
        import home_eller
        sock = mock.Mock()
        uid = "a"*32
        replies = iter([dict(id=uid, dry_run=True, status="thinking", tier="T2", message="Büyük model düşünüyor…"),
                        dict(id=uid, dry_run=True, status="tool", step=1, tool="saat_tarih", args={}),
                        dict(id=uid, dry_run=True, status="done", error=None)])
        progress = mock.Mock()
        with mock.patch.object(home_eller.tools, "run_tool", return_value=dict(ok=True, code="ok", message="Saat 12")):
            result = home_eller.run(sock, replies, dict(id=uid,dry_run=True), "saat kaç", threading.Event(),
                                    progress, None, __import__('time').monotonic()+10)
        self.assertEqual(result['status'], 'done')
        self.assertIn(mock.call("Büyük model düşünüyor…"), progress.call_args_list)


class DictationComposerTests(CardCase):
    address = None

    def test_focused_empty_editor_never_expires_or_dismisses(self):
        card = self.card
        card.entry_requested = card.entry_open = True
        card.entry.get_visible.return_value = True
        focus = mock.Mock()
        focus.is_ancestor.return_value = True
        card.layer.get_root.return_value.get_focus.return_value = focus
        card.entry_timeout()
        self.assertTrue(card.entry_requested)
        self.assertEqual(repository.GLib.timeout_add.call_args.args[0], 120_000)
        card.overlay_window = mock.Mock()
        card.close = mock.Mock()
        card.schedule_dismiss(4)
        repository.GLib.timeout_add.call_args.args[1]()
        card.close.assert_not_called()

    def test_dictation_appends_editable_text_and_only_opt_in_sends(self):
        for autosend in (False, True):
            card = self.card
            card.voice = stream = mock.Mock()
            card.dictating = True
            card.entry.get_text.return_value = "Önceki taslak"
            card.auto_send = mock.Mock()
            card.auto_send.get_active.return_value = autosend
            card.submit = mock.Mock()
            card.show_entry = mock.Mock()
            card.mic_status = card.voice_reset = mock.Mock()
            card.voice_event(stream, dict(event="partial", text="ara metin"))
            card.entry.set_text.assert_not_called()
            card.voice_event(stream, dict(event="dictation", text="yeni cümle"))
            card.entry.set_text.assert_called_once_with("Önceki taslak yeni cümle")
            stream.stop.assert_called_once()
            self.assertEqual(card.submit.call_count, int(autosend))
            card.entry.set_text.reset_mock()

    def test_dictation_transport_hello_and_final_event(self):
        voice = home_agent.home_voice
        ready = dict(event="ready", status="idle", v=1, frame_bytes=1280, dry_run=True)
        capture, connection, reader = mock.MagicMock(), mock.MagicMock(), mock.MagicMock()
        capture.__enter__.return_value = (lambda: b"", lambda: None)
        connection.__enter__.return_value = connection
        connection.makefile.return_value.__enter__.return_value = reader
        endpoint = types.SimpleNamespace(host="127.0.0.1", port=1, token_file=Path("/unused"))
        notify = mock.Mock()
        stream = voice.Stream(endpoint, notify, source=lambda: capture, dictate=True)
        events = [ready, dict(event="wake", level=0, dry_run=True),
                  dict(event="thinking", dry_run=True), dict(event="dictation", text="metin", dry_run=True)]
        with mock.patch.object(voice.socket, "create_connection", return_value=connection), \
                mock.patch.object(voice, "read_token", return_value="a"*32), \
                mock.patch.object(voice, "receive", side_effect=events + [EOFError()]), \
                mock.patch.object(stream, "send"):
            with self.assertRaises(EOFError): stream.session()
        hello = json.loads(connection.sendall.call_args.args[0])
        self.assertIs(hello["dictate"], True)
        self.assertIs(hello["wake"], False)
        notify.assert_any_call(dict(event="dictation", text="metin", dry_run=True))

    def test_dictation_event_requires_mode_and_final_state(self):
        check = home_agent.home_voice.check
        event = dict(event="dictation", text="dur", dry_run=True)
        self.assertEqual(check(event, "thinking", dictate=True), "idle")
        for state, mode in (("thinking", False), ("idle", True), ("listening", True)):
            with self.assertRaises(ValueError): check(event, state, dictate=mode)
        for text in ("", "x"*4001, "a\nb", 2):
            with self.assertRaises(ValueError): check(dict(event, text=text), "thinking", dictate=True)

    def test_model_preference_is_persistent_and_api_is_guarded(self):
        card = self.card
        card.model_labels = {"auto": "Otomatik", "t2": "Büyük", "t4": "API"}
        card.model_button = mock.Mock()
        card.api_available = False
        with tempfile.TemporaryDirectory() as root, mock.patch.dict(os.environ, XDG_CONFIG_HOME=root):
            card.select_model("t2")
            self.assertEqual(home_agent.agent_style_path().with_name("agent-model").read_text(), "t2\n")
            card.select_model("t4")
            self.assertEqual(card.selected_model, "t2")
            card.api_available = True
            card.select_model("t4")
            self.assertEqual(card.selected_model, "t4")

    def test_typed_model_is_sent_and_modified_paste_keys_pass_through(self):
        card = self.card
        card.selected_model = "t2"
        card.entry.get_text.return_value = "tarayıcıyı kapat"
        card.start = mock.Mock()
        card.submit()
        card.start.assert_called_once_with("/ask", {"text": "tarayıcıyı kapat", "model": "t2"})
        self.assertFalse(card.key_pressed(ord('v'), 4))


if __name__ == "__main__":
    unittest.main()
