#!/usr/bin/env python3
"""Exercise the real assistant card in an isolated laptop GTK4/Sway session."""
import argparse
import json
import os
from pathlib import Path
import signal
import subprocess
import sys
import tempfile
import time
import traceback


def gui():
    import faulthandler
    faulthandler.dump_traceback_later(8)
    import gi
    gi.require_version('Gtk', '4.0')
    gi.require_version('Gdk', '4.0')
    from gi.repository import Gdk, GLib, Gtk
    library = Path(os.environ.get('AGENT_TEST_LIB', str(Path(__file__).resolve().parent/'mkosi.extra/usr/lib/corridor')))
    sys.path.insert(0, str(library))
    import home_assistant
    home_assistant.configuration = lambda: None
    from home_agent import AgentCard
    print('GTK test: modules loaded', flush=True)
    app = Gtk.Application(application_id='org.corridor.AgentMotionTest')
    result = Path(os.environ['AGENT_TEST_RESULT'])
    samples, checks = [], []

    def activate(app):
        print('GTK test: activated', flush=True)
        window = Gtk.ApplicationWindow(application=app, title='Assistant motion fixture')
        window.set_default_size(1000, 700)
        css = Gtk.CssProvider()
        css.load_from_path(str(library/'home-panel.css'))
        Gtk.StyleContext.add_provider_for_display(Gdk.Display.get_default(), css, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION)
        body = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        body.add_css_class('agent-fixture')
        fixture_css = Gtk.CssProvider()
        fixture_css.load_from_data(b'.agent-fixture { background: linear-gradient(135deg, #253553, #0d1426 60%, #214440); }')
        Gtk.StyleContext.add_provider_for_display(Gdk.Display.get_default(), fixture_css, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION)
        overlay = Gtk.Overlay(child=body)
        window.set_child(overlay)
        card = AgentCard()
        assert card.style == os.environ.get("AGENT_TEST_STYLE", "a")
        print('GTK test: card constructed', flush=True)
        body.append(card)
        overlay.add_overlay(card.edge)
        overlay.add_overlay(card.layer)
        overlay.add_overlay(card.top)
        settings = Gtk.Settings.get_default()
        settings.set_property('gtk-enable-animations', True)
        window.present()

        def later(ms, action):
            def run():
                try:
                    action()
                except Exception:
                    result.write_text(json.dumps(dict(error=traceback.format_exc())))
                    app.quit()
                return False
            GLib.timeout_add(ms, run)

        def sample():
            samples.append(card.layer.progress)
            return True
        timer = GLib.timeout_add(16, sample)

        def offline_open():
            print('GTK test: starting offline opening', flush=True)
            card.top.emit('clicked')
            assert card.layer.get_visible()
            assert card.layer.progress < 1
            later(440, offline_ready)

        def offline_ready():
            assert card.layer.progress == 1 and card.layer.clock_id is None and card.layer.texture is None
            assert len({round(p, 3) for p in samples if 0 < p < 1}) >= 8, samples
            checks.append('offline card animates on the frame clock')
            card.close()
            later(260, closed)

        def closed():
            assert not card.layer.get_visible() and card.top.get_visible()
            assert card.layer.clock_id is None
            checks.append('close finishes and restores the trigger')
            card.offline = False
            card.render()
            card.top.emit('clicked')
            later(90, reverse_close)

        def reverse_close():
            p = card.layer.progress
            card.close()
            assert card.layer.progress == p
            later(45, reverse_open)

        def reverse_open():
            p = card.layer.progress
            card.open()
            assert card.layer.progress == p
            assert card.layer.get_sensitive()
            later(420, reopened)

        def reopened():
            assert card.layer.get_visible() and card.layer.progress == 1
            assert card.layer.clock_id is None
            focus = window.get_focus()
            assert not card.entry.get_visible(), 'empty composer reopened after reversing close'
            assert focus == card.layer, f'focus after reversing close: {focus!r}'
            checks.append('rapid close/open keeps position and sensitivity without reopening an empty composer')
            settings.set_property('gtk-enable-animations', False)
            card.close()
            assert not card.layer.get_visible() and card.layer.clock_id is None
            card.open()
            assert card.layer.progress == 1 and card.layer.clock_id is None
            card.close()
            checks.append('reduced motion opens and closes immediately')
            settings.set_property('gtk-enable-animations', True)
            card.open()
            later(70, disable_during_open)

        def disable_during_open():
            settings.set_property('gtk-enable-animations', False)
            later(80, disabled_ready)

        def disabled_ready():
            assert card.layer.progress == 1 and card.layer.clock_id is None
            checks.append('motion disabled during opening settles the card')
            card.close()
            settings.set_property('gtk-enable-animations', True)
            card.open()
            later(70, unmap)

        def unmap():
            window.set_visible(False)
            assert card.layer.clock_id is None and not card.tick_id
            assert card.layer.progress == 1 and card.layer.texture is None
            checks.append('unmap removes both animation callbacks')
            window.set_visible(True)
            later(100, remapped)

        def remapped():
            assert card.layer.get_visible() and card.layer.progress == 1
            checks.append('remapping restores a fully visible card')
            card.close()
            later(50, unmap_closing)

        def unmap_closing():
            window.set_visible(False)
            assert not card.layer.get_visible() and card.layer.texture is None
            assert card.layer.clock_id is None and not card.tick_id
            checks.append('unmap during closing completes dismissal')
            GLib.source_remove(timer)
            window.set_visible(True)
            card.address = home_assistant.Endpoint('127.0.0.1', 8765, Path('/unused-fixture-token'))
            card.checked = True
            card.offline = False
            card.render()
            assert card.voice is None and not card.entry.get_visible()
            later(200, presentation)

        class SilentStream:
            def stop(self):
                pass

        stream = SilentStream()
        screenshots = Path(os.environ['AGENT_TEST_SCREENSHOTS']) if os.environ.get('AGENT_TEST_SCREENSHOTS') else None
        if screenshots:
            screenshots.mkdir(parents=True, exist_ok=True)

        def capture(name):
            if screenshots:
                if name in ('01-bosta-acilmis', '02-giris-acik', '03-dinliyor', '04-dusunuyor', '05-konusuyor'):
                    assert card.layer.get_width() * card.layer.get_height() <= 450 * 400 / 3, (
                        name, card.style, card.layer.get_width(), card.layer.get_height())
                subprocess.run(['grim', '-o', 'HEADLESS-1', str(screenshots/(name+'.png'))], check=True, timeout=3)

        def presentation():
            capture('00-bosta-kucuk')
            card.open()
            assert not card.entry.get_visible()
            later(450, idle_ready)

        def idle_ready():
            capture('01-bosta-acilmis')
            assert not card.top.get_visible() and card.trigger.get_opacity() == 0
            assert card.edge.get_visible() == (card.style == 'b')
            assert card.layer.get_width() * card.layer.get_height() <= 450 * 400 / 3, (
                card.style, card.layer.get_width(), card.layer.get_height())
            if card.style == 'd':
                assert card.layer.get_valign() == Gtk.Align.END
            checks.append('compact idle footprint <= one third; trigger hidden; style placement and edge verified')
            # A real GTK gesture attached to the card, including control hit testing.
            surface = card.layer.get_first_child()
            controllers = surface.observe_controllers()
            gesture = next(controllers.get_item(i) for i in range(controllers.get_n_items())
                           if isinstance(controllers.get_item(i), Gtk.GestureClick))
            gesture.emit('released', 1, 25., 25.)
            assert card.entry.get_visible()
            # Gtk.Entry delegates focus to its internal Gtk.Text widget.
            focus = window.get_focus()
            assert focus == card.entry or focus.is_ancestor(card.entry)
            card.mic.grab_focus()
            assert window.get_focus() == card.mic, 'entry leave stole microphone focus'
            assert card.composer.get_reveal_child()
            card.show_entry()
            card.expire_entry()
            assert not card.composer.get_reveal_child()
            assert window.get_focus() == card.layer
            checks.append('empty entry yields focus to microphone; timeout restores card focus')
            card.key_pressed(Gdk.KEY_scedilla)
            assert card.entry.get_visible() and card.entry.get_text() == 'ş'
            card.entry.set_text('Sesi yüzde otuz beş yap')
            card.expire_entry()
            assert card.entry.get_visible()  # A nonempty draft never expires.
            checks.append('entry starts hidden, click/Unicode typing opens it, empty idle hides it, draft survives')
            later(250, entry_ready)

        def entry_ready():
            capture('02-giris-acik')
            card.entry.set_text('')
            card.expire_entry()
            card.voice = stream
            card.voice_event(stream, dict(event='connected'))
            card.voice_event(stream, dict(event='wake'))
            card.voice_event(stream, dict(event='level', level=.85))
            assert card.state == 'listening' and card.layer.has_css_class('agent-listening')
            assert not card.composer.get_reveal_child() and card.wave.get_visible()
            later(350, listening_ready)

        def listening_ready():
            assert not card.entry.get_visible()
            capture('03-dinliyor')
            card.voice_event(stream, dict(event='partial', text='Bugün hava nasıl?'))
            card.voice_event(stream, dict(event='thinking'))
            assert card.state == 'thinking' and card.layer.has_css_class('agent-thinking')
            later(350, thinking_ready)

        def thinking_ready():
            capture('04-dusunuyor')
            card.voice_event(stream, dict(event='speaking', text='Bugün hava açık.'))
            card.voice_event(stream, dict(event='speech_level', level=.7))
            assert card.state == 'speaking' and card.layer.has_css_class('agent-speaking')
            later(350, speaking_ready)

        def speaking_ready():
            capture('05-konusuyor')
            card.voice_event(stream, dict(event='spoken'))
            assert not card.entry_open and not card.entry_requested
            card.voice_event(stream, dict(event='retry'))
            assert card.voice_state is None
            card.voice_event(stream, dict(event='disabled'))
            assert card.voice is None and not card.layer.has_css_class('voice-enabled')
            card.voice_event(stream, dict(event='wake'))  # Stale notifications are inert.
            assert card.voice_state is None
            card.reply = dict(status='done', message='Hazır.', result='Ses düzeyi yüzde otuz beşe ayarlandı.\n'
                              'Başka bir şey isterseniz küreye dokunun veya yazmaya başlayın.')
            card.render()
            later(300, expanded_ready)

        def expanded_ready():
            capture('06-sonuc-acilmis')
            card.reply = dict(status='confirm', message='Önce onayınız gerekiyor.', tool='ses_degistir',
                              args={'seviye': 35}, plan=[dict(tool='ses_degistir', args={'seviye': 35})])
            card.render()
            later(200, confirm_ready)

        def confirm_ready():
            capture('07-onay')
            assert len(card.buttons) == 2 and not card.entry_open
            card.reply = dict(status='done', message='Hazır.', result='Tamam.')
            card.render()
            later(180, short_reply_ready)

        def short_reply_ready():
            capture('08-kisa-yanit')
            checks.append('voice events select distinct classes/meters; retry/disabled reset; stale stream ignored')
            settings.set_property('gtk-enable-animations', False)
            card.reply = None
            card.mic_status('Dinleme açık')
            card.render()
            reduced_states = iter(('idle', 'listening', 'thinking', 'speaking'))

            def reduced_next():
                state = next(reduced_states, None)
                if state is None:
                    card.stop_voice()
                    card.close()
                    assert not card.tick_id and card.layer.clock_id is None
                    checks.append('all voice states remain legible with GTK animations disabled and no orb clock')
                    if os.environ.get('AGENT_TEST_OVERLAY'):
                        overlay_smoke()
                    else:
                        finish_result()
                    return
                card.voice = stream
                card.voice_state = None if state == 'idle' else state
                card.render()
                assert not card.tick_id and card.layer.clock_id is None
                assert card.layer.has_css_class('agent-'+state)
                later(120, lambda: (capture('reduced-'+state), reduced_next()))

            reduced_next()

        def finish_result():
            result.write_text(json.dumps(dict(ok=True, style=card.style, checks=checks,
                opening_samples=len({round(p, 3) for p in samples if 0 < p < 1}))))
            app.quit()

        def overlay_smoke():
            gi.require_version('Gtk4LayerShell', '1.0')
            from gi.repository import Gtk4LayerShell as shell
            assert shell.is_supported()
            overlay.remove_overlay(card.layer)
            floating = card.attach_overlay(app, shell)
            card.set_context(False, False)
            editor = Gtk.Entry(text='external application draft')
            body.append(editor)
            editor.grab_focus()
            window.present()

            def open_without_focus():
                assert window.is_active()
                card.open()
                later(200, check_focus)

            def check_focus():
                assert card.layer.get_mapped() and floating.get_mapped()
                assert window.is_active() and not floating.is_active(), 'overlay stole keyboard focus'
                focus = window.get_focus()
                assert focus == editor or focus.is_ancestor(editor)
                card.render()
                assert window.is_active(), 'render stole keyboard focus'
                assert shell.get_layer(floating) == shell.Layer.OVERLAY
                assert shell.get_anchor(floating, shell.Edge.TOP)
                assert shell.get_anchor(floating, shell.Edge.RIGHT)
                assert shell.get_exclusive_zone(floating) == 0
                assert shell.get_keyboard_mode(floating) == shell.KeyboardMode.ON_DEMAND
                assert card.layer.get_margin_top() == card.layer.get_margin_bottom() == 0
                checks.append('overlay maps at top right without taking external entry focus')
                subprocess.run(['swaymsg', 'fullscreen', 'enable'], check=True, timeout=3)
                later(150, check_fullscreen)

            def check_fullscreen():
                assert floating.get_mapped() and card.layer.get_mapped()
                subprocess.run(['swaymsg', 'workspace', 'agent-overlay-test'], check=True, timeout=3)
                later(150, check_workspace)

            def check_workspace():
                assert floating.get_mapped() and card.layer.get_mapped()
                checks.append('overlay remains mapped over fullscreen and on another workspace')
                # Simulate the fullscreen Looking Glass viewer in Windows,
                # with a separate Home toplevel assigned to ultra.
                home = Gtk.ApplicationWindow(application=app, title="Corridor OS")
                home.set_child(Gtk.Label(label="Home must stay on ultra"))
                home.present()
                subprocess.run(['swaymsg', '[title="Corridor OS"] move container to workspace ultra'], check=True, timeout=3)
                window.present()
                subprocess.run(['swaymsg', '[title="Assistant motion fixture"] move container to workspace windows'], check=True, timeout=3)
                subprocess.run(['swaymsg', 'workspace windows'], check=True, timeout=3)
                card.set_context(False, False)
                card.entry.set_text('')
                card.entry_requested = False
                card.render()
                later(200, click_orb)

            def workspace_name():
                workspaces = json.loads(subprocess.check_output(['swaymsg', '-r', '-t', 'get_workspaces']))
                return next(ws['name'] for ws in workspaces if ws['focused'])

            def click_orb():
                assert workspace_name() == 'windows'
                assert floating.get_application() is None
                assert not card.entry_open
                ok, bounds = card.orb.compute_bounds(floating)
                assert ok
                outputs = json.loads(subprocess.check_output(['swaymsg', '-r', '-t', 'get_outputs']))
                monitor = next(o['rect'] for o in outputs if o['active'])
                x = monitor['x'] + monitor['width'] - 16 - floating.get_width() + bounds.get_x() + bounds.get_width()/2
                y = monitor['y'] + 12 + bounds.get_y() + bounds.get_height()/2
                subprocess.run(['swaymsg', f'seat seat0 cursor set {int(x)} {int(y)}'], check=True, timeout=3)
                subprocess.run(['swaymsg', 'seat seat0 cursor press button1'], check=True, timeout=3)
                subprocess.run(['swaymsg', 'seat seat0 cursor release button1'], check=True, timeout=3)
                later(300, check_clicked)

            def check_clicked():
                assert workspace_name() == 'windows', 'orb click switched to Home'
                assert floating.is_active() and card.entry_open
                focus = floating.get_focus()
                assert focus == card.entry or focus.is_ancestor(card.entry)
                card.entry_timeout()  # Even a fired idle timer cannot close focused input.
                assert card.entry_open
                Gdk.Display.get_default().get_clipboard().set('yapıştırılan komut')
                subprocess.run(['wtype', '-M', 'ctrl', '-k', 'v', '-m', 'ctrl'], check=True, timeout=3)
                later(200, check_pasted)

            def check_pasted():
                assert card.entry.get_text() == 'yapıştırılan komut', card.entry.get_text()
                assert editor.get_text() == 'external application draft', 'input leaked to guest viewer'
                assert workspace_name() == 'windows'
                card.select_model('t2')
                assert card.model_button.get_label() == 'Büyük·Qwen4-35B (T2)'
                assert card.entry_open
                card.sent_requests = []
                card.start = lambda path, payload=None: card.sent_requests.append((path, payload))
                card.offline = False
                subprocess.run(['wtype', '-k', 'Return'], check=True, timeout=3)
                later(150, check_submitted)

            def check_submitted():
                assert card.sent_requests == [('/ask', {'text': 'yapıştırılan komut', 'model': 't2'})]
                assert workspace_name() == 'windows'
                card.render()
                card.show_entry()
                subprocess.run(['wtype', '-k', 'Escape'], check=True, timeout=3)
                later(200, check_escaped)

            def check_escaped():
                assert not card.entry_open
                assert workspace_name() == 'windows'
                checks.append('scale-2 Windows viewer: real orb click, persistent focus, Ctrl+V, T2, Enter and Esc; no workspace switch or guest input')
                card.close()
                assert not floating.get_visible()
                finish_result()

            later(200, open_without_focus)

        later(300, offline_open)

    app.connect('activate', activate)
    app.run([])


