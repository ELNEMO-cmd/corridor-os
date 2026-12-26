"""Dosyalar for Corridor OS."""

import os
import shutil
import stat
import subprocess
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from functools import lru_cache
from pathlib import Path

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Gdk", "4.0")
from gi.repository import Gdk, GdkPixbuf, Gio, GLib, GObject, Gtk, Pango

import isler as fs

APP_ID = "org.corridor.Dosyalar"
GNOME = "x-special/gnome-copied-files"
URIS = "text/uri-list"
COPY = Gdk.DragAction.COPY
VERTICAL = Gtk.Orientation.VERTICAL
THUMBS = ThreadPoolExecutor(3, "thumbnails")
IMAGES = {".png", ".jpg", ".jpeg", ".webp", ".gif", ".bmp", ".tif", ".tiff", ".avif"}
SORTS = ("Ada göre", "En yeni önce", "En büyük önce")


def post(fn, *args):
    def run():
        fn(*args)
        return False
    GLib.idle_add(run)


def worker(fn, *args):
    threading.Thread(target=fn, args=args, daemon=True).start()


def provider(paths, cut=False):
    files = [Gio.File.new_for_path(str(path)) for path in paths]
    urls = [fs.file_uri(path) for path in paths]
    data = ("cut" if cut else "copy") + "\n" + "\n".join(urls)
    return Gdk.ContentProvider.new_union([
        Gdk.ContentProvider.new_for_value(Gdk.FileList.new_from_array(files)),
        Gdk.ContentProvider.new_for_bytes(URIS, GLib.Bytes.new(("\r\n".join(urls) + "\r\n").encode())),
        Gdk.ContentProvider.new_for_bytes(GNOME, GLib.Bytes.new(data.encode())),
    ])


def decode_files(data, mime):
    lines = data.decode("utf-8").rstrip("\0").splitlines()
    cut = False
    if mime == GNOME:
        if not lines or lines[0] not in ("cut", "copy"):
            raise fs.Problem("Panoda dosya yok.")
        cut = lines.pop(0) == "cut"
    paths = [fs.from_uri(line) for line in lines if line and not line.startswith("#")]
    if not paths:
        raise fs.Problem("Panoda dosya yok.")
    return paths, cut


def local_files(value):
    return [fs.from_uri(f.get_uri()) for f in value.get_files()]


def read_clipboard(clipboard, success, failure):
    data = bytearray()

    def failed():
        failure("Panoda yapıştırılabilecek bir dosya yok.")

    def typed(cb, result):
        try:
            success(local_files(cb.read_value_finish(result)), False)
        except (GLib.Error, ValueError, fs.Problem, AttributeError):
            failed()

    def read(cb, result):
        try:
            stream, mime = cb.read_finish(result)
        except GLib.Error:
            failed()
            return

        def chunk(stream, result):
            try:
                block = stream.read_bytes_finish(result).get_data()
                if block:
                    data.extend(block)
                    if len(data) > 64 * 1024 * 1024:
                        failed()
                        return
                    stream.read_bytes_async(65536, 0, None, chunk)
                else:
                    success(*decode_files(data, mime))
            except (GLib.Error, ValueError, fs.Problem):
                failed()
        stream.read_bytes_async(65536, 0, None, chunk)

    formats = clipboard.get_formats()
    if formats.contain_mime_type(GNOME):
        clipboard.read_async([GNOME], 0, None, read)
    elif formats.contain_mime_type(URIS):
        clipboard.read_async([URIS], 0, None, read)
    else:
        clipboard.read_value_async(Gdk.FileList, 0, None, typed)


def fold(text):
    return text.replace("İ", "i").replace("I", "ı").casefold()


def plain(text):
    """For searching: "isik" finds "ışık"."""
    return fold(text).translate(str.maketrans("çğıöşüâîû", "cgiosuaiu"))


def size(n):
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if n < 1024 or unit == "TB":
            return f"{n:.1f}".removesuffix(".0").replace(".", ",") + " " + unit
        n /= 1024


class Item(GObject.Object):
    def __init__(self, path, st, folder, name=None):
        super().__init__()
        self.path = path
        self.name = fs.display(name or path.name)
        self.folder = folder
        self.regular = stat.S_ISREG(st.st_mode)
        self.link = stat.S_ISLNK(st.st_mode)
        self.size = st.st_size if not folder else 0
        self.modified = st.st_mtime_ns
        self.stamp = fs.stamp(st)
        self.key = (path, self.modified, st.st_size, st.st_ino)
        self.picture = self.regular and path.suffix.lower() in IMAGES


def scan(folder, query, hidden, order, cancel, trash=fs.TRASH):
    in_trash = folder is None
    root = trash / "files" if in_trash else folder
    if in_trash and not root.exists():
        return [], None
    stack, items = [root], []
    term = plain(query)
    partial = False
    while stack:
        current = stack.pop()
        try:
            with os.scandir(current) as entries:
                for entry in entries:
                    if cancel.is_set():
                        raise fs.Stopped()
                    if not in_trash and not hidden and entry.name.startswith("."):
                        continue
                    path = Path(entry.path)
                    name = entry.name
                    if in_trash:
                        try:
                            name = fs.original(trash / "info" / (name + ".trashinfo")).name
                        except (OSError, fs.Problem):
                            pass
                    try:
                        st = entry.stat(follow_symlinks=False)
                        if term and not in_trash and stat.S_ISDIR(st.st_mode):
                            stack.append(path)
                        if term in plain(name):
                            items.append(Item(path, st, entry.is_dir(), name))
                    except OSError:
                        partial = True
        except OSError:
            if current == root:
                raise
            partial = True

    def key(item):
        return (not item.folder, (0, -item.modified, -item.size)[order], fold(item.name))
    items.sort(key=key)
    return items, "Bazı öğeler okunamadı." if partial else None


