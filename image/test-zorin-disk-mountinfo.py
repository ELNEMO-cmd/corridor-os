#!/usr/bin/env python3
"""Regression: a process exiting during the /proc scan must not crash the Zorin disk check."""
import errno, importlib.machinery, importlib.util, sys, unittest
from pathlib import Path

SCRIPT = Path(__file__).parent / "mkosi.extra/usr/lib/corridor/zorin-disk"
loader = importlib.machinery.SourceFileLoader("zorin_disk", str(SCRIPT))
spec = importlib.util.spec_from_loader("zorin_disk", loader)
zorin_disk = importlib.util.module_from_spec(spec)
loader.exec_module(zorin_disk)


class Entry:
    def __init__(self, text=None, error=None):
        self.text, self.error = text, error
    def read_text(self):
        if self.error:
            raise OSError(self.error, "simulated")
        return self.text


class Proc:
    def __init__(self, entries):
        self.entries = entries
    def glob(self, pattern):
        assert pattern == "[0-9]*/mountinfo"
        return iter(self.entries)


class MountinfoScan(unittest.TestCase):
    def test_exiting_processes_are_skipped(self):
        proc = Proc([Entry("1 2 0:1 / / rw"), Entry(error=errno.EINVAL), Entry(error=errno.ESRCH),
                     Entry(error=errno.ENOENT), Entry("3 4 0:2 / /boot rw")])
        self.assertEqual(zorin_disk.read_mountinfos(proc), [["1 2 0:1 / / rw"], ["3 4 0:2 / /boot rw"]])

    def test_other_errors_still_fail_closed(self):
        with self.assertRaises(OSError):
            zorin_disk.read_mountinfos(Proc([Entry(error=errno.EACCES)]))


if __name__ == "__main__":
    unittest.main()
