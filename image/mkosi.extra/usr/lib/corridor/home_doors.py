"""Door controls shared by Home and the top bar."""

import json
from pathlib import Path
import threading
import time

from gi.repository import Gdk, Gio, GLib, Gtk

from home_glass import GlassBox
from home_motion import MotionBin, PressGlow, popup_origin
from home_settings import fetch_settings
from home_widgets import action, clear, column, ellipsize, icon, label

DISPLAY = Path("/run/corridor-display")
STATUS = DISPLAY / "status.json"
STATUS_CHANGED = DISPLAY / "door-status.changed"
REPAIR = DISPLAY / "zorin-journal-needed"
ULTRA = Path("/run/corridor-eco-session")
DOORS = {"zorin": ("Zorin", "computer-symbolic"), "windows": ("Windows", "view-grid-symbolic")}
STATES = {"stopped": "Stopped", "starting": "Starting", "running": "Running",
          "stopping": "Stopping", "failed": "Failed"}
OPEN_KEYS = (Gdk.KEY_Return, Gdk.KEY_KP_Enter, Gdk.KEY_space, Gdk.KEY_Menu)
ENTER_MS = 450
LEAVE_MS = 900  # time to cross from the door button to its menu on a touchpad
PANEL_LEAVE_MS = 3000  # once the pointer has been inside the menu, slipping off it should not lose it
WATCH_EVENTS = (Gio.FileMonitorEvent.CHANGES_DONE_HINT, Gio.FileMonitorEvent.MOVED_IN,
                Gio.FileMonitorEvent.DELETED, Gio.FileMonitorEvent.CREATED, Gio.FileMonitorEvent.RENAMED)


def read_status():
    try:
        snapshot = json.loads(STATUS.read_text(encoding="utf-8"))
        if snapshot.get("ok") is True and 0 <= time.time() - snapshot["timestamp"] < 5:
            return snapshot
    except (OSError, ValueError, TypeError, KeyError, AttributeError):
        pass
    return {}


def both_pill(snapshot, repair, ultra):
    entries = [snapshot.get("doors", {}).get(door, {}) for door in DOORS]
    states = [entry.get("state") for entry in entries]
    if repair or ultra:
        return "Both", "unavailable"
    if all(state in ("stopped", "failed") for state in states):
        return "Start both", "available"
    # Animate only while both doors are coming up; a single booting door pulses its own pill.
    if all(state in ("starting", "running") for state in states) and not all(
            entry.get("state") == "running" and entry.get("booted") for entry in entries):
        return "Both", "starting"
    if states == ["running", "running"]:
        return "Stop both", "ready"
    return "Both", "unavailable"


def menu_actions(door, state, booted, repair, ultra, lease, gpu_available, wide_available):
    if state in ("stopped", "failed"):
        if repair:
            return [("repair", "Repair disk", "drive-harddisk-symbolic", "primary")]
        if ultra and door == "windows" and wide_available:
            return [("full-power", "Launch at full power", "power-profile-performance-symbolic", "primary")]
        options = [] if ultra else [("start", "Start", "media-playback-start-symbolic", "primary")]
        if door == "zorin":
            options.append(("import", "Import from Zorin", "folder-download-symbolic", ""))
        return options
    if state != "running":
        return []
    options = [("open", "Open", "go-next-symbolic", "primary")] if booted else []
    options += [("stop", "Stop", "media-playback-stop-symbolic", ""),
                ("restart", "Restart", "view-refresh-symbolic", "")]
    if door == "windows":
        if lease == "windows":
            options.append(("detach-gpu", "Detach eGPU", "media-eject-symbolic", ""))
        elif lease == "host" and gpu_available:
            options.append(("attach-gpu", "Attach eGPU", "video-display-symbolic", ""))
    options.append(("force-off", "Force off", "system-shutdown-symbolic", "danger"))
    return options


