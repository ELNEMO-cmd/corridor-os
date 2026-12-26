"""Event-driven host volume, mute and backlight state shared by Home controls."""

from collections import deque
from dataclasses import dataclass
import re
import threading

from gi.repository import Gio, GLib

SINK = "@DEFAULT_AUDIO_SINK@"
PULSE_CHANGE = re.compile(r"^Event '(?:new|change|remove)' on (?:sink|server|card) #")


def query(argv, done, timeout=3, data=None):
    try:
        flags = Gio.SubprocessFlags.STDOUT_PIPE | Gio.SubprocessFlags.STDERR_SILENCE
        if data is not None:
            flags |= Gio.SubprocessFlags.STDIN_PIPE
        child = Gio.Subprocess.new(["env", "LC_ALL=C", "timeout", f"{timeout}s", *argv], flags)
    except GLib.Error:
        done(None)
        return

    def finished(process, result):
        try:
            _, output, _ = process.communicate_utf8_finish(result)
            value = output.strip() if process.get_successful() else None
        except GLib.Error:
            value = None
        done(value)

    child.communicate_utf8_async(data, None, finished)


@dataclass(frozen=True)
class Level:
    percent: int
    muted: bool = False
    minimum: int = 0
    warning: str = ""


def parse_volume(output):
    match = re.fullmatch(r"Volume: (\d+(?:\.\d+)?)( \[MUTED\])?", output or "")
    if match is not None:
        try:
            return Level(round(float(match[1]) * 100), bool(match[2]))
        except (ValueError, OverflowError):
            pass
    return None


class LevelChannel:
    """Serialize a write and follow-up observation, keeping only the latest drag value."""

    def __init__(self, read, write, feedback):
        self.read = read
        self.write = write
        self.feedback = feedback
        self.value = None
        self.listeners = set()
        self.pending = deque()
        self.refresh_requested = False
        self.busy = False

    def listen(self, callback, widget=None):
        def connect(*_):
            self.listeners.add(callback)
            callback(self.value)

        if widget is None:
            connect()
        else:
            widget.connect("map", connect)
            widget.connect("unmap", lambda *_: self.listeners.discard(callback))
            if widget.get_mapped():
                connect()

    def publish(self, value):
        if self.value != value:
            self.value = value
            for callback in tuple(self.listeners):
                callback(value)

    def refresh(self):
        self.refresh_requested = True
        self.run()

    def set(self, operation):
        if self.pending and operation == self.pending[-1] == "mute":
            self.pending.pop()
        elif self.pending and isinstance(operation, int) and isinstance(self.pending[-1], int):
            self.pending[-1] = operation
        else:
            self.pending.append(operation)
        self.run()

    def run(self):
        if self.busy:
            return
        if self.pending:
            operation = self.pending.popleft()
            self.busy = True
            self.refresh_requested = False
            self.write(operation, self.written)
        elif self.refresh_requested:
            self.refresh_requested = False
            self.busy = True
            self.read(self.observed)

    def written(self, value):
        if not self.pending:
            self.publish(value)
            if value is not None:
                self.feedback(value)
        self.busy = False
        self.run()

    def observed(self, value):
        if not self.pending:
            self.publish(value)
        self.busy = False
        self.run()


class Levels:
    def __init__(self, app, feedback, brightness_request):
        self.audio = LevelChannel(self.read_audio, self.write_audio, lambda level: feedback("Volume", level))
        self.brightness = LevelChannel(
            lambda done: self.backlight(brightness_request, {"action": "get"}, done),
            lambda percent, done: self.backlight(brightness_request, {"action": "set", "value": percent}, done),
            lambda level: feedback("Brightness", level),
        )
        self.subscriber = None
        self.retry = None
        self.retry_ms = 250
        self.stopped = False
        self.outputs = set()
        self.subscribe()
        self.brightness.refresh()
        app.connect("shutdown", self.stop)

    @staticmethod
    def read_audio(done):
        query(["wpctl", "get-volume", SINK], lambda output: done(parse_volume(output)))

    def write_audio(self, operation, done):
        argv = (["wpctl", "set-mute", SINK, "toggle"] if operation == "mute"
                else ["wpctl", "set-volume", "-l", "1.0", SINK, f"{operation}%"])
        query(argv, lambda _output: self.read_audio(done))

    @staticmethod
    def backlight(request, payload, done):
        def read():
            reply = request({"command": "brightness"} | payload)
            value = (Level(reply["percent"], minimum=reply["minimum"], warning=reply.get("warning", ""))
                     if reply.get("ok") else None)

            def deliver():
                done(value)
                return GLib.SOURCE_REMOVE

            GLib.idle_add(deliver)

        threading.Thread(target=read, daemon=True).start()

    def watch_outputs(self, widget, callback):
        def opened(*_):
            self.outputs.add(callback)
            callback()

        widget.connect("map", opened)
        widget.connect("unmap", lambda *_: self.outputs.discard(callback))

    def subscribe(self):
        self.retry = None
        try:
            flags = Gio.SubprocessFlags.STDOUT_PIPE | Gio.SubprocessFlags.STDERR_SILENCE
            self.subscriber = Gio.Subprocess.new(["env", "LC_ALL=C", "pactl", "subscribe"], flags)
        except GLib.Error:
            self.reconnect()
            return GLib.SOURCE_REMOVE
        stream = Gio.DataInputStream.new(self.subscriber.get_stdout_pipe())
        stream.read_line_async(GLib.PRIORITY_DEFAULT, None, self.event)
        self.audio.refresh()
        for callback in tuple(self.outputs):
            callback()
        return GLib.SOURCE_REMOVE

    def event(self, stream, result):
        if self.stopped:
            return
        try:
            line, _ = stream.read_line_finish_utf8(result)
        except GLib.Error:
            line = None
        if line is None:
            self.subscriber = None
            self.audio.publish(None)
            self.reconnect()
            return
        self.retry_ms = 250
        if PULSE_CHANGE.match(line):
            self.audio.refresh()
            if "on sink" not in line or "Event 'change'" not in line:
                for callback in tuple(self.outputs):
                    callback()
        stream.read_line_async(GLib.PRIORITY_DEFAULT, None, self.event)

    def reconnect(self):
        # Only back off while the audio service is unavailable. At steady state
        # there is a blocking GLib read with no wakeups between sink events.
        self.retry = GLib.timeout_add(self.retry_ms, self.subscribe)
        self.retry_ms = min(4000, self.retry_ms * 2)

    def stop(self, *_):
        self.stopped = True
        if self.retry is not None:
            GLib.source_remove(self.retry)
        if self.subscriber is not None:
            self.subscriber.force_exit()
