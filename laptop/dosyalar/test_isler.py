import errno
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import isler as fs


class Files(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.dest = self.root / "dest"
        self.dest.mkdir()
        self.job = fs.Job(trash=self.root / "Trash")
        self.doc = self.root / "İş notu\n\udcff.pdf"
        self.doc.write_bytes(b"hello")

    def test_paths(self):
        self.assertEqual(fs.from_uri(fs.file_uri(self.doc)), self.doc)
        for uri in ("file://other/tmp/a", "file:///tmp/%00", "https://example.org"):
            self.assertRaises(fs.Problem, fs.from_uri, uri)
        for name in ("", "..", ".", "/a", "../a", "a\0b"):
            self.assertRaises(fs.Problem, self.job.mkdir, self.dest, name)
        self.job.mkdir(self.dest, "a")
        self.assertTrue((self.dest / "a").is_dir())

    def test_keep_all(self):
        (self.dest / self.doc.name).touch()
        other = self.root / "x"
        other.touch()
        (self.dest / "x").touch()
        calls = []
        self.job.ask = lambda p: (calls.append(p) or "keep", True)
        self.job.transfer([self.doc, other], self.dest)
        self.assertEqual(len(calls), 1)
        self.assertEqual((self.dest / "İş notu\n\udcff (2).pdf").read_bytes(), b"hello")
        self.assertTrue((self.dest / "x (2)").exists())

    def test_trash(self):
        self.job.trash_items([self.doc])
        change = self.job.changes[0]
        self.assertEqual(fs.original(change.info), self.doc)
        self.assertFalse(self.doc.exists())
        self.job.restore([change.target])
        self.assertEqual(self.doc.read_bytes(), b"hello")
        self.assertFalse(change.info.exists())
        self.assertRaises(fs.Problem, self.job.delete, [self.doc])

    def test_symlinks(self):
        (self.dest / "link").symlink_to(self.doc)
        (self.dest / "loop").symlink_to(self.dest)
        self.job.transfer([self.dest], self._folder())
        copied = self.job.completed[-1]
        self.assertEqual((copied / "link").readlink(), self.doc)
        self.job.trash_items([copied])
        self.job.delete([self.job.changes[-1].target])
        self.assertTrue(self.doc.exists())
        alias = self.root / "alias"
        alias.symlink_to(self.dest)
        self.assertRaises(fs.Problem, self.job.transfer, [self.dest], alias)

    def _folder(self):
        path = self.root / "target"
        path.mkdir()
        return path

    def test_undo(self):
        target = self.dest / self.doc.name
        target.write_bytes(b"old")
        self.job.ask = lambda p: ("replace", False)
        self.job.transfer([self.doc], self.dest, True)
        self.job.rename(target, "new")
        self.job.trash_items([self.dest / "new"])
        self.job.undo(self.job.changes)
        self.assertEqual(target.read_bytes(), b"old")
        self.assertEqual(self.doc.read_bytes(), b"hello")

    def test_cancel(self):
        self.job.progress = lambda path, done, total: done and self.job.cancel.set()
        self.assertRaises(fs.Stopped, self.job.transfer, [self.doc], self.dest)
        self.assertEqual(list(self.dest.iterdir()), [])
        self.assertTrue(self.doc.exists())

    def test_no_space(self):
        with patch("os.fsync", side_effect=OSError(errno.ENOSPC, "")):
            self.assertRaises(OSError, self.job.transfer, [self.doc], self.dest)
        self.assertEqual(list(self.dest.iterdir()), [])
        self.assertEqual(self.doc.read_bytes(), b"hello")

    def test_racing_writer(self):
        target = self.dest / self.doc.name
        self.job.progress = lambda *a: target.write_bytes(b"other")
        self.assertRaises(FileExistsError, self.job.transfer, [self.doc], self.dest)
        self.assertEqual(target.read_bytes(), b"other")
        self.assertTrue(self.doc.exists())

    def test_cancel_replace(self):
        target = self.dest / self.doc.name
        target.write_bytes(b"old")
        self.job.ask = lambda p: ("cancel", False)
        self.assertRaises(fs.Stopped, self.job.transfer, [self.doc], self.dest, True)
        self.assertEqual(self.doc.read_bytes(), b"hello")
        self.assertEqual(target.read_bytes(), b"old")

    def test_failed_replace_restores_old_file(self):
        target = self.dest / self.doc.name
        target.write_bytes(b"old")
        self.job.ask = lambda p: ("replace", False)
        publish = fs.publish

        def fail(src, dest):
            if src.name == "data":
                raise OSError(errno.ENOSPC, "")
            publish(src, dest)

        with patch.object(fs, "publish", fail):
            self.assertRaises(OSError, self.job.transfer, [self.doc], self.dest)
        self.assertEqual(self.doc.read_bytes(), b"hello")
        self.assertEqual(target.read_bytes(), b"old")
        self.assertEqual(list(self.dest.iterdir()), [target])

    def test_changed_during_confirmation(self):
        self.job.trash_items([self.doc])
        path = self.job.changes[0].target
        expected = {path: fs.stamp(path.lstat())}
        path.write_bytes(b"new")
        self.assertRaises(fs.Problem, self.job.delete, [path], expected)
        self.assertEqual(path.read_bytes(), b"new")
        self.assertRaises(fs.Problem, self.job.delete, [self.job.files / ".."])

    def test_trash_symlink(self):
        link = self.root / "link"
        link.symlink_to(self.doc)
        self.job.trash_items([link])
        path = self.job.changes[0].target
        self.assertTrue(path.is_symlink())
        self.job.delete([path])
        self.assertEqual(self.doc.read_bytes(), b"hello")

    def test_cancelled_tree(self):
        sub = self.dest / "a"
        sub.mkdir()
        (sub / "f").touch()
        sub.chmod(0o555)
        self.addCleanup(sub.chmod, 0o755)
        output = self._folder()
        copy = self.job._copy

        def cancel(src, dst, manifest, parent=None):
            copy(src, dst, manifest, parent)
            if parent is None:
                self.job.cancel.set()

        with patch.object(self.job, "_copy", cancel):
            self.assertRaises(fs.Stopped, self.job.transfer, [self.dest], output)
        self.assertTrue((sub / "f").exists())
        self.assertEqual(list(output.iterdir()), [])

    def test_cross_device_short_copy(self):
        publish = fs.publish
        write = os.fsync

        def cross(src, dest):
            if src == self.doc:
                raise OSError(errno.EXDEV, "")
            publish(src, dest)

        def short(fd):
            os.ftruncate(fd, 1)
            write(fd)

        with patch.object(fs, "publish", cross), patch("os.fsync", short):
            self.assertRaises(fs.Problem, self.job.transfer, [self.doc], self.dest, True)
        self.assertEqual(self.doc.read_bytes(), b"hello")
        self.assertEqual(list(self.dest.iterdir()), [])

    def test_restore_collision(self):
        self.job.trash_items([self.doc])
        path = self.job.changes[0].target
        self.doc.write_bytes(b"new")
        self.job.ask = lambda p: ("keep", False)
        self.job.restore([path])
        self.assertEqual(self.doc.read_bytes(), b"new")
        self.assertEqual(self.job.completed[-1].read_bytes(), b"hello")

    def test_cross_device(self):
        publish = fs.publish

        def cross(src, dest):
            if src == self.doc:
                raise OSError(errno.EXDEV, "")
            publish(src, dest)

        with patch.object(fs, "publish", cross):
            self.job.transfer([self.doc], self.dest, True)
        self.assertFalse(self.doc.exists())
        self.assertEqual((self.dest / self.doc.name).read_bytes(), b"hello")


if __name__ == "__main__":
    unittest.main()