def main():
    if '--gui' in sys.argv:
        return gui()
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--style', choices=('a', 'b', 'c', 'd'), default='a', help='assistant design (default: a)')
    parser.add_argument('--overlay', action='store_true', help='also check the real layer-shell overlay and external focus')
    parser.add_argument('--screenshots', type=Path, help='save real Sway/GTK state PNGs here')
    parser.add_argument('--report', type=Path, help='also save the checks JSON')
    args = parser.parse_args()
    runtime = Path(os.environ.get('XDG_RUNTIME_DIR', tempfile.gettempdir()))
    with tempfile.TemporaryDirectory(prefix='agent-motion-', dir=runtime) as work:
        root = Path(work)
        env = dict(os.environ, XDG_RUNTIME_DIR=work, SWAYSOCK=str(root/'sway.sock'), WLR_BACKENDS='headless',
                   WLR_RENDERER='pixman', WLR_HEADLESS_OUTPUTS='1', WLR_LIBINPUT_NO_DEVICES='1',
                   AGENT_TEST_RESULT=str(root/'result.json'), GSK_RENDERER='cairo', GTK_USE_PORTAL='0', NO_AT_BRIDGE='1', GTK_A11Y='none', GIO_USE_VFS='local')
        config_root = root/'config'
        (config_root/'corridor').mkdir(parents=True)
        (config_root/'corridor/agent-style').write_text(args.style + '\n')
        env['XDG_CONFIG_HOME'] = str(config_root)
        env['AGENT_TEST_STYLE'] = args.style
        if args.screenshots:
            env['AGENT_TEST_SCREENSHOTS'] = str(args.screenshots.resolve()/args.style)
        for name in ('DISPLAY', 'WAYLAND_DISPLAY', 'LD_PRELOAD', 'WLR_DRM_DEVICES'):
            env.pop(name, None)
        if args.overlay:
            env['AGENT_TEST_OVERLAY'] = '1'
            env['LD_PRELOAD'] = 'libgtk4-layer-shell.so.0'
        config = root/'bus.conf'
        config.write_text('<busconfig><type>session</type><listen>unix:tmpdir='+work+'</listen><policy context="default"><allow send_destination="*"/><allow own="*"/><allow eavesdrop="true"/></policy></busconfig>')
        bus = subprocess.check_output(['dbus-daemon','--config-file='+str(config),'--fork','--print-address','--print-pid'],env=env,text=True).splitlines()
        env['DBUS_SESSION_BUS_ADDRESS'] = bus[0]
        config = root/'sway.conf'
        config.write_text('output HEADLESS-1 resolution 2880x1800 scale 2\nseat seat0 fallback true\ndefault_border none\nassign [title="^Corridor OS$"] workspace ultra\nno_focus [title="^Corridor OS$"]\n')
        with (root/'log').open('w') as log:
            sway = subprocess.Popen(['sway','-c',str(config)],env=env,stdout=log,stderr=log)
            keyboard = None
            try:
                until = time.monotonic()+8
                while not (root/'sway.sock').exists() and time.monotonic()<until:
                    if sway.poll() is not None:
                        raise RuntimeError('Sway exited before creating its Wayland socket')
                    time.sleep(.05)
                env['WAYLAND_DISPLAY'] = next(p.name for p in root.glob('wayland-*') if p.is_socket())
                # GTK initialization needs a keyboard-capable headless seat.
                keyboard = subprocess.Popen([os.environ.get('WTYPE', 'wtype'),'-s','20000','-k','space'],env=env,stdout=log,stderr=log)
                subprocess.run([sys.executable,'-B',__file__,'--gui'],env=env,stdout=log,stderr=log,timeout=25,check=True)
                data = json.loads((root/'result.json').read_text())
                assert data.get('ok'), data
                print(json.dumps(data,ensure_ascii=False,indent=2))
                if args.report:
                    args.report.parent.mkdir(parents=True, exist_ok=True)
                    args.report.write_text(json.dumps(data, ensure_ascii=False, indent=2)+'\n')
            except Exception:
                print((root/'log').read_text()[-5000:])
                raise
            finally:
                if keyboard is not None:
                    keyboard.terminate();keyboard.wait(timeout=3)
                sway.terminate();sway.wait(timeout=3)
                os.kill(int(bus[1]),signal.SIGTERM)


if __name__ == '__main__':
    main()
