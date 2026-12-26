"""Home's Laya card and legacy HTTP fixture client."""

import re
import http.client
import json
import os
from pathlib import Path
import threading
import time
import tempfile
from collections import deque
from urllib.parse import urlsplit

from gi.repository import Gdk, GLib, Gtk, Pango

import home_assistant
import home_eller
import home_freefall
import home_voice
import home_tools
from home_agent_context import current_desktop
from home_glass import GlassBox
from home_preferences import atomic_text, valid_agent_url
from home_motion import animations, point, rectangle
from home_orb import TAP_DURATION, draw_orb, draw_ripple, draw_wave, motion_speed
from home_widgets import clear, column, label

TIMEOUT = 20
DANGEROUS = {"dosya_sil", "bilgisayar_kapat", "bilgisayar_yeniden_baslat", "servis_yeniden_baslat"}
STATUSES = {
    "done": "Sonuç", "confirm": "Onay bekliyor", "unsure": "Emin değil",
    "rejected": "Bunu yapamıyorum", "escalate": "Büyük modele devrediliyor",
    "error": "Hata", "cancelled": "İptal edildi",
}


# Geometry is shared by the UI and the headless contract tests. No fixed panel width.
AGENT_STYLES = {
    "a": dict(orb=96, top=52, bottom=0, horizontal=False),
    "b": dict(orb=64, top=68, bottom=0, horizontal=False),
    "c": dict(orb=48, top=4, bottom=0, horizontal=True),
    "d": dict(orb=44, top=0, bottom=28, horizontal=True),
}


def agent_style_path():
    root = Path(os.environ.get("XDG_CONFIG_HOME") or str(Path.home() / ".config"))
    return root / "corridor/agent-style"


def agent_style():
    """Malformed/missing preferences use the floating orb."""
    try:
        value = agent_style_path().read_text().strip().lower()
    except (OSError, UnicodeError):
        return "a"
    return value if value in AGENT_STYLES else "a"


def save_agent_style(value):
    """Atomically persist a valid style before applying it to the live card."""
    if value not in AGENT_STYLES:
        raise ValueError("Invalid agent style")
    path = agent_style_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent,
                                         prefix=".agent-style-", delete=False) as stream:
            temporary = Path(stream.name)
            stream.write(value + "\n")
        temporary.replace(path)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


def wake_preference_path():
    return agent_style_path().with_name("agent-wake")


def wake_enabled():
    try:
        return wake_preference_path().read_text().strip() == "true"
    except (OSError, UnicodeError):
        return False


def save_wake_enabled(enabled):
    if type(enabled) is not bool:
        raise ValueError("Invalid wake preference")
    atomic_text(wake_preference_path(), "true\n" if enabled else "false\n")


class AgentClient:
    def __init__(self, address, timeout=TIMEOUT):
        if not valid_agent_url(address):
            raise ValueError("Invalid agent URL")
        self.origin = urlsplit(address)
        self.timeout = timeout

    def request(self, path, payload=None):
        connection_type = (http.client.HTTPSConnection if self.origin.scheme == "https"
                           else http.client.HTTPConnection)
        connection = connection_type(self.origin.hostname, self.origin.port, timeout=self.timeout)
        limit = 1 << 20
        try:
            if payload is None:
                connection.request("GET", path)
            else:
                connection.request("POST", path, json.dumps(payload, ensure_ascii=False).encode("utf-8"),
                                   {"Content-Type": "application/json"})
            response = connection.getresponse()
            if response.status != 200:
                raise ValueError("Unexpected HTTP status")
            raw = response.read(limit + 1)
        finally:
            connection.close()
        if len(raw) > limit:
            raise ValueError("Response too large")
        data = json.loads(raw)
        if not isinstance(data, dict):
            raise ValueError("Invalid response")
        if path == "/health":
            if data.get("ok") is not True:
                raise ConnectionError("Service unavailable")
            return data
        return validate_reply(data, path, payload)


def confidence(value):
    return type(value) in (float, int) and 0 <= value <= 1


def validate_reply(data, path, payload):
    if any(not isinstance(data.get(key), str) for key in ("id", "tool", "category", "status", "message")):
        raise ValueError("Invalid response fields")
    if (not data["id"] or not isinstance(data.get("args"), dict)
            or not confidence(data.get("confidence"))
            or any(type(data.get(key)) is not bool for key in ("needs_confirm", "dangerous"))
            or (data.get("result") is not None and not isinstance(data["result"], str))):
        raise ValueError("Invalid response fields")
    status = data["status"]
    if status not in STATUSES or status == "cancelled":
        raise ValueError("Invalid status")
    if path != "/ask" and data["id"] != payload["id"]:
        raise ValueError("Unexpected command ID")
    if status == "done":
        guarded = data["tool"] in DANGEROUS or home_assistant.needs_approval(data)
        if (path == "/confirm" and payload.get("approve") is not True) or (guarded and path != "/confirm"):
            raise ValueError("Confirmation required")
        if (path == "/ask" and data["confidence"] < .7) or not isinstance(data.get("result"), str):
            raise ValueError("Invalid automatic result")
    if status == "unsure":
        options = data.get("alternatives")
        if not isinstance(options, list) or not options or not all(
            isinstance(item, dict) and isinstance(item.get("tool"), str) and item["tool"]
            and confidence(item.get("confidence")) for item in options
        ):
            raise ValueError("Invalid alternatives")
    return data


ACTIONS = {
    "dosya_sil": "Dosyayı sil", "surec_kapat": "Süreci kapat",
    "bilgisayar_kapat": "Bilgisayarı kapat", "bilgisayar_yeniden_baslat": "Bilgisayarı yeniden başlat",
    "kapi_durdur": "Kapıyı durdur", "servis_yeniden_baslat": "Servisi yeniden başlat",
    "uygulama_ac": "Uygulamayı aç", "pencere_kapat": "Pencereyi kapat",
    "pencere_odakla": "Pencereyi öne getir", "pencere_tam_ekran": "Tam ekran",
    "saat_tarih": "Saat ve tarih", "ses_degistir": "Sesi değiştir", "ses_kapat_ac": "Sessiz modu",
    "ses_seviyesi_ayarla": "Ses düzeyi", "site_ac": "Siteyi aç", "mail_taslagi": "Mail taslağı aç (göndermez)", "web_ara": "Web’de ara",
    "kapi_baslat": "Kapıyı başlat", "kapi_gec": "Kapıya geç", "kapi_durum": "Kapı durumu",
    "gpu_bilgi": "GPU bilgisi", "hava_bilgi": "Hava durumu",
}


def action_name(tool):
    return ACTIONS.get(tool, tool.replace("_", " ") or "İşlemi onayla")


def targets(reply):
    args = reply["args"]
    return "\n".join(f"{key} · {value if isinstance(value, str) else json.dumps(value, ensure_ascii=False)}"
                     for key, value in args.items())


class HomeSurface(Gtk.Box):
    def do_snapshot(self, snapshot):
        if not self.get_sensitive():
            snapshot.push_blur(9)
            Gtk.Box.do_snapshot(self, snapshot)
            snapshot.pop()
        else:
            Gtk.Box.do_snapshot(self, snapshot)


class AgentReveal(Gtk.Box):
    """Animate the compact assistant on the display clock, independently of orb state."""

    def __init__(self, child, **properties):
        super().__init__(**properties)
        self.append(child)
        self.progress = self.target = 0
        self.clock_id = None
        self.finished = None
        self.texture = self.bounds = self.started_at = None
        self.on_progress = lambda: None
        self.connect("unmap", self.unmapped)

    def unmapped(self, *_):
        finish = self.finished
        self.settle(self.target)
        if finish:
            finish()

    def cancel(self):
        if self.clock_id is not None:
            self.remove_tick_callback(self.clock_id)
            self.clock_id = None
        self.finished = None
        self.texture = self.bounds = self.started_at = None

    def settle(self, target):
        self.cancel()
        self.progress = self.target = target
        self.queue_draw()
        self.on_progress()

    def animate_to(self, target, done=None):
        # Reversals continue from the visible position, never from an endpoint.
        self.cancel()
        self.target = target
        if not self.get_mapped() or not animations(self) or self.progress == target:
            self.settle(target)
            if done:
                done()
            return
        initial = self.progress
        duration = max(80_000, (340_000 if target else 190_000) * abs(target - initial))
        self.finished = done

        def frame(_widget, clock):
            now = clock.get_frame_time()
            t = min(1, max(0, (now - self.started_at) / duration)) if self.started_at is not None else 0
            if not animations(self):
                t = 1
            eased = 1 - (1 - t) ** 3 if target else t * t * (3 - 2 * t)
            self.progress = initial + (target - initial) * eased
            self.queue_draw()
            self.on_progress()
            if t < 1:
                return GLib.SOURCE_CONTINUE
            self.clock_id = None
            self.texture = self.bounds = self.started_at = None
            finish, self.finished = self.finished, None
            if finish:
                finish()
            return GLib.SOURCE_REMOVE

        self.clock_id = self.add_tick_callback(frame)
        self.queue_draw()

    def do_snapshot(self, snapshot):
        if self.clock_id is not None and self.texture is None:
            # Flatten the styled card once, including shadows and Cairo artwork.
            # Start timing after that first paint, so preparation cannot skip
            # the first part of the animation on the laptop's software renderer.
            sample = Gtk.Snapshot.new()
            Gtk.Box.do_snapshot(self, sample)
            node = sample.to_node()
            if node is not None:
                self.bounds = node.get_bounds()
                self.texture = self.get_native().get_renderer().render_texture(node, self.bounds)
            self.started_at = GLib.get_monotonic_time()
        if self.progress <= 0:
            return
        if self.progress >= 1:
            Gtk.Box.do_snapshot(self, snapshot)
            return
        scale = .96 + .04 * self.progress
        snapshot.save()
        snapshot.translate(point(self.get_width() * (1 - scale) / 2, -12 * (1 - self.progress)))
        snapshot.scale(scale, scale)
        snapshot.push_opacity(self.progress)
        if self.texture is not None:
            snapshot.append_texture(self.texture, self.bounds)
        else:
            Gtk.Box.do_snapshot(self, snapshot)
        snapshot.pop()
        snapshot.restore()