class DoorMenus:
    def __init__(self):
        self.current = None
        self.snapshot = read_status()
        self.repair = REPAIR.is_file()
        self.ultra = ULTRA.is_dir()
        self.changed = None
        self.monitors = []
        self.pending = set()
        self.awaiting = {}
        self.feedback = {}
        self.recovery = {}
        self.recovery_generation = None
        self.recovery_pending = False
        self.poll_source = 0
        for path in (STATUS_CHANGED, REPAIR, ULTRA):
            try:
                watch = Gio.File.new_for_path(str(path)).monitor_file(Gio.FileMonitorFlags.WATCH_MOVES, None)
            except GLib.Error:
                continue
            watch.connect("changed", self.file_changed)
            self.monitors.append(watch)

    def file_changed(self, _watch, _file, _other, event):
        if event in WATCH_EVENTS:
            self.refresh()

    def watch_window(self, window):
        def pointer_returned(controller, x, y):
            current = self.current
            if not current or current.keyboard:
                return
            event = controller.get_current_event()
            if event is None or event.get_surface() != window.get_surface():
                return
            # A row can disappear under the pointer when an action changes
            # the popup's size. The host surface can observe the crossing
            # even if the old row no longer gets a GTK leave event.
            target = window.pick(x, y, Gtk.PickFlags.DEFAULT)
            if target is not current.button and not (target and target.is_ancestor(current.button)):
                current.over_button = current.over_panel = False
                current.queue_close()

        motion = Gtk.EventControllerMotion(propagation_phase=Gtk.PropagationPhase.CAPTURE)
        motion.connect("enter", pointer_returned)
        motion.connect("motion", pointer_returned)
        window.add_controller(motion)

    def refresh(self):
        self.snapshot = read_status()
        self.repair = REPAIR.is_file()
        self.ultra = ULTRA.is_dir()
        zorin = self.snapshot.get("doors", {}).get("zorin", {})
        if (self.recovery.get("state") != "repairing"
                and self.recovery_generation != zorin.get("generation")):
            self.recovery = {}
        for door, (generation, state, deadline) in list(self.awaiting.items()):
            entry = self.snapshot.get("doors", {}).get(door, {})
            if entry.get("state") != state or entry.get("generation") != generation or time.monotonic() >= deadline:
                del self.awaiting[door]
        if self.changed:
            self.changed()
        if self.current:
            self.current.render()

    def open(self, trigger):
        if self.current is not trigger:
            self.close()
            self.current = trigger
            self.poll()
            self.poll_source = GLib.timeout_add(750, self.poll)

    def close(self):
        if self.current:
            self.current.close(immediate=True)

    def closed(self, trigger):
        if self.current is trigger:
            self.current = None
            if self.poll_source:
                GLib.source_remove(self.poll_source)
                self.poll_source = 0

    def poll(self):
        self.refresh()
        if (self.current and self.current.door == "zorin" and not self.recovery_pending
                and (self.repair or self.recovery.get("state") == "repairing")):
            self.recovery_pending = True

            def update(reply):
                self.recovery_pending = False
                if reply.get("ok") and "zorin" not in self.pending:
                    self.set_recovery(reply)
                    self.refresh()

            self.request({"command": "zorin-recovery", "action": "status"}, update)
        return GLib.SOURCE_CONTINUE

    def set_recovery(self, reply):
        self.recovery = reply
        self.recovery_generation = self.snapshot.get("doors", {}).get("zorin", {}).get("generation")

    @staticmethod
    def request(payload, done, timeout=4):
        def work():
            GLib.idle_add(done, fetch_settings(payload, timeout=timeout))

        threading.Thread(target=work, daemon=True).start()

    def perform(self, door, command, generation):
        if door in self.pending:
            return
        initial = self.snapshot.get("doors", {}).get(door, {}).get("state")
        payload = {"command": "door-actions", "door": door, "action": command, "generation": generation}
        if command in ("stop", "restart", "force-off"):
            payload["confirmed"] = True
        if command == "repair":
            payload = {"command": "zorin-recovery", "action": "confirm-replay"}
        self.pending.add(door)
        self.feedback[door] = (generation, "", False)
        self.refresh()

        def done(reply):
            self.pending.discard(door)
            if reply.get("ok"):
                if command == "repair":
                    self.set_recovery(reply)
                message = {"attach-gpu": "eGPU attached.", "detach-gpu": "eGPU detached. Safe to unplug."}.get(command, "")
                self.feedback[door] = (generation, message, False)
                if command != "repair" and (reply.get("state") or command == "full-power"):
                    # Wait for the next published state before offering the same action again.
                    self.awaiting[door] = (generation, initial, time.monotonic() + 2.5)
            else:
                self.feedback[door] = (generation, reply.get("error") or "Door action failed.", True)
            self.refresh()

        timeout = 60 if command in ("attach-gpu", "detach-gpu", "full-power") else 4
        self.request(payload, done, timeout)