@lru_cache(maxsize=240)
def thumbnail(key):
    return picture(key[0], 128)


def picture(path, pixels):
    try:
        # Keep corrupt images and oversized decodes out of the UI process's main loop.
        info, width, height = GdkPixbuf.Pixbuf.get_file_info(str(path))
        if not info:
            # GDK can decode common formats even without the external pixbuf loader.
            if path.stat().st_size > 32 * 1024 * 1024:
                return None
            texture = Gdk.Texture.new_from_filename(str(path))
            width, height = texture.get_width(), texture.get_height()
            scale = min(1, pixels / max(width, height))
            image = Gdk.pixbuf_get_from_texture(texture)
            return image.scale_simple(max(1, int(width * scale)), max(1, int(height * scale)),
                                      GdkPixbuf.InterpType.BILINEAR)
        if width * height > 80_000_000 or min(width, height) < 1:
            return None
        image = GdkPixbuf.Pixbuf.new_from_file_at_scale(str(path), pixels, pixels, True)
        return image.apply_embedded_orientation()
    except (GLib.Error, OSError, ValueError, TypeError):
        return None


def mime_type(path):
    return Gio.content_type_guess(fs.display(path.name), None)[0]


def terminal_editor(path):
    wrapper = Path("/usr/lib/corridor/terminal")
    editor = shutil.which("nano") or shutil.which("vi")
    if not editor or not os.access(wrapper, os.X_OK):
        return False
    try:
        # Only pass a command to a launcher that actually forwards arguments.
        with wrapper.open("rb") as stream:
            script = stream.read(16384)
        if b'"$@"' not in script:
            return False
        if b'-e "$@"' in script:
            args = []
        elif b"alacritty" in script.lower():
            args = ["-e"]
        else:
            return False
        process = subprocess.Popen([wrapper, *args, editor, "--", path], start_new_session=True)
        return process.wait(timeout=1) == 0
    except subprocess.TimeoutExpired:
        return True
    except OSError:
        return False


def launch(path, app=None):
    if not path.exists():
        raise FileNotFoundError(2, "")
    mime = mime_type(path)
    if not app:
        app = Gio.AppInfo.get_default_for_type(mime, False)
    if app and app.get_id() not in ("dosyalar.desktop", APP_ID + ".desktop"):
        if app.launch([Gio.File.new_for_path(str(path))], None):
            return
    if (mime != "text/html" and (mime.startswith("text/") or Gio.content_type_is_a(mime, "text/plain"))
            and terminal_editor(path)):
        return
    for program in ("brave-browser", "brave", "brave-browser-stable", "/opt/brave.com/brave/brave"):
        binary = shutil.which(program)
        if binary:
            subprocess.Popen([binary, fs.file_uri(path)], start_new_session=True)
            return
    raise fs.Problem("Bu dosyayı açacak bir uygulama bulunamadı.")


def places():
    home = Path.home()
    yield "Ev", "user-home-symbolic", home
    seen = {home}
    for title, icon, key, fallback in [
        ("İndirilenler", "download", "DOWNLOAD", "Downloads"),
        ("Masaüstü", "desktop", "DESKTOP", "Desktop"),
        ("Belgeler", "documents", "DOCUMENTS", "Documents"),
        ("Resimler", "pictures", "PICTURES", "Pictures"),
    ]:
        custom = GLib.get_user_special_dir(getattr(GLib.UserDirectory, "DIRECTORY_" + key))
        for path in (Path(custom) if custom else home, home / title, home / fallback):
            if path not in seen and path.is_dir():
                yield title, ("user-" if key == "DESKTOP" else "folder-") + icon + "-symbolic", path
                seen.add(path)
                break
    yield "Çöp", "user-trash-symbolic", None


def label(text="", style=None, **props):
    widget = Gtk.Label(label=text, **props)
    if style:
        widget.add_css_class(style)
    return widget


def button(title, action, icon=None, style=None):
    widget = Gtk.Button(tooltip_text=title)
    if icon:
        widget.set_icon_name(icon)
    else:
        widget.set_label(title)
    if style:
        widget.add_css_class(style)
    widget.connect("clicked", lambda _: action())
    return widget


def line(text="", **props):
    return label(text, ellipsize=Pango.EllipsizeMode.MIDDLE, xalign=0, **props)


def named_button(text, icon, action):
    box = Gtk.Box(spacing=10)
    box.append(Gtk.Image(icon_name=icon, pixel_size=17))
    box.append(line(text, hexpand=True))
    widget = Gtk.Button(child=box, css_classes=["nav"])
    widget.connect("clicked", lambda _: action())
    return widget


def popup(parent, title, child, actions, default=None, cancel=None):
    dialog = Gtk.Window(transient_for=parent, modal=True, destroy_with_parent=True,
                        title=title, resizable=False, css_classes=["sheet"])
    dialog.set_titlebar(Gtk.WindowHandle(child=label(title, "sheet-title")))
    body = Gtk.Box(orientation=VERTICAL, spacing=18, css_classes=["sheet-body"], width_request=350)
    dialog.set_child(body)
    body.append(child)
    row = Gtk.Box(spacing=7, halign=Gtk.Align.END)
    body.append(row)

    def finish(action):
        dialog.destroy()
        if action:
            action()

    def close(*_):
        finish(cancel)
        return True

    row.append(button("Vazgeç", close))
    for name, action, style in actions:
        choice = button(name, lambda fn=action: finish(fn), style=style)
        row.append(choice)
        if name == default:
            dialog.set_default_widget(choice)
            choice.grab_focus()
    keys = Gtk.EventControllerKey()
    keys.connect("key-pressed", lambda _, k, *a: close() if k == Gdk.KEY_Escape else False)
    dialog.add_controller(keys)
    dialog.connect("close-request", close)
    dialog.present()
    return dialog