class OrbArea(Gtk.DrawingArea):
    """Pointer feedback belongs to the individual orb, never the cached artwork."""

    def __init__(self, size, target=None):
        super().__init__(content_width=size, content_height=size, halign=Gtk.Align.CENTER)
        self.reset_input()
        self.moving = False
        target = target or self
        motion = Gtk.EventControllerMotion()
        motion.connect("enter", self.hover_changed, True)
        motion.connect("leave", self.hover_changed, False)
        target.add_controller(motion)
        click = Gtk.GestureClick(button=Gdk.BUTTON_PRIMARY, propagation_phase=Gtk.PropagationPhase.CAPTURE)
        click.connect("pressed", self.pressed)
        click.connect("released", self.released)
        click.connect("cancel", self.cancel)
        target.add_controller(click)
        self.connect("unmap", self.reset_input)

    def reset_input(self, *_):
        self.inside = self.down = False
        self.hover = self.press = 0
        self.tapped = self.age = None
        self.next_frame = 0

    def hover_changed(self, _controller, *args):
        self.inside = args[-1]
        if not self.inside:
            self.down = False
        self.refresh()

    def pressed(self, *_):
        self.down = True
        self.tapped = self.age = None
        self.refresh()

    def released(self, gesture, _count, x, y):
        if self.down and gesture.get_widget() is self and self.contains(x, y):
            self.tap()
        self.cancel()

    def cancel(self, *_):
        self.down = False
        self.refresh()

    def tap(self):
        if self.moving:
            self.tapped = GLib.get_monotonic_time()
            self.age = 0

    def refresh(self):
        # The next frame will ease towards the new targets. With motion off,
        # expose just the instantaneous pointer state and leave no clock running.
        self.next_frame = 0
        if not self.moving:
            self.tapped = self.age = None
            self.hover, self.press = float(self.inside), float(self.down)
        self.queue_draw()

    def advance(self, now, dt, interval):
        if self.tapped is not None:
            self.age = max(0, (now - self.tapped) / 1_000_000)
            if self.age >= TAP_DURATION:
                self.tapped = self.age = None
        self.hover += max(-dt / .16, min(dt / .16, self.inside - self.hover))
        if self.age is not None:
            self.press = 0
        else:
            self.press += max(-dt / .08, min(dt / .08, self.down - self.press))
        # Keep the deadline aligned across displays whose refresh interval
        # does not divide our animation interval.
        if now - self.next_frame >= interval:
            self.next_frame = now
        self.next_frame += interval
        self.queue_draw()

    def do_snapshot(self, snapshot):
        # Keep the expanding ring separate from the cached sphere.
        if self.age is not None:
            x, y = self.get_width() / 2, self.get_height() / 2
            ctx = snapshot.append_cairo(rectangle(x - 76, y - 76, 152, 152))
            ctx.translate(x, y)
            ctx.scale(.45, .45)
            draw_ripple(ctx, self.age)
            del ctx
        Gtk.DrawingArea.do_snapshot(self, snapshot)