class DoorTrigger(Gtk.Box):
    def __init__(self, menus, door, plain_click, import_settings, allowed, *, bar=False, keyboard_done=None):
        super().__init__(orientation=Gtk.Orientation.VERTICAL)
        self.menus, self.door = menus, door
        self.title, self.symbol = DOORS[door]
        self.plain_click, self.import_settings, self.allowed = plain_click, import_settings, allowed
        self.bar, self.keyboard_done = bar, keyboard_done
        self.button = Gtk.Button(child=(Gtk.Label(label=self.title) if bar else action(self.title, self.symbol, 17)),
                                 focus_on_click=False, css_classes=["door-pill" if bar else "door-launch"])
        self.append(self.button)
        self.popup = None
        self.open_source = self.close_source = 0
        self.over_button = self.over_panel = self.keyboard = self.block_hover = False
        self.engaged = self.pressing = False
        self.origin = (0, 0)
        self.confirm = None
        self.opening_key = None
        self.identity = None
        self.rendered = None
        self.rows = {}
        self.button.connect("clicked", self.clicked)
        self.button.connect("unmap", lambda *_: self.close(immediate=True))
        self.motion_events(self.button, self.enter, self.leave, self.move)
        self.key_events(self.button, self.button_key, self.key_released)
        context = Gtk.GestureClick(button=Gdk.BUTTON_SECONDARY)
        context.connect("pressed", lambda *_: self.open())
        self.button.add_controller(context)
        hold = Gtk.GestureLongPress(touch_only=True)
        hold.connect("pressed", self.long_press)
        self.button.add_controller(hold)

    @staticmethod
    def motion_events(widget, enter, leave, move=None):
        motion = Gtk.EventControllerMotion(propagation_phase=Gtk.PropagationPhase.CAPTURE)
        motion.connect("enter", enter)
        motion.connect("leave", leave)
        if move:
            motion.connect("motion", move)
        widget.add_controller(motion)

    @staticmethod
    def key_events(widget, callback, released=None):
        keys = Gtk.EventControllerKey(propagation_phase=Gtk.PropagationPhase.CAPTURE)
        keys.connect("key-pressed", callback)
        if released:
            keys.connect("key-released", released)
        widget.add_controller(keys)

    def long_press(self, gesture, *_):
        if self.open():
            gesture.set_state(Gtk.EventSequenceState.CLAIMED)

    def cancel_timer(self, kind):
        if source := getattr(self, kind):
            GLib.source_remove(source)
            setattr(self, kind, 0)

    def enter(self, _motion, x, y):
        self.over_button = True
        self.origin = (x, y)
        self.cancel_timer("close_source")
        if not self.block_hover and self.menus.current is not self and self.allowed():
            self.open_source = GLib.timeout_add(ENTER_MS, self.dwell)

    def move(self, _motion, x, y):
        if self.open_source and (self.origin[0] - x)**2 + (self.origin[1] - y)**2 >= 36:
            self.cancel_timer("open_source")
            self.origin = (x, y)
            self.open_source = GLib.timeout_add(ENTER_MS, self.dwell)

    def leave(self, *_):
        self.over_button = self.block_hover = False
        self.cancel_timer("open_source")
        self.queue_close()

    def dwell(self):
        self.open_source = 0
        if self.over_button:
            self.open()
        return GLib.SOURCE_REMOVE

    def panel_enter(self, *_):
        self.over_panel = self.engaged = True
        self.cancel_timer("close_source")

    def panel_leave(self, *_):
        self.over_panel = False
        self.queue_close()

    def queue_close(self):
        if (self.menus.current is self and not self.keyboard and not self.over_button
                and not self.over_panel and not self.pressing and not self.close_source):
            self.close_source = GLib.timeout_add(PANEL_LEAVE_MS if self.engaged else LEAVE_MS, self.grace_expired)

    def grace_expired(self):
        self.close_source = 0
        self.close()
        return GLib.SOURCE_REMOVE

    def clicked(self, _button):
        self.close(immediate=True)
        self.block_hover = self.over_button
        if self.allowed():
            self.plain_click(self.door)

    def button_key(self, _keys, key, _code, modifiers):
        if key in OPEN_KEYS or (key == Gdk.KEY_F10 and modifiers & Gdk.ModifierType.SHIFT_MASK):
            if self.open(keyboard=True):
                self.opening_key = key
                return True
        return False

    def key_released(self, _keys, key, *_):
        if key == self.opening_key:
            self.opening_key = None

    def create_popup(self):
        self.panel = GlassBox(orientation=Gtk.Orientation.VERTICAL, spacing=8, width_request=287,
                              glass_radius=17, css_classes=["door-actions"])
        self.hit_area = column()
        self.hit_area.append(self.panel)
        overlay = Gtk.Overlay(child=self.hit_area)
        PressGlow(overlay)
        self.motion = MotionBin(overlay, distance=.5, expand=True, live=True)
        self.popup = Gtk.Popover(child=self.motion, has_arrow=False, autohide=False, focusable=True,
                                 position=Gtk.PositionType.BOTTOM, css_classes=["door-popover"])
        self.popup.set_parent(self)
        self.motion_events(self.popup, self.panel_enter, self.panel_leave)
        press = Gtk.GestureClick(button=0, propagation_phase=Gtk.PropagationPhase.CAPTURE)
        press.connect("pressed", self.press_started)
        press.connect("released", self.press_ended)
        press.connect("cancel", self.press_ended)
        self.popup.add_controller(press)
        self.key_events(self.popup, self.panel_key, self.key_released)
        self.popup.connect("closed", self.popup_closed)

    def open(self, keyboard=False):
        if not self.allowed() or not self.get_mapped():
            return False
        self.cancel_timer("open_source")
        self.cancel_timer("close_source")
        self.keyboard = self.keyboard or keyboard
        if self.popup is None:
            self.create_popup()
        if self.menus.current is not self:
            self.confirm = self.identity = self.rendered = None
            self.hit_area.set_size_request(-1, -1)
            self.menus.open(self)
            focused = self.get_root().get_focus()
            self.button.add_css_class("door-expanded")
            self.popup.popup()
            self.motion.anchor = popup_origin(self.popup)
            self.motion.play()
            if not keyboard:
                self.get_root().set_focus(focused)
        if keyboard:
            self.focus_first()
        return True

    def close(self, immediate=False):
        self.cancel_timer("open_source")
        self.cancel_timer("close_source")
        if self.popup is None:
            return
        was_current = self.menus.current is self
        self.menus.closed(self)
        self.button.remove_css_class("door-expanded")
        if immediate:
            self.motion.stop()
            self.popup.popdown()
        elif was_current:
            self.motion.anchor = popup_origin(self.popup)
            self.motion.play(leaving=True, done=self.popup.popdown)

    def press_started(self, *_):
        self.pressing = True
        self.cancel_timer("close_source")

    def press_ended(self, *_):
        self.pressing = False
        self.queue_close()

    def popup_closed(self, *_):
        self.menus.closed(self)
        self.over_panel = self.engaged = self.pressing = False
        self.opening_key = None
        root = self.get_root()
        focused = root.get_focus() if root else None
        if self.keyboard or (focused and focused.get_native() is self.popup):
            self.keyboard = False
            if self.keyboard_done:
                self.keyboard_done()
            elif self.button.get_mapped():
                self.button.grab_focus()

    def panel_key(self, _keys, key, *_):
        if key == self.opening_key:
            return True
        if key == Gdk.KEY_Escape:
            self.block_hover = self.over_button
            self.close()
            return True
        if key in (Gdk.KEY_Up, Gdk.KEY_Down, Gdk.KEY_Left, Gdk.KEY_Right, Gdk.KEY_Home, Gdk.KEY_End):
            choices = list(self.rows.values())
            focus = self.get_root().get_focus()
            if choices:
                step = -1 if key in (Gdk.KEY_Up, Gdk.KEY_Left) else 1
                index = choices.index(focus) + step if focus in choices else 0
                if key in (Gdk.KEY_Home, Gdk.KEY_End):
                    index = 0 if key == Gdk.KEY_Home else -1
                choices[index % len(choices)].grab_focus()
            return True
        return False

    def focus_first(self):
        if self.rows:
            next(iter(self.rows.values())).grab_focus()
        else:
            self.popup.grab_focus()

    def add_row(self, key, text, symbol, style, parent=None):
        button = Gtk.Button(child=action(text, symbol, 16), focus_on_click=False, css_classes=["door-action"])
        if style:
            button.add_css_class(style)
        button.connect("clicked", lambda *_: self.choose(key))
        (self.panel if parent is None else parent).append(button)
        self.rows[key] = button

    def render(self):
        snapshot = self.menus.snapshot
        entry = snapshot.get("doors", {}).get(self.door, {})
        generation, state = entry.get("generation"), entry.get("state")
        repair = self.door == "zorin" and self.menus.repair
        recovery = self.menus.recovery if self.door == "zorin" else {}
        identity = (generation, state, repair)
        if identity != self.identity:
            self.identity, self.confirm = identity, None
        options = menu_actions(self.door, state, entry.get("booted"), repair, self.menus.ultra,
                               snapshot.get("lease"), not snapshot.get("gpu_unavailable"),
                               snapshot.get("windows_wide_available"))
        busy = (self.door in self.menus.pending or self.door in self.menus.awaiting
                or recovery.get("state") == "repairing")
        feedback_generation, message, failed = self.menus.feedback.get(self.door, (None, "", False))
        if feedback_generation != generation:
            message, failed = "", False
        error = (recovery.get("message") if repair else "") or entry.get("last_error")
        rejection = snapshot.get("last_error") or {}
        if (not error and rejection.get("door") == self.door and rejection.get("step") == "request"
                and time.time() - rejection.get("timestamp", 0) < 5):
            error = rejection.get("reason")
        detail = ""
        if recovery.get("state") == "repairing":
            detail = "Replaying the Zorin disk journal…"
        elif recovery.get("state") == "complete" and not repair and state in ("stopped", "failed"):
            detail = "Disk repaired. Zorin is ready to start."
        elif state == "stopping":
            detail = "Shutting down to restart…" if entry.get("restarting") else "Shutting down…"
        elif state == "starting" or (state == "running" and not entry.get("booted")):
            detail = "Waiting for the guest to finish booting…"
        elif repair:
            detail = "The Zorin disk needs journal recovery."
        elif self.menus.ultra:
            detail = "Ultra power mode is on."
        wide = self.door == "windows" and snapshot.get("windows_wide") and state == "running"
        if wide and not detail:
            detail = "Full power"
        view = (identity, options, busy, message, failed, error, detail, self.confirm)
        if view == self.rendered:
            return
        self.rendered = view
        current_focus = self.get_root().get_focus()
        focused = next((name for name, row in self.rows.items() if row is current_focus), None)
        clear(self.panel)
        self.rows.clear()
        heading = Gtk.Box(spacing=10, css_classes=["door-action-heading"])
        heading.append(icon(self.symbol, 18))
        heading.append(label(self.title, "door-action-title", hexpand=True))
        state_label = label(STATES.get(state, "Unavailable"), "door-state", valign=Gtk.Align.CENTER)
        state_label.add_css_class(state or "unavailable")
        heading.append(state_label)
        self.panel.append(heading)
        if busy:
            self.add_message(message or detail or "Working…", "door-note")
        elif recovery.get("state") == "complete" and not repair and state in ("stopped", "failed") and not self.confirm:
            self.add_message(detail, "door-note")
            if error or (message and failed):
                self.add_message(message if failed else error, "door-error")
        elif error or (message and failed):
            self.add_message(message if failed else error, "door-error")
        elif message:
            self.add_message(message, "door-note")
        elif detail:
            self.add_message(detail, "door-note")
        if self.confirm:
            self.render_confirmation()
        elif not busy:
            for key, text, symbol, style in options:
                if key == "force-off":
                    self.panel.append(Gtk.Separator(css_classes=["door-action-separator"]))
                self.add_row(key, text, symbol, style)
        if (focused or self.keyboard) and self.popup.get_mapped():
            (self.rows.get(focused) or next(iter(self.rows.values()), self.popup)).grab_focus()

    def add_message(self, message, style):
        summary = " ".join(str(message).split())
        text = ellipsize(label(summary, style, wrap=True, lines=2), 34)
        text.set_tooltip_text(summary)
        self.panel.append(text)

    def render_confirmation(self):
        command, step = self.confirm
        prompts = {
            "stop": (f"Shut down {self.title}?", "Save your work in the guest first.", "Shut down"),
            "restart": (f"Restart {self.title}?", "The door starts again after a clean shutdown.", "Restart"),
            "repair": ("Repair the Zorin disk?", "Journal recovery will discard any hibernated session.", "Repair disk"),
            "force-off": ((f"Force off {self.title}?", "Unsaved work may be lost and the disk may need repair.",
                           "Continue") if step == 1 else
                          ("Confirm force off", "The guest will be powered off immediately.", "Force off now")),
        }
        title, detail, submit = prompts[command]
        self.panel.append(label(title, "door-confirm-title"))
        self.add_message(detail, "door-note")
        # Move the final Force off button up beside Cancel, away from the
        # position of Continue. A double-click cannot submit both steps.
        if command == "force-off" and step == 1:
            self.add_row("cancel", "Cancel", "go-previous-symbolic", "")
            self.add_row("confirm", submit, "go-next-symbolic", "")
        else:
            buttons = Gtk.Box(homogeneous=True, spacing=8)
            self.panel.append(buttons)
            self.add_row("cancel", "Cancel", "go-previous-symbolic", "", parent=buttons)
            self.add_row("confirm", submit, "system-shutdown-symbolic" if command == "force-off" else "go-next-symbolic",
                         "danger" if command == "force-off" else "primary", parent=buttons)

    def choose(self, key):
        if self.menus.current is not self or not self.allowed() or key not in self.rows:
            return
        # A confirmation or progress message is shorter than its action list.
        # Keep the pointer inside the popup while the owner reads the new state.
        self.hit_area.set_size_request(-1, self.hit_area.get_height())
        if key == "open":
            self.plain_click(self.door, inline=True)
        elif key == "import":
            self.close(immediate=True)
            self.import_settings()
        elif key in ("stop", "restart", "repair", "force-off"):
            self.confirm = key, 1
            self.render()
            if self.keyboard:
                self.rows["cancel"].grab_focus()
        elif key == "cancel":
            command, _ = self.confirm
            self.confirm = None
            self.render()
            if self.keyboard and command in self.rows:
                self.rows[command].grab_focus()
        elif key == "confirm":
            command, step = self.confirm
            if command == "force-off" and step == 1:
                self.confirm = command, 2
                self.render()
                if self.keyboard:
                    self.rows["cancel"].grab_focus()
            else:
                self.confirm = None
                self.menus.perform(self.door, command, self.identity[0])
        else:
            self.menus.perform(self.door, key, self.identity[0])