class Window(Gtk.ApplicationWindow):
    def __init__(self, app, path):
        super().__init__(application=app, title="Dosyalar", default_width=990, default_height=650,
                         css_classes=["dosyalar"])
        self.folder = path
        self.back, self.forward, self.undo = [], [], []
        self.hidden = self.list_mode = self.closed = False
        self.order = 0
        self.job = self.monitor = self.menu = self.timer = self.pulsing = None
        self.searching = self.closing = False
        self.scanning = threading.Event()
        self.store = Gio.ListStore.new(Item)
        self.selection = Gtk.MultiSelection(model=self.store)
        self.selection.connect("selection-changed", lambda *_: self.details())
        self.set_titlebar(Gtk.WindowHandle(child=self.header()))
        body = Gtk.Box()
        self.set_child(body)
        body.append(self.sidebar())
        right = Gtk.Box(orientation=VERTICAL, hexpand=True)
        body.append(right)
        self.search = Gtk.SearchEntry(placeholder_text="Bu klasörde ve alt klasörlerde ara", visible=False)
        self.search.connect("search-changed", lambda *_: self.reload())
        self.search.connect("stop-search", lambda *_: self.find(False))
        self.search.connect("activate", lambda *_: self.first())
        right.append(self.search)
        self.scroll = Gtk.ScrolledWindow(vexpand=True, hscrollbar_policy=Gtk.PolicyType.NEVER)
        overlay = Gtk.Overlay(child=self.scroll)
        self.empty = Gtk.Box(orientation=VERTICAL, spacing=12, halign=Gtk.Align.CENTER, visible=False,
                             valign=Gtk.Align.CENTER, can_target=False, css_classes=["empty"])
        self.empty_icon = Gtk.Image(pixel_size=48)
        self.empty_text = label()
        self.empty.append(self.empty_icon)
        self.empty.append(self.empty_text)
        overlay.add_overlay(self.empty)
        right.append(overlay)
        self.build_view()
        self.notice = Gtk.Box(spacing=10, visible=False, css_classes=["notice"])
        self.note = line(hexpand=True)
        self.notice.append(self.note)
        self.progress = Gtk.ProgressBar(width_request=115)
        self.notice.append(self.progress)
        self.stop = button("Durdur", self.stop_work)
        self.notice.append(self.stop)
        self.dismiss = button("Kapat", lambda: self.notice.set_visible(False), "window-close-symbolic")
        self.notice.append(self.dismiss)
        right.append(self.notice)
        footer = Gtk.Box(spacing=12, css_classes=["footer"])
        self.summary = line(hexpand=True)
        self.free = label()
        footer.append(self.summary)
        footer.append(self.free)
        right.append(footer)
        keys = Gtk.EventControllerKey(propagation_phase=Gtk.PropagationPhase.CAPTURE)
        keys.connect("key-pressed", self.key)
        self.add_controller(keys)
        self.connect("close-request", self.close_window)
        self.navigate(path, False)

    def header(self):
        bar = Gtk.Box(spacing=3, css_classes=["bar"])
        brand = Gtk.Box(spacing=9, width_request=155, css_classes=["brand"])
        brand.append(Gtk.Image(icon_name="system-file-manager-symbolic", pixel_size=18))
        brand.append(label("Dosyalar"))
        bar.append(brand)
        self.previous = button("Geri  Alt+←", lambda: self.history(True), "go-previous-symbolic")
        self.next = button("İleri  Alt+→", lambda: self.history(False), "go-next-symbolic")
        self.up = button("Üst klasör  Alt+↑", self.parent_folder, "go-up-symbolic")
        for widget in (self.previous, self.next, self.up):
            bar.append(widget)
        self.location = Gtk.Entry(hexpand=True, width_chars=8, tooltip_text="Konum  Ctrl+L")
        self.location.connect("activate", self.enter_path)
        focus = Gtk.EventControllerFocus()
        focus.connect("leave", lambda *_: self.show_path())
        self.location.add_controller(focus)
        bar.append(self.location)
        bar.append(button("Ara  Ctrl+F", self.find, "system-search-symbolic"))
        self.switch = button("Liste görünümü", self.toggle_view, "view-list-symbolic")
        bar.append(self.switch)
        self.options = Gtk.MenuButton(icon_name="open-menu-symbolic", tooltip_text="Görünüm ve sıralama")
        self.options.set_popover(self.options_menu())
        bar.append(self.options)
        bar.append(button("Kapat", self.close, "window-close-symbolic", "close"))
        return bar

    def options_menu(self):
        menu = Gtk.Popover(has_arrow=False)
        box = Gtk.Box(orientation=VERTICAL, spacing=3, width_request=192)
        menu.set_child(box)
        box.append(label("Sıralama", "category", xalign=0))
        first = None
        for i, title in enumerate(SORTS):
            choice = Gtk.CheckButton(label=title)
            if first is None:
                first = choice
                choice.set_active(True)
            else:
                choice.set_group(first)
            choice.connect("toggled", lambda w, n=i: self.sort(n) if w.get_active() else None)
            box.append(choice)
        box.append(Gtk.Separator())
        self.show_hidden = Gtk.CheckButton(label="Gizli dosyaları göster")
        self.show_hidden.connect("toggled", lambda *_: self.toggle_hidden())
        box.append(self.show_hidden)
        box.append(button("Geri al   Ctrl+Z", lambda: (menu.popdown(), self.reverse())))
        return menu

    def sidebar(self):
        panel = Gtk.Box(orientation=VERTICAL, spacing=4, width_request=169, css_classes=["sidebar"])
        panel.set_hexpand(False)                            # or the names inside, which do expand, take half of the window
        panel.append(label("Konumlar", "category", xalign=0))
        self.links = {}
        for title, icon, path in places():
            if path is None:
                panel.append(Gtk.Separator())
            item = named_button(title, icon, lambda p=path: self.navigate(p))
            panel.append(item)
            self.links[path] = item
            if path is not None:
                self.drop_on(item, lambda x, y, p=path: p)
        panel.append(Gtk.Box(vexpand=True))
        self.create = named_button("Yeni klasör", "folder-new-symbolic", self.new_folder)
        self.create.add_css_class("new")
        panel.append(self.create)
        return panel

    def build_view(self):
        factory = Gtk.SignalListItemFactory()
        factory.connect("setup", self.setup_cell, self.list_mode)
        factory.connect("bind", self.bind_cell)
        factory.connect("unbind", self.clear_cell)
        if self.list_mode:
            view = Gtk.ListView()
        else:
            view = Gtk.GridView(min_columns=1, max_columns=24)
        view.set_factory(factory)
        view.set_model(self.selection)
        view.set_single_click_activate(False)
        view.connect("activate", lambda _, i: self.open_item(self.store[i]))
        click = Gtk.GestureClick(button=0, propagation_phase=Gtk.PropagationPhase.CAPTURE)
        click.connect("pressed", self.clicked)
        view.add_controller(click)
        self.drop_on(view, self.drop_folder)
        self.view = view
        self.scroll.set_child(view)

    def setup_cell(self, _, cell, listing):
        box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL if listing else VERTICAL,
                      spacing=12 if listing else 6, css_classes=["row" if listing else "tile"])
        box.picture = Gtk.Image(pixel_size=30 if listing else 60)
        box.title = label(ellipsize=Pango.EllipsizeMode.MIDDLE, hexpand=True, xalign=0 if listing else .5)
        box.append(box.picture)
        box.append(box.title)
        box.date = None
        if listing:
            box.date = label(style="muted")
            box.amount = label(style="muted", width_request=85, xalign=1)
            box.append(box.date)
            box.append(box.amount)
        else:
            box.title.set_max_width_chars(14)
            box.title.set_justify(Gtk.Justification.CENTER)
            box.title.set_wrap(True)
            box.title.set_wrap_mode(Pango.WrapMode.WORD_CHAR)
            box.title.set_lines(2)
            box.title.set_size_request(-1, 36)
        drag = Gtk.DragSource(actions=COPY)
        drag.connect("prepare", self.drag, cell)
        drag.connect("drag-begin", lambda source, _: source.set_icon(Gtk.WidgetPaintable.new(box.picture), 12, 12))
        box.add_controller(drag)
        cell.set_child(box)

    def bind_cell(self, _, cell):
        item, box = cell.get_item(), cell.get_child()
        box.entry = item
        box.title.set_text(item.name)
        box.set_tooltip_text(fs.display(item.path) if self.query() else item.name)
        if item.folder:
            box.picture.set_from_icon_name("folder")
        else:
            box.picture.set_from_gicon(Gio.content_type_get_icon(mime_type(item.path)))
        if box.date:
            try:
                date = datetime.fromtimestamp(item.modified / 1e9).strftime("%d.%m.%Y   %H:%M")
            except (OSError, ValueError, OverflowError):
                date = "—"
            box.date.set_text(date)
            box.amount.set_text("—" if item.folder else size(item.size))
        if item.picture:
            def loaded(image):
                if box.entry is item and image:
                    box.picture.set_from_paintable(Gdk.Texture.new_for_pixbuf(image))
            box.task = THUMBS.submit(thumbnail, item.key)
            box.task.add_done_callback(lambda f: post(loaded, f.result()) if not f.cancelled() else None)

    def clear_cell(self, _, cell):
        box = cell.get_child()
        box.entry = None
        if getattr(box, "task", None):
            box.task.cancel()
            box.task = None

    def selected(self):
        bits = self.selection.get_selection()
        return [self.store[bits.get_nth(i)] for i in range(bits.get_size())]

    def details(self):
        chosen = self.selected()
        text = f"{len(self.store)} öğe"
        if chosen:
            text += f"    ·    {len(chosen)} seçili"
            if any(not item.folder for item in chosen):
                text += "    ·    " + size(sum(item.size for item in chosen))
        self.summary.set_text(text)

    def hit(self, x, y):
        widget = self.view.pick(x, y, Gtk.PickFlags.DEFAULT)
        while widget and widget != self.view:
            if getattr(widget, "entry", None):
                return widget.entry
            widget = widget.get_parent()
        return None

    def drag(self, _, x, y, cell):
        if self.folder is None or not cell.get_item():
            return None
        if not self.selection.is_selected(cell.get_position()):
            self.selection.select_item(cell.get_position(), True)
        return provider([i.path for i in self.selected()])

    def drop_on(self, widget, destination):
        drop = Gtk.DropTarget.new(Gdk.FileList, COPY)

        def receive(_, value, x, y):
            folder = destination(x, y)
            if folder is None or self.job:
                return False
            try:
                paths = local_files(value)
            except (fs.Problem, ValueError) as error:
                self.notify_error(error)
                return False
            if paths:
                self.start("Kopyalanıyor", lambda job: job.transfer(paths, folder))
                return True
            return False

        drop.connect("drop", receive)
        widget.add_controller(drop)

    def drop_folder(self, x, y):
        entry = self.hit(x, y)
        if self.folder is not None and entry and entry.folder:
            return entry.path
        return self.folder

    def clicked(self, gesture, count, x, y):
        key = gesture.get_current_button()
        if key in (8, 9):
            self.history(key == 8)
            return
        item = self.hit(x, y)
        if not item and key in (1, 3):
            self.selection.unselect_all()
        if key != 3:
            return
        gesture.set_state(Gtk.EventSequenceState.CLAIMED)
        if item:
            found, index = self.store.find(item)
            if found and not self.selection.is_selected(index):
                self.selection.select_item(index, True)
        self.context(x, y)

    def context(self, x, y):
        if self.menu:
            self.menu.popdown()
        chosen = self.selected()
        menu = Gtk.Popover(has_arrow=False)
        menu.set_parent(self.view)
        rect = Gdk.Rectangle()
        rect.x, rect.y, rect.width, rect.height = int(x), int(y), 1, 1
        menu.set_pointing_to(rect)
        box = Gtk.Box(orientation=VERTICAL, spacing=2, width_request=180)
        menu.set_child(box)

        def add(text, fn, danger=False):
            box.append(button(text, lambda: (menu.popdown(), fn()), style="danger" if danger else "action"))

        if self.folder is None:
            if chosen:
                add("Geri yükle", self.restore)
                add("Kalıcı olarak sil…", self.delete, True)
        elif chosen:
            if len(chosen) == 1:
                add("Aç", lambda: self.open_item(chosen[0]))
                if not chosen[0].folder:
                    add("Birlikte aç…", lambda: self.open_with(chosen[0]))
                    add("Önizle", self.preview)
                if self.query():
                    add("Klasörde göster", lambda: self.navigate(chosen[0].path.parent, select=chosen[0].path))
            add("Kopyala", self.copy)
            add("Kes", lambda: self.copy(True))
            if len(chosen) == 1:
                if chosen[0].folder:
                    add("İçine yapıştır", lambda: self.paste(chosen[0].path))
                add("Yeniden adlandır…", self.rename)
            add("Çöpe taşı", self.delete, True)
        else:
            add("Yeni klasör…", self.new_folder)
            add("Yapıştır", self.paste)
        if not chosen:
            add("Geri al", self.reverse)
            add("Yenile", self.reload)
        self.menu = menu
        menu.connect("closed", lambda w: post(w.unparent))
        menu.popup()

    def query(self):
        return self.search.get_text() if self.search.get_visible() else ""

    def show_path(self):
        text = "Çöp" if self.folder is None else fs.display(self.folder)
        if self.folder and str(self.folder) != text:
            text = fs.file_uri(self.folder)
        self.location.set_text(text)
        self.location.set_position(-1)

    def enter_path(self, entry):
        text = entry.get_text()
        try:
            if text == "Çöp":
                self.navigate(None)
                return
            if "://" in text:
                path = fs.from_uri(text)
            else:
                path = Path(os.path.abspath((self.folder or Path.home()) / os.path.expanduser(text)))
            if path.is_file():
                self.navigate(path.parent, select=path)
            else:
                self.navigate(path)
        except (OSError, ValueError, fs.Problem) as error:
            self.notify_error(error)

    def navigate(self, path, remember=True, select=None):
        if path is not None and path.is_relative_to(fs.TRASH):
            path = None
        if remember and path != self.folder:
            self.back.append(self.folder)
            self.forward.clear()
        self.folder = path
        self.search.set_visible(False)
        self.search.set_text("")
        if not self.job:
            self.status("")
        self.show_path()
        self.previous.set_sensitive(bool(self.back))
        self.next.set_sensitive(bool(self.forward))
        self.up.set_sensitive(path is not None and path != path.parent)
        self.create.set_sensitive(path is not None)
        for dest, link in self.links.items():
            (link.add_css_class if path == dest else link.remove_css_class)("selected")
        if self.monitor:
            self.monitor.cancel()
            self.monitor = None
        self.watch()
        self.store.remove_all()
        self.empty.set_visible(False)
        self.free.set_text("")
        self.view.grab_focus()
        self.reload([select] if select else [])

    def watch(self):
        path = self.folder or fs.TRASH / "files"
        if not self.folder:
            while not path.exists() and path.parent != path:
                path = path.parent
        try:
            self.monitor = Gio.File.new_for_path(str(path)).monitor_directory(Gio.FileMonitorFlags.NONE, None)
            self.monitor.connect("changed", self.changed)
        except GLib.Error:
            pass

    def changed(self, *_):
        if self.closed or self.job or self.timer:
            return

        def refresh():
            self.timer = None
            if not self.closed and not self.job:
                if self.folder is None or not self.monitor:
                    if self.monitor:
                        self.monitor.cancel()
                    self.watch()
                self.reload()
            return False
        self.timer = GLib.timeout_add(220, refresh)

    def reload(self, select=None):
        if self.closed:
            return
        self.scanning.set()
        token = self.scanning = threading.Event()
        folder, query, hidden, order = self.folder, self.query(), self.hidden, self.order
        if not self.job and (query or self.searching):
            self.searching = bool(query)
            self.status("Aranıyor…" if query else "", bool(query))

        def load():
            try:
                items, warning = scan(folder, query, hidden, order, token)
                try:
                    free = size(shutil.disk_usage(folder or Path.home()).free) + " boş"
                except OSError:
                    free = ""
            except fs.Stopped:
                return
            except (OSError, ValueError, RuntimeError) as error:
                items, warning, free = [], fs.message(error), ""
            if not token.is_set():
                post(apply, items, warning, free)

        def apply(items, warning, free):
            if token.is_set():
                return
            if not self.job and self.searching:
                self.searching = False
                self.status("")
            if warning and items and not self.job:
                self.status(warning)
            keep = set(select if select is not None else (i.path for i in self.selected()))
            self.store.splice(0, len(self.store), items)
            self.selection.unselect_all()
            if keep:
                selected = Gtk.Bitset.new_empty()
                for n, item in enumerate(items):
                    if item.path in keep:
                        selected.add(n)
                self.selection.set_selection(selected, selected)
                if select and selected.get_size():
                    self.view.scroll_to(selected.get_minimum(), Gtk.ListScrollFlags.FOCUS, None)
            self.empty.set_visible(not items)
            self.empty_icon.set_from_icon_name("system-search-symbolic" if query else
                                               "user-trash-symbolic" if folder is None else "folder-symbolic")
            self.empty_text.set_text(warning or ("Sonuç bulunamadı" if query else
                                                 "Çöp boş" if folder is None else "Klasör boş"))
            self.free.set_text(free)
            self.details()
        worker(load)

    def history(self, backwards):
        source, target = (self.back, self.forward) if backwards else (self.forward, self.back)
        if source:
            target.append(self.folder)
            self.navigate(source.pop(), False)

    def parent_folder(self):
        if self.folder is not None and self.folder != self.folder.parent:
            self.navigate(self.folder.parent, select=self.folder)

    def sort(self, order):
        self.order = order
        self.reload()

    def toggle_hidden(self):
        self.hidden = self.show_hidden.get_active()
        self.reload()

    def toggle_view(self):
        self.list_mode = not self.list_mode
        self.switch.set_icon_name("view-grid-symbolic" if self.list_mode else "view-list-symbolic")
        self.switch.set_tooltip_text("Simge görünümü" if self.list_mode else "Liste görünümü")
        self.build_view()
        self.view.grab_focus()

    def find(self, active=True):
        self.search.set_visible(active)
        if active:
            self.search.grab_focus()
            self.search.select_region(0, -1)
        else:
            self.search.set_text("")
            self.view.grab_focus()
        self.reload()

    def first(self):
        if len(self.store):
            self.selection.select_item(0, True)
            self.view.scroll_to(0, Gtk.ListScrollFlags.FOCUS, None)
            self.view.grab_focus()

    def status(self, text, busy=False):
        self.notice.set_visible(bool(text))
        self.note.set_text(text)
        self.progress.set_visible(busy)
        self.stop.set_visible(busy)
        self.dismiss.set_visible(not busy)
        if self.pulsing:
            GLib.source_remove(self.pulsing)
            self.pulsing = None
        if busy:
            self.progress.pulse()
            self.pulsing = GLib.timeout_add(100, self.pulse)

    def pulse(self):
        self.progress.pulse()
        return True

    def notify_error(self, error):
        if not self.job and not self.closed:
            self.status(fs.message(error))

    def stop_work(self):
        if self.job:
            self.job.cancel.set()
            self.note.set_text("Durduruluyor…")
        else:
            self.find(False)

    def close_window(self, *_):
        if self.job:
            self.stop_work()
            self.closing = True
            return True
        self.closed = True
        self.status("")
        self.scanning.set()
        if self.monitor:
            self.monitor.cancel()
        if self.menu and self.menu.get_parent():
            self.menu.popdown()
        return False

    def conflict(self, path):
        # The worker waits while GTK continues servicing the main loop.
        done = threading.Event()
        result = ["cancel", False]

        def ask():
            box = Gtk.Box(orientation=VERTICAL, spacing=12)
            box.append(line(fs.display(path.name), max_width_chars=42))
            box.append(label("Değiştirirseniz eski öğe Çöp’e taşınır.", "muted", xalign=0))
            all_items = Gtk.CheckButton(label="Hepsi için uygula")
            box.append(all_items)

            def decide(value):
                result[:] = [value, all_items.get_active()]
                done.set()

            popup(self, "Bu ad zaten kullanılıyor", box, [
                ("Değiştir", lambda: decide("replace"), "danger"),
                ("İkisini de tut", lambda: decide("keep"), "primary"),
            ], "İkisini de tut", done.set)
        post(ask)
        done.wait()
        return result

    def start(self, title, action, after=None):
        if self.job or self.closed:
            return
        last = 0
        folder = self.folder

        def progress(path, amount, total):
            nonlocal last
            if time.monotonic() - last > .08:
                last = time.monotonic()
                post(update, path, amount, total)

        def update(path, amount, total):
            if self.job is job:
                self.note.set_text(title + "  ·  " + fs.display(path.name))
                if total:
                    if self.pulsing:
                        GLib.source_remove(self.pulsing)
                        self.pulsing = None
                    self.progress.set_fraction(min(1, amount / total))
                else:
                    self.progress.pulse()

        def run():
            try:
                action(job)
                error = None
            except Exception as exc:
                error = fs.message(exc)
            post(finish, error)

        def finish(error):
            self.job = None
            if job.changes:
                self.undo = job.changes
            if self.closing:
                self.close()
                return
            if after and not error:
                after()
            self.status(error or "")
            self.reload(job.completed if self.folder == folder else None)

        self.job = job = fs.Job(self.conflict, progress)
        self.status(title + "…", True)
        worker(run)

    def copy(self, cut=False):
        chosen = self.selected()
        if self.folder is not None and chosen:
            self.get_clipboard().set_content(provider([i.path for i in chosen], cut))
            if not self.job:
                self.status(f"{len(chosen)} öğe " + ("taşınmaya hazır." if cut else "panoya kopyalandı."))

    def paste(self, dest=None):
        folder = dest or self.folder
        if folder is None or self.job:
            return
        clipboard = self.get_clipboard()
        content = clipboard.get_content()

        def received(paths, cut):
            def clear():
                if cut and content and clipboard.get_content() == content:
                    clipboard.set_content(None)
            self.start("Taşınıyor" if cut else "Kopyalanıyor",
                       lambda job: job.transfer(paths, folder, cut), clear)
        read_clipboard(clipboard, received, self.status)

    def prompt(self, title, value, submit, end=-1):
        field = Gtk.Entry(text=value, activates_default=True, width_chars=32)
        popup(self, title, field, [(title, lambda: submit(field.get_text()), "primary")], title)
        field.grab_focus()
        field.select_region(0, end)

    def new_folder(self):
        folder = self.folder
        if folder is not None:
            self.prompt("Klasör oluştur", "Yeni klasör",
                        lambda name: self.start("Oluşturuluyor", lambda job: job.mkdir(folder, name)))

    def rename(self):
        chosen = self.selected()
        if self.folder is not None and len(chosen) == 1:
            item = chosen[0]
            self.prompt("Yeniden adlandır", item.name,
                        lambda name: self.start("Ad değiştiriliyor", lambda j: j.rename(item.path, name))
                        if name != item.name else None, -1 if item.folder else len(Path(item.name).stem))

    def delete(self):
        chosen = self.selected()
        if not chosen:
            return
        paths = [i.path for i in chosen]
        if self.folder is not None:
            self.start("Çöpe taşınıyor", lambda j: j.trash_items(paths))
            return
        expected = {i.path: i.stamp for i in chosen}
        text = "\n".join(i.name for i in chosen)
        names = label(text, wrap=True, wrap_mode=Pango.WrapMode.WORD_CHAR, xalign=0, max_width_chars=44)
        box = Gtk.Box(orientation=VERTICAL, spacing=12)
        box.append(label("Bu işlem geri alınamaz.", "muted", xalign=0))
        box.append(Gtk.ScrolledWindow(child=names, max_content_height=220, propagate_natural_height=True,
                                      hscrollbar_policy=Gtk.PolicyType.NEVER))
        popup(self, "Kalıcı olarak silinsin mi?", box,
              [("Kalıcı olarak sil", lambda: self.start("Siliniyor", lambda j: j.delete(paths, expected)), "danger")])

    def restore(self):
        paths = [i.path for i in self.selected()]
        if self.folder is None and paths:
            self.start("Geri yükleniyor", lambda job: job.restore(paths))

    def reverse(self):
        if self.undo:
            self.start("Geri alınıyor", lambda job: job.undo(self.undo))
        elif not self.job:
            self.status("Geri alınacak işlem yok.")

    def open_item(self, item, app=None):
        if self.folder is None:
            self.restore()
        elif item.folder:
            self.navigate(item.path)
        else:
            def run():
                try:
                    launch(item.path, app)
                except (GLib.Error, OSError, ValueError, fs.Problem) as error:
                    post(self.notify_error, error)
            worker(run)

    def open_with(self, item):
        box = Gtk.Box(orientation=VERTICAL, spacing=3)
        scroll = Gtk.ScrolledWindow(child=box, height_request=320, hscrollbar_policy=Gtk.PolicyType.NEVER)
        dialog = popup(self, "Birlikte aç", scroll, [])

        def choose(app):
            dialog.destroy()
            self.open_item(item, app)

        def populate(apps):
            for app in apps:
                row = named_button(app.get_display_name(), "application-x-executable-symbolic",
                                   lambda a=app: choose(a))
                if app.get_icon():
                    row.get_child().get_first_child().set_from_gicon(app.get_icon())
                box.append(row)
            if not apps:
                box.append(label("Uygulama bulunamadı."))

        def load():
            apps = [a for a in Gio.AppInfo.get_all() if a.should_show() and a.get_executable()
                    and a.get_id() not in ("dosyalar.desktop", APP_ID + ".desktop")
                    and GLib.find_program_in_path(a.get_executable())]
            post(populate, sorted(apps, key=lambda a: fold(a.get_display_name())))
        worker(load)

    def preview(self):
        chosen = self.selected()
        if len(chosen) != 1 or self.folder is None:
            return
        item = chosen[0]
        box = Gtk.Box(orientation=VERTICAL, spacing=12)
        box.append(line(item.name, max_width_chars=45))
        if not item.folder:
            box.append(label(size(item.size), "muted", xalign=0))
        dialog = popup(self, "Önizleme", box, [("Aç", lambda: self.open_item(item), "primary")], "Aç")
        keys = Gtk.EventControllerKey(propagation_phase=Gtk.PropagationPhase.CAPTURE)
        keys.connect("key-pressed", lambda _, k, *a: (dialog.destroy() or True) if k == Gdk.KEY_space else False)
        dialog.add_controller(keys)
        if not item.regular or item.path.suffix.lower() == ".pdf":
            return

        def show(data):
            if not dialog.get_visible() or data is None:
                return
            if item.picture:
                box.append(Gtk.Picture(paintable=Gdk.Texture.new_for_pixbuf(data),
                                       width_request=480, height_request=320, content_fit=Gtk.ContentFit.CONTAIN))
            else:
                view = Gtk.TextView(editable=False, cursor_visible=False, monospace=True,
                                    wrap_mode=Gtk.WrapMode.WORD_CHAR)
                view.get_buffer().set_text(data)
                box.append(Gtk.ScrolledWindow(child=view, width_request=490, height_request=320))

        def read():
            try:
                if item.picture:
                    post(show, picture(item.path, 850))
                else:
                    with item.path.open("rb") as stream:
                        data = stream.read(65536)
                    if b"\0" not in data:
                        post(show, data.decode("utf-8", "replace"))
            except OSError as error:
                post(self.notify_error, error)
        worker(read)

    def key(self, controller, key, code, state):
        key = Gdk.keyval_to_lower(key)
        ctrl = state & Gdk.ModifierType.CONTROL_MASK
        shift = state & Gdk.ModifierType.SHIFT_MASK
        alt = state & Gdk.ModifierType.ALT_MASK
        focus = self.get_focus()
        editing = focus and (focus.is_ancestor(self.location) or focus.is_ancestor(self.search)
                             or focus in (self.location, self.search))
        if ctrl and key == Gdk.KEY_l:
            self.location.grab_focus()
            self.location.select_region(0, -1)
        elif ctrl and key == Gdk.KEY_f:
            self.find()
        elif key == Gdk.KEY_Escape:
            if self.job:
                self.stop_work()
            elif self.search.get_visible():
                self.find(False)
            else:
                self.show_path()
                self.view.grab_focus()
                self.selection.unselect_all()
                self.status("")
        elif alt and key in (Gdk.KEY_Left, Gdk.KEY_Right, Gdk.KEY_Up):
            if key == Gdk.KEY_Up:
                self.parent_folder()
            else:
                self.history(key == Gdk.KEY_Left)
        elif editing:
            return False
        elif ctrl:
            commands = {
                Gdk.KEY_c: self.copy, Gdk.KEY_x: lambda: self.copy(True),
                Gdk.KEY_v: self.paste, Gdk.KEY_z: self.reverse,
                Gdk.KEY_h: lambda: self.show_hidden.set_active(not self.hidden),
                Gdk.KEY_a: self.selection.select_all,
                Gdk.KEY_1: lambda: self.toggle_view() if self.list_mode else None,
                Gdk.KEY_2: lambda: self.toggle_view() if not self.list_mode else None,
                Gdk.KEY_n: self.new_folder if shift else lambda: Window(self.get_application(), self.folder).present(),
                Gdk.KEY_w: self.close,
            }
            if key not in commands:
                return False
            commands[key]()
        elif key == Gdk.KEY_F2:
            self.rename()
        elif key == Gdk.KEY_F5:
            self.reload()
        elif key == Gdk.KEY_Delete:
            self.delete()
        elif key == Gdk.KEY_BackSpace:
            self.parent_folder()
        elif key == Gdk.KEY_Menu or (shift and key == Gdk.KEY_F10):
            self.context(32, 32)
        elif key in (Gdk.KEY_space, Gdk.KEY_Return, Gdk.KEY_KP_Enter) and focus and (
                focus == self.view or focus.is_ancestor(self.view)):
            chosen = self.selected()
            if not chosen:
                return False
            if key == Gdk.KEY_space:
                self.preview()
            elif self.folder is None:
                self.restore()
            else:
                self.open_item(chosen[0])
        else:
            return False
        return True


