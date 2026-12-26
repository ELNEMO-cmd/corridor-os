"""Local file operations. Paths stay in filesystem encoding until display time."""

import ctypes
import errno
import os
import shutil
import stat
import tempfile
import threading
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from urllib.parse import quote_from_bytes, unquote_to_bytes, urlsplit

TRASH = Path(os.environ.get("XDG_DATA_HOME") or Path.home() / ".local/share") / "Trash"


class Problem(Exception):
    pass


class Stopped(Problem):
    def __init__(self):
        super().__init__("İşlem durduruldu.")


def message(error):
    if isinstance(error, Problem):
        return str(error)
    return {
        errno.ENOSPC: "Diskte yeterli yer yok.",
        errno.EDQUOT: "Disk kotası dolu.",
        errno.EACCES: "Bu işlem için izniniz yok.",
        errno.EPERM: "Bu işlem için izniniz yok.",
        errno.EROFS: "Bu disk salt okunur.",
        errno.ENOENT: "Dosya veya klasör artık burada değil.",
        errno.ENOTDIR: "Bu konum bir klasör değil.",
        errno.EEXIST: "Bu ad zaten kullanılıyor.",
        errno.ENAMETOOLONG: "Dosya adı çok uzun.",
        errno.ELOOP: "Bağlantı açılamadı.",
        errno.ENOTEMPTY: "Klasör artık boş değil.",
    }.get(getattr(error, "errno", None), "İşlem tamamlanamadı.")


def display(value):
    return os.fsencode(value).decode("utf-8", "backslashreplace").replace("\n", "↵").replace("\r", "␍")


def file_uri(path):
    return "file://" + quote_from_bytes(os.fsencode(path))


def from_uri(uri):
    parsed = urlsplit(uri)
    path = os.fsdecode(unquote_to_bytes(parsed.path))
    if (parsed.scheme != "file" or parsed.netloc not in ("", "localhost")
            or not path.startswith("/") or "\0" in path or parsed.query or parsed.fragment):
        raise Problem("Yalnızca yerel dosyalar açılabilir.")
    return Path(os.path.normpath(path))


def named(parent, name):
    if not name or name in (".", "..") or "/" in name or "\0" in name:
        raise Problem("Geçerli bir ad yazın.")
    return parent / name


def unique(path):
    suffix = path.suffix
    stem = path.name.removesuffix(suffix)
    number = 2
    while True:
        tail = f" ({number}){suffix}"
        if len(os.fsencode(tail)) > 250:
            suffix = ""
            continue
        while len(os.fsencode(stem + tail)) > 255:
            stem = stem[:-1]
        candidate = path.with_name(stem + tail)
        if not os.path.lexists(candidate):
            return candidate
        number += 1


# Linux renameat2 closes the gap between a name check and publication.
_rename = ctypes.CDLL(None, use_errno=True).renameat2
_rename.argtypes = (ctypes.c_int, ctypes.c_char_p, ctypes.c_int, ctypes.c_char_p, ctypes.c_uint)


def publish(source, target):
    if _rename(-100, os.fsencode(source), -100, os.fsencode(target), 1):
        code = ctypes.get_errno()
        raise OSError(code, os.strerror(code), target)


def canonical(path):
    # Resolve the containing directory, never the final symlink.
    return path.parent.resolve() / path.name


def stamp(st):
    return st.st_dev, st.st_ino, st.st_mode, st.st_size, st.st_mtime_ns, st.st_ctime_ns


def check(current, expected):
    if current != expected:
        raise Problem("Dosya değiştiği için işlem durduruldu.")


def discard_temp(path):
    # A staged tree can contain read-only directories copied before a failure.
    for root, dirs, _ in os.walk(path):
        for name in dirs:
            sub = Path(root) / name
            if not sub.is_symlink():
                sub.chmod(0o700, follow_symlinks=False)
    shutil.rmtree(path)


@dataclass
class Change:
    source: Path
    target: Path
    identity: tuple
    info: Path | None = None
    replaced: "Change | None" = None


def original(info):
    if not stat.S_ISREG(info.lstat().st_mode):
        raise Problem("Çöp kaydı okunamadı.")
    with info.open("rb") as stream:
        lines = stream.read(65536).splitlines()
    if lines and lines[0].strip() == b"[Trash Info]":
        for line in lines[1:]:
            if line.startswith(b"Path="):
                raw = os.fsdecode(unquote_to_bytes(line[5:]))
                path = Path(raw)
                if path.is_absolute() and path.name and ".." not in path.parts and "\0" not in raw:
                    return path
    raise Problem("Dosyanın eski konumu bulunamadı.")