class DoorBar:
    """The center segment of the Waybar row, with its own GTK input surface."""

    def __init__(self, layer, application, preferences, menus, plain_click, import_settings, keyboard_changed):
        self.keyboard_changed = keyboard_changed
        self.layer, self.menus = layer, menus
        self.allowed = False
        self.keyboard = False
        self.window = Gtk.ApplicationWindow(application=application, decorated=False, resizable=False)
        self.window.add_css_class("door-bar")
        self.window.corridor_preferences = preferences
        layer.init_for_window(self.window)
        layer.set_namespace(self.window, "corridor-doors")
        layer.set_layer(self.window, layer.Layer.TOP)
        layer.set_anchor(self.window, layer.Edge.TOP, True)
        layer.set_margin(self.window, layer.Edge.TOP, 9)
        # Align with Waybar's exclusive row without reserving it twice.
        layer.set_exclusive_zone(self.window, -1)
        self.box = Gtk.Box(spacing=2, css_classes=["door-bar-segment"])
        overlay = Gtk.Overlay(child=self.box)
        PressGlow(overlay)
        self.window.set_child(overlay)
        self.buttons = {door: DoorTrigger(menus, door, plain_click, import_settings, lambda: self.allowed,
                                         bar=True, keyboard_done=self.release_keyboard) for door in DOORS}
        self.both = Gtk.Button(label="Both", focusable=False, focus_on_click=False, css_classes=["door-pill", "both-pill"])
        self.both.connect("clicked", lambda *_: plain_click("both") if self.allowed else None)
        for item in (self.buttons["zorin"], self.both, self.buttons["windows"]):
            self.box.append(item)
        DoorTrigger.key_events(self.window, self.key)
        menus.watch_window(self.window)
        self.update()

    def set_allowed(self, allowed):
        if allowed != self.allowed:
            self.allowed = allowed
            if not allowed:
                self.release_keyboard()
            self.window.set_visible(allowed)

    def update(self):
        snapshot = self.menus.snapshot
        for door, item in self.buttons.items():
            entry = snapshot.get("doors", {}).get(door, {})
            state = entry.get("state", "unavailable")
            style, title = state, item.title
            if door == "zorin" and self.menus.repair:
                style, title = "repair", "Zorin · Repair disk"
            elif state == "running" and not entry.get("booted"):
                style = "starting"
            elif state == "running" and snapshot.get("pending_foreground") == door:
                style = "active"
            elif state in ("failed", "stopping"):
                title += " · " + ("Failed" if state == "failed" else "Closing…")
            child = item.button.get_child()
            if child.get_label() != title:
                child.set_label(title)
            self.pill_style(item.button, style)
        title, state = both_pill(snapshot, self.menus.repair, self.menus.ultra)
        if self.both.get_label() != title:
            self.both.set_label(title)
        self.pill_style(self.both, state)

    @staticmethod
    def pill_style(button, style):
        previous = getattr(button, "door_style", None)
        if style != previous:
            if previous:
                button.remove_css_class(previous)
            button.add_css_class(style)
            button.door_style = style

    def focus(self):
        if self.allowed:
            self.menus.close()
            self.keyboard = True
            self.keyboard_changed()
            self.layer.set_keyboard_mode(self.window, self.layer.KeyboardMode.EXCLUSIVE)
            self.window.set_focus_visible(True)
            self.buttons["zorin"].button.grab_focus()

    def release_keyboard(self):
        if self.keyboard:
            self.layer.set_keyboard_mode(self.window, self.layer.KeyboardMode.NONE)
            self.keyboard = False
            self.window.set_focus_visible(False)
            self.window.set_focus(None)
            self.keyboard_changed()

    def key(self, _keys, key, *_):
        if key == Gdk.KEY_Escape:
            current = self.menus.current
            if current and current.bar:
                current.block_hover = current.over_button
                current.close()
            else:
                self.release_keyboard()
            return True
        if not self.menus.current and key in (Gdk.KEY_Left, Gdk.KEY_Right):
            door = "zorin" if key == Gdk.KEY_Left else "windows"
            self.buttons[door].button.grab_focus()
            return True
        return False
