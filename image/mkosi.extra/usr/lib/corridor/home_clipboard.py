"""Small text transfers on the Home display. The GTK thread never waits."""
import threading
import time

from gi.repository import Gdk, Gio, GLib

from home_tools import ToolError

LIMIT = 4096


def clipboard(value, cancel, deadline):
    done = threading.Event()
    operation = Gio.Cancellable()
    result = []
    data = bytearray()

    def chunk(stream, response):
        try:
            part = stream.read_bytes_finish(response).get_data()
            if part:
                data.extend(part)
                if len(data) <= LIMIT:
                    stream.read_bytes_async(LIMIT + 1 - len(data), GLib.PRIORITY_DEFAULT, operation, chunk)
                    return
            else:
                result.append(data.decode("utf-8").strip() or "Pano boş.")
        except (GLib.Error, UnicodeError):
            pass
        done.set()

    def opened(board, response):
        try:
            stream, _ = board.read_finish(response)
            stream.read_bytes_async(LIMIT + 1, GLib.PRIORITY_DEFAULT, operation, chunk)
        except (GLib.Error, AttributeError):
            done.set()

    def begin():
        try:
            if not cancel.is_set() and time.monotonic() < deadline:
                board = Gdk.Display.get_default().get_clipboard()
                if value is None:
                    board.read_async(["text/plain;charset=utf-8", "text/plain"], GLib.PRIORITY_DEFAULT,
                                     operation, opened)
                    return GLib.SOURCE_REMOVE
                if board.set_content(Gdk.ContentProvider.new_for_value(value)):
                    result.append("Metin panoya kopyalandı.")
        except (GLib.Error, AttributeError, TypeError):
            pass
        done.set()
        return GLib.SOURCE_REMOVE

    GLib.idle_add(begin)
    while not done.wait(.05):
        if cancel.is_set() or time.monotonic() >= deadline:
            operation.cancel()
            if cancel.is_set():
                raise ToolError("Durduruldu.")
            raise TimeoutError
    if not result:
        raise ToolError("Pano kullanılamıyor. En çok 4 KiB UTF-8 metin okunabilir.")
    return result[0]