class AgentCard(GlassBox):
    dot = None
    wake_enabled = False
    wake_session = False
    voice = voice_state = None
    mic_label = "Mikrofon kapalı"
    level = 0
    retry_timer = 0
    retry_delay = 1
    running = None
    progress = None
    health = False
    voice_deadline = 0
    ignore_voice = False
    entry_requested = False
    entry_focus_requested = False
    entry_open = False
    entry_timer = 0
    on_desktop = None
    on_levels = None
    overlay_window = None
    dismiss_timer = 0
    compact = False
    suppressed = False
    selected_model = "auto"
    dictating = False
    question = None
    question_timer = 0

    def attach_overlay(self, app, shell):
        """A compact, workspace-independent surface; mapping never activates it."""
        # Keep GTK application activation/window-group focus separate from Home.
        # A click here must never activate the Home toplevel on workspace ultra.
        window = Gtk.Window(title="Corridor Agent", decorated=False, resizable=False)
        self.overlay_group = Gtk.WindowGroup()
        self.overlay_group.add_window(window)
        app.connect("shutdown", lambda *_: window.destroy())
        window.add_css_class("home-window")
        window.set_default_size(1, 1)
        shell.init_for_window(window)
        shell.set_namespace(window, "corridor-agent")
        shell.set_layer(window, shell.Layer.OVERLAY)
        shell.set_anchor(window, shell.Edge.TOP, True)
        shell.set_anchor(window, shell.Edge.RIGHT, False)
        shell.set_margin(window, shell.Edge.TOP, 12)
        shell.set_margin(window, shell.Edge.RIGHT, 0)
        # Respect Waybar's exclusive zone without reserving any desktop space.
        shell.set_exclusive_zone(window, 0)
        shell.set_keyboard_mode(window, shell.KeyboardMode.ON_DEMAND)
        self.overlay_shell = shell
        self.overlay_window = window
        self.layer.set_halign(Gtk.Align.FILL)
        self.layer.set_valign(Gtk.Align.START)
        self.layer.set_margin_top(0)
        self.layer.set_margin_bottom(0)
        window.set_child(self.layer)
        keys = Gtk.EventControllerKey()
        keys.connect("key-pressed", lambda _c, key, _code, mods: self.key_pressed(key, mods))
        window.add_controller(keys)
        window.connect("close-request", lambda *_: (self.close(), True)[1])
        return window

    def set_context(self, home, hidden):
        self.suppressed = hidden
        changed = self.compact != (not home)
        self.compact = not home
        if self.overlay_window is None:
            return
        self.overlay_shell.set_anchor(self.overlay_window, self.overlay_shell.Edge.RIGHT, not home)
        self.overlay_shell.set_margin(self.overlay_window, self.overlay_shell.Edge.RIGHT, 0 if home else 16)
        if changed:
            self.apply_style(self.style)
        self.overlay_window.set_visible(self.layer.get_visible() and not hidden)
        self.top.set_visible(not hidden and (self.wake_enabled or (self.get_visible() and not self.layer.get_visible())))

    def ask_user(self, text, cancelled):
        """Worker waits; GTK owns the bubble and all microphone state."""
        done, result = threading.Event(), []
        generation = self.generation

        def show():
            if cancelled.is_set() or generation != self.generation:
                done.set()
                return GLib.SOURCE_REMOVE
            self.stop_voice()
            self.question = (text, done, result)
            self.question_heard = ""
            self.entry.set_text("")
            self.entry_requested = True
            self.question_timer = GLib.timeout_add(60_000, self.question_expired)
            self.open()
            self.render()
            self.start_voice(wake=False)
            return GLib.SOURCE_REMOVE

        GLib.idle_add(show)
        while not done.wait(.08):
            if cancelled.is_set():
                GLib.idle_add(lambda: self.cancel_question() if self.question and self.question[1] is done else GLib.SOURCE_REMOVE)
                return None
        return result[0] if result and not cancelled.is_set() else None

    def question_expired(self):
        self.question_timer = 0
        self.stop()
        return GLib.SOURCE_REMOVE

    def cancel_question(self):
        if self.question_timer:
            GLib.source_remove(self.question_timer)
            self.question_timer = 0
        if self.question:
            _, done, _ = self.question
            self.question = None
            self.stop_voice()
            done.set()
        return GLib.SOURCE_REMOVE

    def answer_question(self, text):
        if not self.question or not isinstance(text, str) or not text.strip():
            return
        text = text.strip()
        if len(text) > 500 or not text.isprintable():
            return
        _, done, result = self.question
        result.append(text)
        self.question = None
        if self.question_timer:
            GLib.source_remove(self.question_timer)
            self.question_timer = 0
        self.stop_voice()
        self.entry_requested = False
        self.entry.set_text("")
        done.set()
        self.render()

    def focus_entry(self):
        """Plain grab_focus() selects the whole text, so the next key erased what was already typed."""
        position = self.entry.get_position()
        self.entry.grab_focus_without_selecting()
        self.entry.set_position(position if position else -1)

    def fit_overlay(self):
        """A layer surface keeps its first size unless a different one is requested; answers were cut off."""
        self.fit_pending = 0
        window = self.overlay_window
        if window is not None and self.layer.get_visible():
            size = self.layer.get_preferred_size()[1]
            if size.width > 1 and size.height > 1 and window.get_default_size() != (size.width, size.height):
                window.set_default_size(size.width, size.height)
        return GLib.SOURCE_REMOVE

    def pointer_inside(self):
        """Never take a card away while the user points at it (reading, scrolling)."""
        return hasattr(self, "scroll") and self.scroll.get_visible() and bool(
            self.scroll.get_state_flags() & Gtk.StateFlags.PRELIGHT)

    def answer(self, text):
        """An answer in words: readable width, receipts folded away, copy button."""
        body, _, steps = text.partition("\n\n1. ")
        item = Gtk.Label(label=body.strip(), wrap=True, wrap_mode=Pango.WrapMode.WORD_CHAR, xalign=0,
                         max_width_chars=54, halign=Gtk.Align.START)
        item.add_css_class("agent-answer")
        self.feedback.append(item)
        if steps:
            rows = Gtk.Label(label="1. " + steps, wrap=True, wrap_mode=Pango.WrapMode.WORD_CHAR, xalign=0,
                             max_width_chars=58, halign=Gtk.Align.START)
            rows.add_css_class("agent-sub")
            count = len(re.findall(r"(?m)^\d+\. ", "1. " + steps))
            fold = Gtk.Expander(label=f"Yapılan adımlar ({count})", child=rows)
            fold.add_css_class("agent-steps")
            fold.connect("notify::expanded", lambda *_: (self.schedule_dismiss(120), GLib.timeout_add(50, self.fit_overlay)))
            self.feedback.append(fold)
        self.button("Kopyala", lambda: self.layer.get_clipboard().set(body.strip()))

    def cancel_dismiss(self):
        if self.dismiss_timer:
            GLib.source_remove(self.dismiss_timer)
            self.dismiss_timer = 0

    def schedule_dismiss(self, seconds=30):
        self.cancel_dismiss()
        if self.overlay_window is None or not self.layer.get_visible():
            return

        def expired():
            self.dismiss_timer = 0
            if self.busy or self.pending() or self.voice_state or self.entry_open or self.pointer_inside():
                self.schedule_dismiss()
            else:
                self.close()
            return GLib.SOURCE_REMOVE

        self.dismiss_timer = GLib.timeout_add(seconds * 1000, expired)

    def __init__(self):
        super().__init__(orientation=Gtk.Orientation.VERTICAL, spacing=6, hexpand=True)
        self.set_css_classes(["glass", "agent-card"])
        self.wake_enabled = wake_enabled()
        self.style = agent_style()
        self.paint_glass = False
        self.address = home_assistant.configuration()
        self.history = deque(maxlen=20)
        self.consumed = deque(maxlen=128)
        self.reply = None
        self.command = None
        self.busy = False
        self.generation = 0
        self.offline = self.address is None
        self.checked = False
        self.deadline = 0

        self.set_halign(Gtk.Align.CENTER)
        self.set_valign(Gtk.Align.CENTER)
        row = Gtk.Box(spacing=10)
        mini = Gtk.DrawingArea(content_width=36, content_height=36)
        mini.set_draw_func(self.draw_mini)
        row.append(mini)
        row.append(label("Ajan", "widget-title"))
        row.append(label("·  Ctrl K", "agent-sub"))
        self.trigger = Gtk.Button(child=row)
        self.trigger.connect("clicked", self.open)
        self.append(self.trigger)

        geometry = AGENT_STYLES[self.style]
        surface = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        surface.add_css_class("agent-layer")
        self.layer = AgentReveal(surface, visible=False, focusable=True, halign=Gtk.Align.CENTER,
                                 valign=Gtk.Align.END if self.style == "d" else Gtk.Align.START,
                                 margin_top=geometry["top"], margin_bottom=geometry["bottom"])
        self.layer.add_css_class("agent-style-" + self.style)
        self.panel = panel = column(4, halign=Gtk.Align.CENTER)
        surface.append(panel)
        self.orb = OrbArea(geometry["orb"])
        self.orb.set_draw_func(self.draw)
        self.orb.set_tooltip_text("Komut yazmak için tıklayın")
        card_click = Gtk.GestureClick(button=Gdk.BUTTON_PRIMARY)
        card_click.connect("released", self.card_clicked)
        surface.add_controller(card_click)
        self.mic = Gtk.Button(icon_name="microphone-sensitivity-muted-symbolic", halign=Gtk.Align.CENTER)
        self.mic.add_css_class("agent-mic")
        self.mic.connect("clicked", self.toggle_voice)
        self.status = label("", "agent-status", halign=Gtk.Align.CENTER)
        self.wave = Gtk.DrawingArea(content_width=168, content_height=22, halign=Gtk.Align.CENTER)
        self.wave.set_draw_func(self.draw)
        self.header = Gtk.Box(spacing=6, halign=Gtk.Align.CENTER,
                              orientation=Gtk.Orientation.HORIZONTAL if geometry["horizontal"]
                              else Gtk.Orientation.VERTICAL)
        self.header.add_css_class("agent-presence")
        panel.append(self.header)
        self.controls = Gtk.Box(spacing=4, halign=Gtk.Align.CENTER)
        self.arrange_style()
        self.feedback = column(4)
        self.feedback.add_css_class("agent-bubble")
        self.scroll = Gtk.ScrolledWindow(child=self.feedback, propagate_natural_height=True,
                                         propagate_natural_width=True, max_content_width=460,
                                         max_content_height=340, hscrollbar_policy=Gtk.PolicyType.NEVER)
        panel.append(self.scroll)
        self.actions = Gtk.Box(spacing=6, halign=Gtk.Align.CENTER)
        self.actions.add_css_class("agent-actions")
        panel.append(self.actions)
        self.entry = Gtk.Entry(placeholder_text="Laya’ya bir komut yazın", width_chars=24, max_width_chars=26,
                               max_length=4000, halign=Gtk.Align.CENTER, secondary_icon_name="go-next-symbolic")
        self.entry.update_property([Gtk.AccessibleProperty.LABEL], ["Ajan komutu"])
        self.entry.connect("activate", self.submit)
        self.entry.connect("icon-release", self.submit)
        self.entry.connect("changed", self.entry_changed)
        focus = Gtk.EventControllerFocus()
        focus.connect("leave", self.entry_left)
        self.entry.add_controller(focus)
        self.composer = Gtk.Revealer(transition_type=Gtk.RevealerTransitionType.SLIDE_DOWN,
                                     transition_duration=180, child=self.build_composer())
        self.composer.connect("notify::child-revealed", self.composer_settled)
        panel.append(self.composer)
        # The always-visible little orb; it hands over to the card while that is open.
        self.top = Gtk.Button(halign=Gtk.Align.CENTER, valign=Gtk.Align.START, margin_top=2,
                              tooltip_text="Ajan (Ctrl K)")
        self.top.add_css_class("agent-top")
        self.dot = OrbArea(44, self.top)
        self.dot.set_draw_func(self.draw_dot)
        top_row = Gtk.Box(spacing=4)
        top_row.append(self.dot)
        top_row.append(label("Ajan · Ctrl K", "agent-sub"))
        self.top.set_child(top_row)
        # A thin, input-transparent screen accent; it never becomes a glass surface.
        self.edge = Gtk.DrawingArea(visible=False, can_target=False, hexpand=True, vexpand=True,
                                    halign=Gtk.Align.FILL, valign=Gtk.Align.FILL)
        self.edge.set_draw_func(self.draw_edge)
        self.layer.on_progress = self.reveal_progress
        self.top.connect("clicked", self.open)
        keys = Gtk.EventControllerKey()
        keys.connect("key-pressed", lambda _c, key, _code, mods: self.key_pressed(key, mods))
        self.top.add_controller(keys)
        settings = Gtk.Settings.get_default()
        settings.connect("notify::gtk-enable-animations", self.motion_changed)
        self.display_level = 0
        self.seconds = self.phase_seconds = 0
        self.tick_id = self.last_tick = 0
        for area in (self.dot, self.layer):
            area.connect("map", self.sync_motion)
            area.connect("unmap", self.sync_motion)
        self.top.connect("map", self.check_once)
        self.connect("notify::visible", self.visibility_changed)
        self.render()

    def build_composer(self):
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
        row = Gtk.Box(spacing=4)
        row.append(self.entry)
        self.dictate_mic = Gtk.Button(icon_name="audio-input-microphone-symbolic",
                                     tooltip_text="Dikte: konuşmayı yazıya ekle")
        self.dictate_mic.connect("clicked", self.toggle_dictation)
        row.append(self.dictate_mic)
        send = Gtk.Button(icon_name="go-next-symbolic", tooltip_text="Gönder (Enter)")
        send.add_css_class("suggested-action")
        send.set_size_request(36, 36)
        send.connect("clicked", self.submit)
        row.append(send)
        box.append(row)
        options = Gtk.Box(spacing=6)
        self.model_button = Gtk.MenuButton(label="Otomatik")
        popover = Gtk.Popover()
        choices = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
        self.model_labels = {"auto": "Otomatik", "t0": "Hızlı·Laya (T0)",
            "t1": "Orta·Goose 4B (T1)", "t2": "Büyük·Qwen4-35B (T2)",
            "t3": "Ekran·Hibrit (T3)", "t4": "En akıllı·API (T4)"}
        self.api_available = False
        for key, title in self.model_labels.items():
            button = Gtk.Button(label=title)
            if key == "t4":
                self.api_button = button
                button.set_sensitive(False)
                button.set_label(title + " · yapılandırılmadı")
            button.connect("clicked", lambda _, key=key: (self.select_model(key), popover.popdown()))
            choices.append(button)
        popover.set_child(choices)
        self.model_button.set_popover(popover)
        try:
            saved = agent_style_path().with_name("agent-model").read_text().strip()
        except (OSError, UnicodeError):
            saved = "auto"
        self.selected_model = saved if saved in self.model_labels else "auto"
        self.model_button.set_label(self.model_labels[self.selected_model])
        options.append(self.model_button)
        self.auto_send = Gtk.CheckButton(label="Otomatik gönder", active=False)
        options.append(self.auto_send)
        box.append(options)
        return box

    def select_model(self, key):
        if key not in self.model_labels or key == "t4" and not self.api_available:
            return
        self.selected_model = key
        self.model_button.set_label(self.model_labels[key])
        atomic_text(agent_style_path().with_name("agent-model"), key + "\n")
        self.focus_entry()

    def toggle_dictation(self, *_):
        if self.dictating:
            self.stop_voice()
            self.dictating = False
            self.render()
            return
        if not isinstance(self.address, home_assistant.Endpoint) or self.busy or self.offline:
            return
        self.stop_voice()
        self.dictating = True
        self.start_voice(wake=False, dictate=True)
        self.show_entry()

    def arrange_style(self):
        geometry = (dict(AGENT_STYLES["c"], orb=AGENT_STYLES[self.style]["orb"] // 2)
                    if self.compact else AGENT_STYLES[self.style])
        # Reparent the existing controls; voice, entry and pending actions keep their state.
        for widget in (self.orb, self.wave, self.status, self.mic, self.controls):
            parent = widget.get_parent()
            if parent is not None:
                parent.remove(widget)
        self.header.set_orientation(Gtk.Orientation.HORIZONTAL if geometry["horizontal"]
                                    else Gtk.Orientation.VERTICAL)
        self.header.append(self.orb)
        if self.style == "d":
            self.header.append(self.wave)
            self.header.append(self.status)
        elif self.style == "c":
            self.header.append(self.status)
            self.header.append(self.wave)
        else:
            self.controls.append(self.status)
            self.controls.append(self.mic)
            self.header.append(self.controls)
            self.panel.insert_child_after(self.wave, self.header)
        if geometry["horizontal"]:
            self.header.append(self.mic)

    def apply_style(self, value):
        """Change presentation immediately, without restarting the agent or its work."""
        self.style = value if value in AGENT_STYLES else "a"
        geometry = (dict(AGENT_STYLES["c"], orb=AGENT_STYLES[self.style]["orb"] // 2)
                    if self.compact else AGENT_STYLES[self.style])
        for name in AGENT_STYLES:
            self.layer.remove_css_class("agent-style-" + name)
        self.layer.add_css_class("agent-style-" + ("c" if self.compact else self.style))
        self.layer.set_valign(Gtk.Align.END if self.style == "d" and self.overlay_window is None
                             else Gtk.Align.START)
        self.layer.set_margin_top(geometry["top"] if self.overlay_window is None else 0)
        self.layer.set_margin_bottom(geometry["bottom"] if self.overlay_window is None else 0)
        self.orb.set_content_width(geometry["orb"])
        self.orb.set_content_height(geometry["orb"])
        self.arrange_style()
        # A reveal in progress must snapshot the new layout, not its cached old texture.
        self.layer.texture = self.layer.bounds = None
        self.edge.set_visible(self.overlay_window is None and self.style == "b" and self.layer.get_visible())
        self.render()
        self.reveal_progress()

    def reveal_progress(self):
        self.orb.queue_draw()
        self.edge.queue_draw()

    def draw_edge(self, _area, ctx, width, height):
        if self.style != "b":
            return
        colors = {"listening": (.35, 1, .83), "speaking": (1, .48, .8)}
        color = colors.get(self.state, (.55, .46, 1))
        # Four narrow strokes, no fullscreen texture/blur or additional frame clock.
        for inset, alpha in ((2, .8), (4, .3), (7, .12), (10, .05)):
            ctx.set_source_rgba(*color, alpha * self.layer.progress)
            ctx.set_line_width(3)
            ctx.rectangle(inset, inset, max(0, width - inset * 2), max(0, height - inset * 2))
            ctx.stroke()

    def executing(self):
        return isinstance(self.address, home_assistant.Endpoint) and self.address.execute is True

    def change_mode(self, enabled):
        address = home_assistant.save_execute(enabled)
        self.stop_voice()
        self.cancel_retry()
        self.clear_pending()
        self.address = address
        self.offline = address is None
        self.checked = False
        self.render()
        self.check_once()
        self.ensure_wake()

    def mic_status(self, text):
        self.mic_label = text
        self.mic.set_icon_name("audio-input-microphone-symbolic" if self.voice
                               else "microphone-sensitivity-muted-symbolic")
        self.mic.set_tooltip_text(text + (" · Kapat (F8)" if self.voice else " · Aç"))
        self.mic.update_property([Gtk.AccessibleProperty.LABEL], [self.mic.get_tooltip_text()])
        if self.voice:
            self.mic.add_css_class("voice-enabled")
        else:
            self.mic.remove_css_class("voice-enabled")
        mode = "Gerçek kip" if self.executing() else "Kuru deneme"
        self.top.set_tooltip_text("Ajan (Ctrl K) · " + mode + " · " + text)
        self.dot.queue_draw()

    def stop_voice(self, *_):
        self.dictating = False
        if self.voice is None:
            return
        stream, self.voice = self.voice, None
        stream.stop()
        self.mic_status("Mikrofon kapalı")
        self.voice_reset()

    def clear_voice_deadline(self):
        if self.voice_deadline:
            GLib.source_remove(self.voice_deadline)
            self.voice_deadline = 0

    def voice_reset(self):
        self.clear_voice_deadline()
        self.ignore_voice = False
        if self.voice_state:
            self.voice_state = self.command = None
            self.level = 0
        self.render()

    def change_wake(self, enabled):
        save_wake_enabled(enabled)
        self.wake_enabled = enabled
        if enabled:
            self.ensure_wake()
        else:
            self.stop_voice()
            self.end_wake()
        self.sync_privacy()

    def sync_privacy(self):
        self.top.set_visible(not self.suppressed and (self.wake_enabled or (self.get_visible() and not self.layer.get_visible())))

    def ensure_wake(self, *_):
        if self.wake_enabled and not self.entry_requested and self.voice is None and isinstance(self.address, home_assistant.Endpoint):
            self.start_voice()

    def end_wake(self, *, reconnect=True):
        if self.wake_session and not self.busy and not self.pending():
            self.wake_session = False
            self.voice_reset()
            self.close()
        if reconnect:
            self.ensure_wake()

    def start_voice(self, wake=None, dictate=False):
        def notify(event):
            GLib.idle_add(self.voice_event, stream, event)
        self.voice = stream = home_voice.Stream(self.address, notify, wake=self.wake_enabled if wake is None else wake, **({"dictate": True} if dictate else {}))
        self.mic_status("Mikrofon bağlanıyor")
        self.render()
        self.sync_privacy()
        stream.start()

    def toggle_voice(self, *_):
        if self.voice:
            if self.wake_enabled:
                self.change_wake(False)
            else:
                self.stop_voice()
        elif (isinstance(self.address, home_assistant.Endpoint) and self.get_visible()
              and not self.busy and not self.offline and not self.pending()):
            self.start_voice()

    def voice_event(self, stream, data):
        if self.voice is not stream:
            return GLib.SOURCE_REMOVE
        if self.dictating:
            event = data["event"]
            if event == "dictation":
                text = self.entry.get_text().rstrip()
                self.entry.set_text((text + " " if text else "") + data["text"])
                self.entry.set_position(-1)
                self.stop_voice()
                self.dictating = False
                self.render()
                self.show_entry()
                if self.auto_send.get_active():
                    self.submit()
            elif event == "connected":
                self.mic_status("Dikte açık · Konuşun")
            elif event == "partial":
                self.entry.set_placeholder_text(data["text"])
            elif event in ("disabled", "retry"):
                self.stop_voice()
                self.dictating = False
                self.render()
            return GLib.SOURCE_REMOVE
        if self.question:
            event = data["event"]
            if event == "connected":
                self.mic_status("Dinleme açık · Yanıtınızı söyleyin")
            elif event in ("level", "speech_level"):
                self.level = min(1, max(0, data["level"]))
            elif event in ("partial", "transcript"):
                self.question_heard = data["text"]
                self.render()
            elif event == "text":
                self.answer_question(data["text"])
            elif event == "idle" and data.get("reason") == "cancelled":
                self.stop()
            elif event in ("disabled", "retry"):
                self.mic_status("Ses bağlantısı yok · Yanıtınızı yazabilirsiniz")
            return GLib.SOURCE_REMOVE
        event = {"listening": "wake", "transcript": "partial"}.get(data["event"], data["event"])
        if event == "wake" and self.busy:
            self.ignore_voice = True
        if self.ignore_voice and event not in ("retry", "disabled"):
            if event in ("idle", "decision"):
                self.ignore_voice = False
                if data.get("reason") == "cancelled" and self.busy:
                    self.stop()
            return GLib.SOURCE_REMOVE
        if event == "disabled":
            self.stop_voice()
            self.mic_status("Mikrofon kapalı · Ayarları kontrol edin")
            self.render()
            self.end_wake(reconnect=False)
        elif event == "retry":
            self.mic_status("Akış kesildi · Yeniden bağlanıyor")
            self.voice_reset()
            self.end_wake()
        elif event == "connected":
            self.mic_status("Dinleme açık")
            self.render()
        elif event == "wake":
            if self.busy or self.pending() or self.entry.get_text().strip():
                if self.wake_enabled:
                    self.ignore_voice = True
                else:
                    self.stop_voice()
                return GLib.SOURCE_REMOVE
            self.reply = self.command = None
            self.entry_requested = False
            self.cancel_entry_timer()
            self.clear_voice_deadline()

            def expired():
                self.voice_deadline = 0
                if stream is self.voice and self.voice_state:
                    self.stop_voice()
                    self.finish(dict(status="error", message="Sesli komut zaman aşımına uğradı."))
                return GLib.SOURCE_REMOVE

            self.voice_deadline = GLib.timeout_add(190_000, expired)
            self.wake_session = self.wake_enabled
            self.offline = False
            self.voice_state = "listening"
            self.level = 0
            self.open()
            self.render()
        elif event in ("level", "speech_level"):
            self.level = min(1, max(0, data["level"]))
            # The visible orb's throttled clock samples this value. Audio
            # notifications must not add another stream of redraws.
        elif event == "speaking":
            if self.pending() or self.busy:
                return GLib.SOURCE_REMOVE
            # Presentation-only hook for a playback notifier; never starts audio.
            self.voice_state = "speaking"
            self.level = min(1, len(data.get("text", "")) / 120)
            self.render()
        elif event == "spoken":
            self.voice_reset()
        elif event == "partial":
            self.command = data["text"]
            self.render()
        elif event in ("thinking", "text"):
            self.voice_state = "thinking"
            self.command = data.get("text")
            self.render()
        elif event == "idle":
            if data.get("reason") == "error":
                self.mic_status("Dinleme açık · Tanıma hatası")
            self.voice_reset()
            self.end_wake()
        elif event == "decision":
            if self.voice_state != "thinking" or not self.command:
                self.stop_voice()
                return GLib.SOURCE_REMOVE
            self.clear_voice_deadline()
            self.voice_state = None
            self.level = 0
            reply = data["card"]
            try:
                validate_reply(reply, "/ask", None)
            except ValueError:
                self.voice_state = "thinking"
                self.stop_voice()
                self.finish(dict(status="error", message="Sesli komut için geçerli bir plan gelmedi."))
                return GLib.SOURCE_REMOVE
            if (current_desktop() in ("windows", "zorin") or
                    self.executing() and self.address.agent and (self.address.freefall or reply.get("agent_route") is True)):
                self.start("/ask", {"text": self.command, "source": "heard"})
                return GLib.SOURCE_REMOVE
            self.accept(reply)
            if self.pending() and not self.wake_enabled:
                self.stop_voice()
        return GLib.SOURCE_REMOVE

    def visibility_changed(self, *_):
        if not self.get_visible():
            if not self.wake_enabled:
                self.stop_voice()
            self.cancel_retry()
            self.clear_pending()
            self.close()
        self.sync_privacy()

    def cancel_entry_timer(self):
        if self.entry_timer:
            GLib.source_remove(self.entry_timer)
            self.entry_timer = 0

    def entry_changed(self, *_):
        self.schedule_dismiss()
        self.cancel_entry_timer()
        previous = getattr(self, "route_timer", 0)
        if previous:
            GLib.source_remove(previous)
        self.route_timer = 0
        text = self.entry.get_text().strip()
        if text and self.selected_model == "auto" and not self.question and not self.busy and getattr(self.address, "agent", False):
            delay = max(350, int((2 - (time.monotonic() - getattr(self, "route_last", 0))) * 1000))
            self.route_timer = GLib.timeout_add(delay, self.preview_route, text)
        if not self.question and self.entry_open and self.entry.get_visible() and not self.entry.get_text().strip():
            self.entry_timer = GLib.timeout_add(120_000, self.entry_timeout)

    def preview_route(self, text):
        self.route_timer = 0
        # No plan, tools, or execution flag; discard results after any edit/submit.
        address = self.address
        self.route_last = time.monotonic()
        def work():
            try:
                result = home_assistant.request(address, "/partial", {"text": text}, 3)
            except (OSError, ValueError, home_assistant.AssistantError):
                return
            def apply():
                if not self.busy and self.entry.get_text().strip() == text:
                    self.speculative_route = result["routing"]
                return GLib.SOURCE_REMOVE
            GLib.idle_add(apply)
        threading.Thread(target=work, daemon=True).start()
        return GLib.SOURCE_REMOVE

    def entry_timeout(self):
        self.entry_timer = 0
        root = self.layer.get_root()
        focus = root.get_focus() if root else None
        if focus is not None and (focus == self.entry or focus.is_ancestor(self.entry)):
            self.entry_timer = GLib.timeout_add(120_000, self.entry_timeout)
            return GLib.SOURCE_REMOVE
        return self.expire_entry()

    def expire_entry(self, restore_focus=True):
        self.cancel_entry_timer()
        if not self.entry.get_text().strip():
            root = self.layer.get_root()
            focus = root.get_focus() if root else None
            focused = focus is not None and (focus == self.entry or focus.is_ancestor(self.entry))
            self.entry_requested = False
            self.sync_entry()
            if restore_focus and focused and self.layer.get_visible() and self.layer.get_sensitive():
                self.layer.grab_focus()
            self.ensure_wake()
        return GLib.SOURCE_REMOVE

    def entry_left(self, *_):
        # Choosing a model or pasting via the context menu must keep the draft open.
        self.entry_changed()

    def show_entry(self, *_):
        # An explicit click switches a listening card to typing. sync_entry()
        # deliberately hides the editor during voice capture; without this
        # handover a successfully delivered pointer click appears to do nothing.
        if (self.voice or self.voice_state) and not self.dictating and not self.question and not self.busy:
            self.stop_voice()
            self.wake_session = False
        self.entry_requested = True
        self.entry_focus_requested = True
        self.sync_entry()
        if self.entry_open:
            self.focus_entry()
            self.entry_changed()

    def sync_entry(self):
        editable = bool(self.question) or self.state in ("idle", "done", "rejected", "cancelled", "error") or (
            self.state == "thinking" and not self.voice_state)
        visible = editable and (self.entry_requested or bool(self.entry.get_text().strip()))
        self.entry_open = visible
        if not visible:
            self.cancel_entry_timer()
        self.entry.set_can_target(visible)
        self.entry.set_can_focus(visible)
        if hasattr(self, "composer"):
            moving = animations(self.layer)
            self.composer.set_transition_duration(180 if moving else 0)
            if visible:
                self.entry.set_visible(True)
            self.composer.set_reveal_child(visible)
            if visible and not getattr(self, "fit_pending", 0):
                self.fit_pending = GLib.idle_add(self.fit_overlay)
            if not visible and (not moving or not self.composer.get_child_revealed()):
                self.entry.set_visible(False)
        else:
            self.entry.set_visible(visible)

    def composer_settled(self, *_):
        # The first click may open a previously unmapped entry. Retry its GTK
        # focus after the reveal allocation; mapping the overlay never does so.
        if self.entry_focus_requested and self.entry_requested and self.entry_open and self.composer.get_child_revealed():
            self.entry_focus_requested = False
            self.focus_entry()
        if not self.composer.get_reveal_child() and not self.composer.get_child_revealed():
            self.entry.set_visible(False)
        self.fit_overlay()

    def card_clicked(self, gesture, _count, x, y):
        surface = gesture.get_widget()
        target = surface.pick(x, y, Gtk.PickFlags.DEFAULT)
        while target is not None and target is not surface:
            if isinstance(target, (Gtk.Button, Gtk.Entry, Gtk.MenuButton, Gtk.CheckButton)):
                return
            target = target.get_parent()
        self.show_entry()

    def motion_changed(self, *_):
        self.sync_motion()
        self.sync_entry()
        if self.layer.clock_id is not None and not animations(self.layer):
            finish = self.layer.finished
            self.layer.settle(self.layer.target)
            if finish:
                finish()

    def open(self, source=None):
        if self.overlay_window is not None:
            # show(), not present(): the focused application keeps its keyboard.
            self.overlay_window.set_visible(not self.suppressed)
        self.schedule_dismiss()
        if source is not None:
            self.entry_requested = True
        if self.layer.get_visible():
            self.sync_entry()
            if self.layer.target == 0:
                self.layer.set_sensitive(True)
                self.layer.animate_to(1)
            self.focus_card()
            if self.entry_requested:
                self.entry_changed()
            return
        self.top.set_visible(self.wake_enabled and not self.suppressed)
        self.trigger.set_opacity(0)
        self.trigger.set_can_target(False)
        self.trigger.set_can_focus(False)
        self.edge.set_visible(self.overlay_window is None and self.style == "b")
        self.layer.set_visible(True)
        self.render()
        self.layer.animate_to(1)
        self.schedule_dismiss()
        if self.entry_requested:
            self.entry_changed()

    def close(self):
        if self.dictating:
            self.stop_voice()
        self.cancel_dismiss()
        self.cancel_entry_timer()
        self.entry_requested = False
        self.sync_entry()
        if (self.get_visible() and self.layer.get_mapped()
                and animations(self.layer)):
            if self.layer.target != 0:
                self.layer.set_sensitive(False)
                self.layer.animate_to(0, self.hide_card)
            return
        self.hide_card()

    def hide_card(self):
        self.layer.settle(0)
        self.layer.set_visible(False)
        self.layer.set_sensitive(True)
        self.sync_privacy()
        if hasattr(self, "trigger"):
            self.trigger.set_opacity(1)
            self.trigger.set_can_target(True)
            self.trigger.set_can_focus(True)
            self.edge.set_visible(False)
        if self.overlay_window is not None:
            self.overlay_window.set_visible(False)
        elif self.top.get_mapped():
            self.top.grab_focus()
        if self.get_visible():
            self.ensure_wake()

    def draw_dot(self, area, ctx, width, height):
        ctx.translate(width / 2, height / 2)
        # Permanent privacy indicator, including when animations are disabled.
        ctx.arc(15, -14, 4, 0, 6.284)
        if self.voice:
            ctx.set_source_rgb(*((.25, .94, .72) if self.mic_label.startswith("Dinleme")
                                 else (1, .7, .2)))
            ctx.fill()
        else:
            ctx.set_line_width(1.5)
            ctx.set_source_rgba(.75, .81, .88, .85)
            ctx.stroke()
        ctx.scale(.185, .185)
        draw_orb(ctx, self.state, self.seconds, miniature=True,
                 level=self.display_level if area.moving else self.level,
                 hover=area.hover, press=area.press, phase_seconds=self.phase_seconds)

    def draw_mini(self, area, ctx, width, height):
        ctx.translate(width / 2, height / 2)
        ctx.scale(.135, .135)
        draw_orb(ctx, self.state, miniature=True)

    def draw(self, area, ctx, width, height):
        ctx.translate(width / 2, height / 2)
        if area is self.wave:
            draw_wave(ctx, self.seconds, self.state, self.level)
        else:
            scale = min(width, height) / 338
            ctx.scale(scale, scale)
            draw_orb(ctx, self.state, self.seconds,
                     level=self.display_level if area.moving else self.level,
                     hover=area.hover, press=area.press, t_since_tap=area.age,
                     ripple=False, phase_seconds=self.phase_seconds)

    def stop_motion(self, *_):
        if self.tick_id:
            self.moving_area.remove_tick_callback(self.tick_id)
            self.moving_area.moving = False
            self.tick_id = 0

    def sync_motion(self, *_):
        self.stop_motion()
        if self.layer.get_mapped():
            area = self.orb
            self.wave.queue_draw()
        elif self.dot is not None and self.dot.get_mapped():
            area = self.dot
        else:
            return
        area.moving = self.state != "offline" and animations(area)
        if area.moving:
            self.moving_area = area
            self.last_tick = 0
            self.tick_id = area.add_tick_callback(self.tick)
        else:
            self.seconds = self.phase_seconds = 0
        area.refresh()

    def tick(self, area, clock):
        if not animations(area):
            self.tick_id = 0
            self.sync_motion()
            return GLib.SOURCE_REMOVE
        now = clock.get_frame_time()
        state = self.state
        revealing = self.layer.clock_id is not None
        active = (revealing or area.tapped is not None or area.down != area.press
                  or area.inside != area.hover or state in ("thinking", "listening", "speaking"))
        if not revealing and now < area.next_frame:
            return GLib.SOURCE_CONTINUE
        dt = max(0, (now - self.last_tick) / 1_000_000) if self.last_tick else 0
        self.last_tick = now
        self.seconds += dt
        self.display_level += (self.level - self.display_level) * min(1, dt / .09)
        # Integrate speed so a reply doesn't jump back to the initial angles.
        self.phase_seconds += dt * motion_speed(state)
        area.advance(now, dt, 16_000 if revealing else 33_333 if active else 80_000)
        if self.wave.get_visible():
            self.wave.queue_draw()
        return GLib.SOURCE_CONTINUE

    def key_pressed(self, key, modifiers=0):
        if key == Gdk.KEY_Escape:
            return self.escape()
        blocked = modifiers & (Gdk.ModifierType.CONTROL_MASK | Gdk.ModifierType.ALT_MASK
                               | Gdk.ModifierType.SUPER_MASK)
        if blocked:
            return False
        if self.state == "unsure" and Gdk.KEY_1 <= key <= Gdk.KEY_3:
            index = key - Gdk.KEY_1
            if index < len(self.buttons) and (not self.reply or index < len(self.reply["alternatives"])):
                self.buttons[index].emit("clicked")
            return True
        if self.buttons and self.entry_open and self.state not in ("confirm", "unsure"):
            focus = self.layer.get_root().get_focus()
            if focus and (focus == self.entry or focus.is_ancestor(self.entry)):
                return False
        if self.buttons and key in (Gdk.KEY_Up, Gdk.KEY_Down, Gdk.KEY_Left, Gdk.KEY_Right):
            step = 1 if key in (Gdk.KEY_Down, Gdk.KEY_Right) else -1
            current = next((i for i, button in enumerate(self.buttons) if button.has_focus()), 0)
            self.buttons[(current + step) % len(self.buttons)].grab_focus()
            return True
        if self.state not in ("confirm", "unsure", "listening", "speaking", "offline") and not self.voice_state:
            char = Gdk.keyval_to_unicode(key)
            printable = isinstance(char, int) and char and chr(char).isprintable()
            if printable and self.entry_open:
                focus = self.layer.get_root().get_focus()
                if not (focus and (focus == self.entry or focus.is_ancestor(self.entry))):
                    # The box is still sliding open and has no focus yet: keep what is typed meanwhile.
                    self.entry.set_text(self.entry.get_text() + chr(char))
                    self.entry.set_position(-1)
                    return True
            if printable and not self.entry_open:
                self.open()
                self.show_entry()
                if not self.entry_open:
                    return False
                self.entry.set_text(chr(char))
                self.entry.set_position(-1)
                return True
        return False

    def check_once(self, *_):
        if self.address is not None and not self.busy and not self.retry_timer and (
                not self.checked or self.offline):
            self.checked = True
            self.start("/health")

    def cancel_retry(self):
        if self.retry_timer:
            GLib.source_remove(self.retry_timer)
            self.retry_timer = 0

    def retry(self):
        self.retry_timer = 0
        self.check_once()
        return GLib.SOURCE_REMOVE

    def schedule_retry(self):
        if isinstance(self.address, home_assistant.Endpoint) and self.get_visible() and not self.retry_timer:
            self.retry_seconds = self.retry_delay
            self.retry_timer = GLib.timeout_add(self.retry_seconds * 1000, self.retry)
            self.retry_delay = min(60, self.retry_delay * 2)

    def clear_pending(self):
        self.cancel_question()
        self.progress = None
        if self.running:
            self.running.set()
            self.running = None
        self.health = False
        self.generation += 1
        self.stop_deadline()
        self.busy = False
        self.reply = self.command = None

    def stop_deadline(self):
        if self.deadline:
            GLib.source_remove(self.deadline)
            self.deadline = 0

    def clear_history(self):
        self.stop_voice()
        self.clear_pending()
        self.history.clear()
        self.entry.set_text("")
        self.render()
        if self.offline:
            self.schedule_retry()
        self.end_wake()

    def pending(self):
        return self.reply and self.reply["status"] in ("confirm", "unsure")

    def stop(self):
        self.stop_voice()
        self.clear_pending()
        self.entry.set_text("")
        self.finish(dict(status="cancelled", message="Durduruldu. Başlamış işlemler geri alınmadı."))

    def submit(self, *_):
        text = self.entry.get_text().strip()
        if self.question and text.casefold().rstrip(".!?") != "dur":
            self.answer_question(text)
            return
        if text.casefold().rstrip(".!?") == "dur":
            self.stop()
            return
        if text and self.health and not self.offline:
            self.clear_pending()
        if text and not self.busy and not self.offline and not self.pending():
            self.command = text
            self.entry_requested = False
            self.reply = None
            self.entry.set_text("")
            self.start("/ask", {"text": text, **({"model": self.selected_model} if self.selected_model != "auto" else {})})

    def decide(self, path, **decision):
        status = {"/confirm": "confirm", "/choose": "unsure"}[path]
        if self.busy or not self.reply or self.reply["status"] != status:
            return
        if path == "/confirm" and (set(decision) != {"approve"} or type(decision["approve"]) is not bool):
            return
        if path == "/choose" and (set(decision) != {"tool"} or decision["tool"] not in {
            item["tool"] for item in self.reply["alternatives"]
        }):
            return
        self.start(path, {"id": self.reply["id"], **decision})

    def rewrite(self):
        text = self.command
        self.finish({"status": "cancelled", "message": "Seçim iptal edildi."})
        self.entry_requested = True
        self.entry.set_text(text or "")
        self.reset()

    def escape(self):
        if self.dictating:
            self.stop_voice()
        if self.question:
            self.stop()
            return True
        if self.voice_state:
            self.stop_voice()
            self.end_wake()
            return True
        if self.busy and not self.health:
            self.stop()
            return True
        if self.offline or self.busy:
            self.close()
            return True
        if self.pending() and self.reply["status"] == "confirm":
            self.decide("/confirm", approve=False)
        elif self.pending():
            self.finish({"status": "cancelled", "message": "Seçim iptal edildi."})
        elif self.entry_requested:
            self.entry.set_text("")
            self.entry_requested = False
            self.cancel_entry_timer()
            self.sync_entry()
            self.layer.grab_focus()
            self.ensure_wake()
        elif self.reply:
            self.reply = None
            self.render()
        else:
            self.close()
        return True

    def start(self, path, payload=None):
        if self.busy or self.address is None:
            return
        agent = path == "/ask" and self.executing() and self.address.agent is True
        if not self.wake_enabled and not (agent and payload and payload.get("source") == "heard"):
            self.stop_voice()
        self.cancel_retry()
        self.busy = True
        self.health = path == "/health"
        self.generation += 1
        generation, address = self.generation, self.address
        timeout = (home_eller.HANDS_TIMEOUT if agent and self.address.freefall else
                   home_eller.TIMEOUT if agent else TIMEOUT)
        cancel = self.running = threading.Event() if agent else None
        self.progress = "Düşünüyor…" if agent else None
        self.render()

        def show(text):
            if generation == self.generation:
                self.progress = text
                self.render()
            return GLib.SOURCE_REMOVE

        def desktop(target):
            if self.on_desktop:
                GLib.idle_add(self.on_desktop, target)

        def confirm(kind, detail, cancelled):
            if generation != self.generation or cancelled.is_set():
                return False
            return home_freefall.confirm_dialog(kind, detail, cancelled, self.address.freefall)

        def dispatch():
            try:
                request_payload = dict(payload or {}, desktop=current_desktop()) if path == "/ask" else payload
                if isinstance(address, home_assistant.Endpoint):
                    reply = home_assistant.request(address, path, request_payload, timeout, cancel=cancel,
                                                   progress=lambda s: GLib.idle_add(show, s), desktop=desktop,
                                                   confirm=confirm, ask_user=self.ask_user)
                    if path != "/health" and not isinstance(reply, home_eller.LocalResult):
                        validate_reply(reply, path, payload)
                else:
                    reply = AgentClient(address).request(path, request_payload)
                offline = False
            except home_assistant.AssistantError as error:
                reply = {"status": "error", "message": str(error)}
                offline = True
            except TimeoutError:
                reply = {"status": "error", "message": "Ajan servisi zamanında yanıt vermedi."}
                offline = True
            except ConnectionAbortedError:
                reply = {"status": "cancelled", "message": "Durduruldu. Başlamış işlemler geri alınmadı."}
                offline = False
            except OSError:
                reply = {"status": "error", "message": "Ajan servisine ulaşılamadı."}
                offline = True
            except (ValueError, RecursionError, http.client.HTTPException):
                reply = {"status": "error", "message": "Ajan servisinden geçerli bir yanıt alınamadı."}
                offline = True
            GLib.idle_add(self.received, generation, path, reply, offline)

        def expired():
            self.deadline = 0
            return self.received(generation, path, {
                "status": "error", "message": "Ajan servisi zamanında yanıt vermedi.",
            }, True)

        self.deadline = GLib.timeout_add(timeout * 1000, expired)
        threading.Thread(target=dispatch, daemon=True).start()

    def received(self, generation, path, reply, offline):
        if generation != self.generation:
            return GLib.SOURCE_REMOVE
        self.cancel_question()
        self.generation += 1
        self.stop_deadline()
        self.busy = self.health = False
        if self.running:
            self.running.set()
            self.running = None
        self.progress = None
        self.offline = offline
        if offline:
            self.schedule_retry()
        else:
            self.retry_delay = 1
        if path == "/health":
            if hasattr(self, "api_button"):
                self.api_available = reply.get("api_configured") is True
                self.api_button.set_sensitive(self.api_available)
                self.api_button.set_label(self.model_labels["t4"] + ("" if self.api_available else " · yapılandırılmadı"))
                if self.selected_model == "t4" and not self.api_available:
                    self.select_model("auto")
            self.reply = None if reply.get("ok") else reply
            self.render()
        else:
            if (path == "/confirm" and reply["status"] == "done" and reply.get("exec") == "client"
                    and isinstance(self.address, home_assistant.Endpoint)
                    and (not self.reply or self.reply.get("status") != "confirm"
                         or self.reply["id"] != reply["id"]
                         or json.dumps(self.reply["plan"], sort_keys=True) != json.dumps(reply.get("plan"), sort_keys=True))):
                reply = dict(status="rejected", message="Onaylanan plan değişti. İşlem yapılmadı.")
            if path in ("/confirm", "/choose") and reply["status"] == "error" and self.reply:
                reply = self.reply | reply | {"result": None}
            self.accept(reply)
        self.ensure_wake()
        return GLib.SOURCE_REMOVE

    def accept(self, reply):
        if isinstance(reply, home_eller.LocalResult):
            self.finish(reply)
            if self.on_levels:
                self.on_levels()
            return
        if (isinstance(self.address, home_assistant.Endpoint) and not self.executing()
                and reply.get("exec") == "client" and reply["status"] in ("done", "confirm")):
            steps = [action_name(p["tool"]) + (" · " + ", ".join(str(v) for v in p["args"].values())
                                               if p["args"] else "") for p in reply["plan"]]
            self.finish(dict(status="done", message="Önizleme · İşlem yapılmadı.", result=" → ".join(steps)))
            return
        # Harmless "confirm" cards run as before; risky ones wait for the user's button (/confirm).
        if (not self.executing() or reply["status"] not in ("done", "confirm")
                or (reply["status"] == "confirm" and home_assistant.risky(reply))):
            self.finish(reply)
            return
        if reply.get("exec") != "client":
            self.finish(dict(status="rejected", message="Sunucu laptop planını desteklemiyor."))
            return
        if reply["id"] in self.consumed:
            self.finish(dict(status="rejected", message="Bu plan zaten işlendi."))
            return
        self.consumed.append(reply["id"])
        self.busy = True
        self.generation += 1
        generation, address = self.generation, self.address
        cancel = self.running = threading.Event()
        self.reply = None
        self.render()

        def completed(local):
            if generation == self.generation:
                self.stop_deadline()
                self.generation += 1
                self.busy = False
                self.running = None
                self.finish(local)
                if self.on_levels and any(p["tool"] in ("parlaklik_ayarla", "geri_al") for p in reply["plan"]):
                    self.on_levels()
            return GLib.SOURCE_REMOVE

        def expired():
            self.deadline = 0
            cancel.set()
            return completed(dict(status="error", message="Yerel işlem zaman aşımına uğradı."))

        def desktop(target):
            if self.on_desktop:
                GLib.idle_add(self.on_desktop, target)

        def work():
            try:
                local, rows = home_assistant.execute_plan(reply, cancel, desktop)
            except Exception:
                local, rows = dict(status="error", message="Yerel işlem tamamlanamadı."), []
            GLib.idle_add(completed, local)
            if rows and reply.get("report") == 1:
                try:
                    home_assistant.request(address, "/tool_result", {"id": reply["id"], "steps": rows}, 3)
                except (home_assistant.AssistantError, OSError, ValueError, RecursionError):
                    pass  # Lost receipt never retries an action or hides its local result.

        self.deadline = GLib.timeout_add((home_tools.PLAN_SECONDS + 1) * 1000, expired)
        threading.Thread(target=work, daemon=True).start()

    def finish(self, reply):
        self.reply = reply
        if self.command is not None:
            record = (self.command, reply)
            if self.history and self.history[0][1]["status"] in ("confirm", "unsure"):
                self.history[0] = record
            else:
                self.history.appendleft(record)
            if not self.pending():
                self.command = None
        self.render()
        self.end_wake()
        if not self.pending():
            # Four seconds are enough for "Ses %40", not for an answer.
            size = len(reply.get("result") or reply.get("message") or "")
            self.schedule_dismiss(5 if size < 60 else min(180, 20 + size // 12))

    def reset(self):
        self.reply = None
        self.render()

    def caption(self, text, style="agent-sub"):
        if text:
            item = Gtk.Label(label=text, wrap=True, wrap_mode=Pango.WrapMode.WORD_CHAR,
                             justify=Gtk.Justification.CENTER,
                             max_width_chars=28, halign=Gtk.Align.CENTER)
            item.add_css_class(style)
            self.feedback.append(item)

    def button(self, title, callback, style="primary"):
        button = Gtk.Button(label=title)
        button.add_css_class(style)
        reply = self.reply
        button.connect("clicked", lambda _: callback() if self.reply is reply else None)
        self.actions.append(button)
        self.buttons.append(button)
        return button

    def focus_card(self):
        if self.overlay_window is not None and not self.overlay_window.is_active():
            return
        if self.entry_open:
            return self.focus_entry()
        focus = self.buttons[0] if self.buttons else self.layer
        focus.grab_focus()

    def render(self):
        reply = self.reply or {}
        self.state = ("offline" if self.offline else "listening" if self.question else "thinking" if self.busy
                      else self.voice_state or reply.get("status", "idle"))
        state = self.state
        for name in ("idle", "listening", "thinking", "speaking", "done", "offline",
                     "confirm", "unsure", "error", "cancelled", "rejected", "escalate"):
            self.layer.remove_css_class("agent-" + name)
        self.layer.add_css_class("agent-" + state)
        if self.voice:
            self.layer.add_css_class("voice-enabled")
        else:
            self.layer.remove_css_class("voice-enabled")
        if hasattr(self, "dictate_mic"):
            self.dictate_mic.set_sensitive(isinstance(self.address, home_assistant.Endpoint) and not self.busy and not self.offline)
            self.dictate_mic.set_tooltip_text("Dikteyi durdur" if self.dictating else "Dikte: konuşmayı yazıya ekle")
            if self.dictating:
                self.dictate_mic.add_css_class("suggested-action")
            else:
                self.dictate_mic.remove_css_class("suggested-action")
        if hasattr(self, "mic"):
            self.mic.set_visible(isinstance(self.address, home_assistant.Endpoint))
            self.mic.set_sensitive(bool(self.voice or (not self.busy and not self.offline and not self.pending())))
            self.mic_status(self.mic_label)
        clear(self.feedback)
        clear(self.actions)
        self.buttons = []
        self.actions.set_orientation(Gtk.Orientation.VERTICAL if state == "unsure"
                                     else Gtk.Orientation.HORIZONTAL)
        self.sync_entry()
        self.entry.set_placeholder_text("Durdurmak için dur yazın" if self.busy and not self.health
                                        else "Laya’ya bir komut yazın")
        active = state in ("listening", "thinking", "speaking")
        self.wave.set_visible(active or getattr(self, "style", "a") == "d")
        if hasattr(self, "status"):
            self.status.set_label({"idle": "Nasıl yardımcı olayım?", "listening": "Dinliyorum…",
                                   "thinking": "Düşünüyorum…", "speaking": "Konuşuyorum…"}.get(state, ""))
            self.status.set_visible(state in ("idle", "listening", "thinking", "speaking"))
        command = self.command or (self.history[0][0] if self.history and self.history[0][1] is reply else None)
        if command and not active and state != "idle":
            self.caption(f"“{command}”")
        message = reply.get("message", "")
        result = reply.get("result")
        if state == "idle":
            pass  # The orb, compact status and microphone are the entire idle UI.
        elif state in ("listening", "speaking"):
            self.button("Dur", self.stop)
        elif state == "thinking":
            if self.progress:
                self.caption(self.progress)
            if not self.health:
                self.button("Dur", self.stop)
        elif state == "offline":
            if self.address is None:
                self.caption("Asistan yapılandırılmadı", "agent-title")
                self.caption("Bağlantıyı assistant.toml dosyasında etkinleştirin.")
                self.button("Kapat", self.close)
            else:
                self.caption("Laya çevrimdışı", "agent-title")
                self.caption(message)
                if self.busy:
                    self.caption("Bağlantı yeniden deneniyor.")
                else:
                    if self.retry_timer:
                        self.caption(f"{self.retry_seconds} sn sonra yeniden denenecek.")
                    self.button("Yeniden dene", lambda: self.start("/health"))
        else:
            local = isinstance(self.address, home_assistant.Endpoint)
            preview = local and not self.executing()
            if local and state == "confirm":
                self.caption("Planı önizleyelim mi?" if preview else "Planı uygulayalım mı?", "agent-title")
                for step in reply["plan"]:
                    self.caption(action_name(step["tool"]) + ("\n" + targets(step) if step["args"] else ""),
                                 "agent-target")
                if preview:
                    self.caption("Kuru deneme · İşlem yapılmaz.")
            else:
                body = result or message or STATUSES[state]
                if state == "done" and local and isinstance(reply, home_eller.LocalResult) and result and (
                        "\n\n1. " in result or not result.startswith("1. ")):
                    self.answer(result)
                elif len(body) > 160:
                    self.caption(message if result else STATUSES[state], "agent-title")
                    self.caption(body)
                else:
                    self.caption(body, "agent-title")
                if result and message and result != message and len(body) <= 160 and "\n\n1. " not in result:
                    self.caption(message)
            if state == "confirm":
                if not local:
                    target = targets(reply)
                    if not target and reply["tool"] == "dosya_sil":
                        target = "Servis dosya yolu belirtmedi."
                    self.caption(target, "agent-target")
                    if reply["tool"] == "dosya_sil":
                        self.caption("Bu işlem geri alınamaz.")
                self.button("Vazgeç", lambda: self.decide("/confirm", approve=False))
                self.button("Önizle" if preview else "Uygula" if local else action_name(reply["tool"]),
                            lambda: self.decide("/confirm", approve=True),
                            "primary" if preview else "agent-danger")
            elif state == "unsure":
                for i, option in enumerate(reply["alternatives"], 1):
                    tool = option["tool"]
                    row = Gtk.Box(spacing=12)
                    row.append(Gtk.Image(icon_name="go-next-symbolic"))
                    row.append(label(action_name(tool), hexpand=True, wrap=True,
                                     wrap_mode=Pango.WrapMode.WORD_CHAR, max_width_chars=32))
                    if i <= 3:
                        row.append(label(str(i), "agent-sub"))
                    button = self.button("", lambda tool=tool: self.decide("/choose", tool=tool),
                                         "agent-option")
                    button.set_child(row)
                self.button("Yeniden yaz", self.rewrite)
            else:
                self.button("Tamam", self.reset)
        self.actions.set_visible(bool(self.buttons))
        if hasattr(self, "scroll"):
            self.scroll.set_visible(self.feedback.get_first_child() is not None)
            self.scroll.get_vadjustment().set_value(0)
        if self.compact:
            self.wave.set_visible(False)
            self.mic.set_visible(False)
            # Outside Home the pill stays small while idle or working, but an answer, an error or a
            # question with buttons must be readable there too.
            shown = state in ("done", "rejected", "error", "confirm", "unsure", "escalate") and bool(reply)
            self.actions.set_visible(shown and bool(self.buttons))
            self.scroll.set_visible(shown and self.feedback.get_first_child() is not None)
            self.status.set_label("Ajan" if shown else self.command or self.progress or message or ("Dinliyorum…" if self.question else "Ajan"))
            self.status.set_ellipsize(Pango.EllipsizeMode.END)
            self.status.set_max_width_chars(24)
            self.status.set_visible(True)
        else:
            if hasattr(self, "status"):
                self.status.set_max_width_chars(-1)
        if self.question:
            clear(self.feedback)
            self.caption(self.question[0], "agent-title")
            self.caption(getattr(self, "question_heard", "") or "Yanıtınızı söyleyin veya yazın · Esc iptal")
            self.scroll.set_visible(True)
            self.entry.set_placeholder_text("Yanıtınızı yazın…")
            self.entry.set_sensitive(True)
        self.sync_motion()
        if not getattr(self, "fit_pending", 0):
            self.fit_pending = GLib.idle_add(self.fit_overlay)
        if self.layer.get_visible() and self.overlay_window is None:
            self.focus_card()