def appearance():
    sys.path.append("/usr/lib/corridor")
    try:
        import home_preferences as prefs
        values = prefs.effective_preferences()
        color = prefs.readable_accent(values["accent"] or prefs.DEFAULT_ACCENT)
        return color, values["reduce_motion"]
    except (ImportError, OSError, ValueError, AttributeError, KeyError):
        return "#a0e4e0", False


class Dosyalar(Gtk.Application):
    def __init__(self):
        super().__init__(application_id=APP_ID, flags=Gio.ApplicationFlags.HANDLES_OPEN)

    def do_startup(self):
        Gtk.Application.do_startup(self)
        color, reduced = appearance()
        css = Gtk.CssProvider()
        source = Path(__file__).with_suffix(".css").read_text(encoding="utf-8")
        if reduced:
            source += "\n* { transition-duration: 0ms; animation-duration: 0ms; }"
        css.load_from_string(source.replace("#a0e4e0", color))
        Gtk.StyleContext.add_provider_for_display(Gdk.Display.get_default(), css,
                                                  Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION)
        if reduced:
            Gtk.Settings.get_default().set_property("gtk-enable-animations", False)

    def do_activate(self):
        Window(self, Path.home()).present()

    def do_open(self, files, count, hint):
        for file in files:
            try:
                path = fs.from_uri(file.get_uri())
            except (ValueError, fs.Problem) as error:
                window = Window(self, Path.home())
                window.notify_error(error)
            else:
                if path.is_file():
                    window = Window(self, path.parent)
                    window.reload([path])
                else:
                    window = Window(self, path)
            window.present()


if __name__ == "__main__":
    GLib.set_application_name("Dosyalar")
    sys.exit(Dosyalar().run(sys.argv))
