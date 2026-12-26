import os
import struct
import tempfile
import zlib
import threading
import unittest
from pathlib import Path
from unittest.mock import patch

# Keep GTK, GIO and the clipboard tests independent of the desktop session.
_home = tempfile.TemporaryDirectory()
unittest.addModuleCleanup(_home.cleanup)
_environment = patch.dict(os.environ, {
    "HOME": _home.name, "XDG_DATA_HOME": _home.name + "/data",
    "XDG_CONFIG_HOME": _home.name + "/config", "XDG_CACHE_HOME": _home.name + "/cache",
    "XDG_RUNTIME_DIR": _home.name, "GDK_BACKEND": "broadway", "BROADWAY_DISPLAY": ":17", "GTK_A11Y": "none",
    "GSETTINGS_BACKEND": "memory", "GIO_USE_VFS": "local",
    "DBUS_SESSION_BUS_ADDRESS": "unix:path=" + _home.name + "/no-bus",
})
_environment.start()
unittest.addModuleCleanup(_environment.stop)

import dosyalar as d
import isler as fs
from gi.repository import Gdk, Gio, GLib, Gtk


class Interface(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.cancel = threading.Event()

    def scan(self, query="", hidden=False, order=0):
        items, error = d.scan(self.root, query, hidden, order, self.cancel)
        self.assertIsNone(error)
        return items

    def payload(self, provider, mime):
        stream = Gio.MemoryOutputStream.new_resizable()
        ready = []
        provider.write_mime_type_async(mime, stream, 0, None, lambda p, r: ready.append(r))
        while not ready:
            GLib.MainContext.default().iteration(True)
        self.assertTrue(provider.write_mime_type_finish(ready[0]))
        stream.close()
        return stream.steal_as_bytes().get_data()

    def test_drag_and_paste(self):
        paths = [self.root / name for name in ("İş #1 %.pdf", "a\nb", "\udcff")]
        for path in paths:
            path.touch()
        files = Gdk.FileList.new_from_array([Gio.File.new_for_path(str(p)) for p in paths])
        self.assertEqual(d.local_files(files), paths)
        for cut in (False, True):
            provider = d.provider(paths, cut)
            self.assertTrue(provider.ref_formats().contain_gtype(Gdk.FileList))
            raw = self.payload(provider, d.URIS)
            self.assertIn(b'%0A', raw)
            self.assertIn(b'%FF', raw)
            self.assertEqual(raw.count(b'\r\n'), len(paths))
            self.assertEqual(d.decode_files(raw, d.URIS), (paths, False))
            raw = self.payload(provider, d.GNOME)
            self.assertEqual(d.decode_files(raw, d.GNOME), (paths, cut))

    def test_async_paste(self):
        path = self.root / "Türkçe\n.pdf"
        provider = d.provider([path], True)
        payload = self.payload(provider, d.GNOME)

        class Clipboard:
            def get_formats(self):
                return provider.ref_formats()

            def read_async(self, formats, priority, cancel, callback):
                callback(self, formats[0])

            def read_finish(self, mime):
                return Gio.MemoryInputStream.new_from_bytes(GLib.Bytes.new(payload)), mime

        result = []
        d.read_clipboard(Clipboard(), lambda *args: result.append(args), result.append)
        while not result:
            GLib.MainContext.default().iteration(True)
        self.assertEqual(result, [([path], True)])

    def test_external_drop(self):
        paths = [self.root / "a b", self.root / "ş\n\udcff"]
        target = Gtk.DropTarget.new(Gdk.FileList, d.COPY)
        formats = target.get_formats().union_deserialize_mime_types()
        self.assertTrue(formats.contain_mime_type(d.URIS))
        data = self.payload(d.provider(paths), d.URIS)
        stream = Gio.MemoryInputStream.new_from_bytes(GLib.Bytes.new(data))
        ready = []
        Gdk.content_deserialize_async(stream, d.URIS, Gdk.FileList, 0, None,
                                      lambda s, r: ready.append(r))
        while not ready:
            GLib.MainContext.default().iteration(True)
        ok, value = Gdk.content_deserialize_finish(ready[0])
        self.assertTrue(ok)
        self.assertEqual(d.local_files(value), paths)

    def test_search(self):
        folder = self.root / "Klasör"
        folder.mkdir()
        (folder / "İş notu").touch()
        (folder / ".iş").touch()
        (folder / "loop").symlink_to(self.root)
        self.assertEqual([i.name for i in self.scan("iş")], ["İş notu"])
        self.assertEqual(len(self.scan("iş", True)), 2)
        self.cancel.set()
        self.assertRaises(fs.Stopped, self.scan, "iş")

    def test_sort(self):
        a, b = self.root / "a", self.root / "b"
        a.write_bytes(b"abc")
        b.touch()
        os.utime(a, (100, 100))
        self.assertEqual(self.scan()[0].path, a)
        self.assertEqual(self.scan(order=1)[0].path, b)
        self.assertEqual(self.scan(order=2)[0].path, a)

    def test_many(self):
        for i in range(10000):
            (self.root / str(i)).touch()
        model = Gio.ListStore.new(d.Item)
        model.splice(0, 0, self.scan())
        selection = Gtk.MultiSelection(model=model)
        selection.select_item(2, True)
        selection.select_item(9999, False)
        self.assertEqual(len(model), 10000)
        self.assertEqual(selection.get_selection().get_size(), 2)

    def test_thumbnail(self):
        bad = self.root / "bad.png"
        bad.write_bytes(b"\x89PNG\r\n\x1a\n")
        good = self.root / "ş\udcff.png"
        def chunk(tag, data):
            return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", zlib.crc32(tag + data))

        header = struct.pack(">2I5B", 320, 160, 8, 2, 0, 0, 0)
        good.write_bytes(b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", header)
                         + chunk(b"IDAT", zlib.compress(bytes(961 * 160))) + chunk(b"IEND", b""))
        for item in self.scan():
            thumb = d.THUMBS.submit(d.thumbnail, item.key).result(timeout=5)
            if item.path == good:
                self.assertEqual(thumb.get_width(), 128)
                self.assertIs(thumb, d.thumbnail(item.key))
            else:
                self.assertIsNone(thumb)

    def test_trash_listing(self):
        trash = self.root / "Trash"
        job = fs.Job(trash=trash)
        path = self.root / "aynı isim"
        for _ in range(2):
            path.touch()
            job.trash_items([path])
        items, warning = d.scan(None, "", False, 0, self.cancel, trash)
        self.assertIsNone(warning)
        self.assertEqual([i.name for i in items], [path.name, path.name])
        self.assertNotEqual(items[0].path, items[1].path)

    def test_brave(self):
        doc = self.root / "a #b.pdf"
        doc.touch()
        with patch.object(Gio.AppInfo, "get_default_for_type", return_value=None), \
             patch("shutil.which", return_value="brave"), patch("subprocess.Popen") as run:
            d.launch(doc)
            run.assert_called_once_with(["brave", fs.file_uri(doc)], start_new_session=True)

    def test_search_without_turkish_letters(self):
        import dosyalar
        self.assertIn(dosyalar.plain("isik"), dosyalar.plain("Bir Not IŞIK.txt"))
        self.assertIn(dosyalar.plain("ÖZET"), dosyalar.plain("ozet.pdf"))

    def test_css(self):
        provider = Gtk.CssProvider()
        errors = []
        provider.connect("parsing-error", lambda p, s, e: errors.append(e.message))
        provider.load_from_string(Path(d.__file__).with_suffix(".css").read_text())
        self.assertEqual(errors, [])


if __name__ == "__main__":
    unittest.main()