class Job:
    """One user action. Keep completed moves undoable even after a later failure."""

    def __init__(self, ask=None, progress=None, trash=TRASH):
        self.ask = ask
        self.progress = progress or (lambda path, done, total: None)
        self.trash = trash
        self.files = trash / "files"
        self.info = trash / "info"
        self.cancel = threading.Event()
        self.choice = None
        self.changes = []
        self.completed = []

    def poll(self):
        if self.cancel.is_set():
            raise Stopped()

    def outside(self, path):
        if path.name in ("", "..") or canonical(path).is_relative_to(self.trash.resolve()):
            raise Problem("Çöp içinde bu işlem yapılamaz.")

    def clash(self, target):
        if not os.path.lexists(target):
            return target, None
        identity = stamp(target.lstat())
        answer = self.choice
        if not answer and self.ask:
            answer, remember = self.ask(target)
            if remember:
                self.choice = answer
        self.poll()
        if answer == "keep":
            return unique(target), None
        if answer == "replace":
            return target, identity
        raise Stopped()

    def _copy(self, source, target, manifest, parent=None):
        self.poll()
        st = os.stat(source.name, dir_fd=parent, follow_symlinks=False) if parent is not None else source.lstat()
        before = stamp(st)
        mode = st.st_mode
        name = source.name if parent is not None else source
        self.progress(source, 0, st.st_size if stat.S_ISREG(mode) else 0)
        if stat.S_ISLNK(mode):
            target.symlink_to(os.readlink(name, dir_fd=parent))
        elif stat.S_ISDIR(mode):
            target.mkdir(mode=0o700)
            fd = os.open(name, os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=parent)
            try:
                check(stamp(os.fstat(fd)), before)
                with os.scandir(fd) as entries:
                    for entry in entries:
                        self._copy(source / entry.name, target / entry.name, manifest, fd)
                check(stamp(os.fstat(fd)), before)
            finally:
                os.close(fd)
        elif stat.S_ISREG(mode):
            fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=parent)
            with os.fdopen(fd, "rb") as src, target.open("xb") as dst:
                check(stamp(os.fstat(fd)), before)
                while True:
                    self.poll()
                    block = src.read(1024 * 1024)
                    if not block:
                        break
                    dst.write(block)
                    self.progress(source, dst.tell(), st.st_size)
                dst.flush()
                os.fsync(dst.fileno())
                check(stamp(os.fstat(fd)), before)
            check(target.stat().st_size, st.st_size)
        else:
            raise Problem("Bu tür bir dosya kopyalanamaz.")
        if not stat.S_ISLNK(mode):
            target.chmod(mode & 0o777)
            os.utime(target, ns=(st.st_atime_ns, st.st_mtime_ns))
        manifest.append((source, before))

    @staticmethod
    def _remove_verified(manifest):
        # Never rmtree a move source. A newly arrived child must survive.
        for path, before in reversed(manifest):
            check(stamp(path.lstat()), before)
        for path, before in manifest:
            now = stamp(path.lstat())
            if stat.S_ISDIR(before[2]):
                check(now[:3], before[:3])
                path.rmdir()
            else:
                check(now[:5], before[:5])
                path.unlink()

    def _transfer(self, source, target, move, replace=None):
        self.poll()
        initial = stamp(source.lstat())
        directory = stat.S_ISDIR(initial[2])
        src, dst = canonical(source), canonical(target)
        if src == dst or (directory and dst.is_relative_to(src)) or (replace and src.is_relative_to(dst)):
            raise Problem("Bir klasör kendi içine taşınamaz veya kopyalanamaz.")
        self.progress(source, 0, 0)
        staged = not move or initial[0] != target.parent.stat().st_dev
        backup = None
        manifest = []
        while True:
            temp = None
            try:
                ready = source
                if staged:
                    temp = Path(tempfile.mkdtemp(prefix=".dosyalar-", dir=target.parent))
                    ready = temp / "data"
                    self._copy(source, ready, manifest)
                self.poll()
                check(stamp(source.lstat()), initial)
                if replace:
                    check(stamp(target.lstat()), replace)
                    backup = self._trash(target)
                try:
                    self.poll()
                    publish(ready, target)
                except BaseException as error:
                    if backup:
                        self._rollback(backup)
                        backup = None
                    if not staged and getattr(error, "errno", None) == errno.EXDEV:
                        staged = True
                        replace = stamp(target.lstat()) if replace else None
                        continue
                    raise
                break
            finally:
                if temp:
                    discard_temp(temp)
        if staged and move:
            try:
                self._remove_verified(manifest)
            except (OSError, Problem):
                raise Problem("Kopya hazır ancak kaynak tamamen kaldırılamadı.") from None
        return Change(source, target, stamp(target.lstat())[:2], replaced=backup)

    def transfer(self, paths, folder, move=False):
        for source in dict.fromkeys(paths):
            self.poll()
            self.outside(source)
            target = folder / source.name
            self.outside(target)
            if canonical(source) == canonical(target) and move:
                continue
            if stat.S_ISDIR(source.lstat().st_mode) and folder.resolve().is_relative_to(canonical(source)):
                raise Problem("Klasör kendi içine kopyalanamaz.")
            target, replace = self.clash(target)
            if canonical(source) == canonical(target):
                raise Problem("Dosya kendi üzerine yazılamaz.")
            change = self._transfer(source, target, move, replace)
            if move:
                self.changes.append(change)
            self.completed.append(target)

    def rename(self, source, name):
        self.outside(source)
        target = named(source.parent, name)
        if source != target:
            target, replace = self.clash(target)
            self.changes.append(self._transfer(source, target, True, replace))
        self.completed.append(target)

    def mkdir(self, folder, name):
        target = named(folder, name)
        self.outside(target)
        target, replace = self.clash(target)
        self.poll()
        if replace:
            check(stamp(target.lstat()), replace)
            backup = self._trash(target)
            try:
                target.mkdir()
            except OSError:
                self._rollback(backup)
                raise
        else:
            target.mkdir()
        self.completed.append(target)

    def _trash(self, source):
        self.outside(source)
        if self.trash.resolve().is_relative_to(canonical(source)):
            raise Problem("Çöp klasörü kendi içine taşınamaz.")
        for directory in (self.trash, self.files, self.info):
            directory.mkdir(mode=0o700, parents=True, exist_ok=True)
            if directory.is_symlink() or directory.stat().st_uid != os.getuid():
                raise Problem("Çöp klasörüne erişilemiyor.")
        body = ("[Trash Info]\nPath=" + quote_from_bytes(os.fsencode(source.absolute()))
                + "\nDeletionDate=" + datetime.now().isoformat(timespec="seconds") + "\n")
        base = source.name
        while len(os.fsencode(base)) > 235:
            base = base[:-1]
        n = 0
        while True:
            self.poll()
            key = base if not n else f"{base}.{n}"
            n += 1
            target = self.files / key
            info = self.info / (key + ".trashinfo")
            if os.path.lexists(target):
                continue
            try:
                record = info.open("x", encoding="ascii")
                break
            except FileExistsError:
                continue
        try:
            with record:
                record.write(body)
                record.flush()
                os.fsync(record.fileno())
            change = self._transfer(source, target, True)
            change.info = info
            return change
        except BaseException:
            if not os.path.lexists(target):
                info.unlink(missing_ok=True)
            raise

    def trash_items(self, paths):
        for path in paths:
            self.changes.append(self._trash(path))

    def record(self, path):
        if (path.parent != self.files or path.name in ("", "..")
                or any(d.is_symlink() for d in (self.trash, self.files, self.info))):
            raise Problem("Bu öğe Çöp içinde değil.")
        return self.info / (path.name + ".trashinfo")

    def restore(self, paths):
        for path in paths:
            self.poll()
            info = self.record(path)
            target = original(info)
            self.outside(target)
            target, replace = self.clash(target)
            self._transfer(path, target, True, replace)
            info.unlink()
            self.completed.append(target)

    def _delete(self, path, parent=None):
        self.poll()
        self.progress(path, 0, 0)
        name = path.name if parent is not None else path
        st = os.stat(name, dir_fd=parent, follow_symlinks=False)
        if not stat.S_ISDIR(st.st_mode):
            os.unlink(name, dir_fd=parent)
            return
        fd = os.open(name, os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=parent)
        try:
            with os.scandir(fd) as entries:
                for entry in entries:
                    self._delete(path / entry.name, fd)
        finally:
            os.close(fd)
        os.rmdir(name, dir_fd=parent)

    def delete(self, paths, expected=None):
        for path in paths:
            self.poll()
            info = self.record(path)
            if expected is not None:
                check(stamp(path.lstat()), expected[path])
            self._delete(path)
            info.unlink(missing_ok=True)

    def _rollback(self, change):
        check(stamp(change.target.lstat())[:2], change.identity)
        Job(trash=self.trash)._transfer(change.target, change.source, True)
        if change.info:
            change.info.unlink(missing_ok=True)

    def undo(self, changes):
        while changes:
            self.poll()
            change = changes[-1]
            check(stamp(change.target.lstat())[:2], change.identity)
            target, replace = self.clash(change.source)
            self._transfer(change.target, target, True, replace)
            changes.pop()
            if change.info:
                change.info.unlink(missing_ok=True)
            if change.replaced:
                self._rollback(change.replaced)
            self.completed.append(target)
