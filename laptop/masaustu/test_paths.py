"""Check script defaults without starting the installer or any GUI program."""
from pathlib import Path
import unittest


class OutputPaths(unittest.TestCase):
    def test_private_output_directories(self):
        root = Path(__file__).resolve().parents[1]
        for name in ("ada/kur.sh", "ada/test_baslik.sh", "ada/test_hafif.sh",
                     "ada/test_canli.sh", "ada/test_canli2.sh", "masaustu/test_ui.sh"):
            with self.subTest(script=name):
                script = (root / name).read_text()
                self.assertNotIn("/tmp/shim", script)
                self.assertNotIn("rm -rf $O", script)
                self.assertRegex(script, r"mktemp -d /tmp/corridor-\w+\.X{8}")
                self.assertNotIn("/tmp/kuruldu.png", script)
                self.assertNotIn("/tmp/ov", script)
