"""Exercise the Home bridge with a fake worker and Goose socket."""
import json
from pathlib import Path
import sys
import threading
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).parent / "mkosi.extra/usr/lib/corridor"))
import home_eller
import home_freefall


class ClarificationTests(unittest.TestCase):
    settings = home_freefall.Settings("", "", "")
    question = "Kime ne göndereyim?"

    def worker(self, **extra):
        event = dict(event="result", status="rejected", message=self.question, **extra)
        with (patch.object(home_freefall, "runtime"),
              patch.object(home_freefall, "native_binary", return_value="/fake"),
              patch.object(home_freefall, "stop_process"),
              patch.object(home_freefall.subprocess, "Popen") as popen,
              patch.object(home_freefall.os, "set_blocking"),
              patch.object(home_freefall.select, "select", return_value=([True], [True], [])),
              patch.object(home_freefall.os, "read", return_value=(json.dumps(event) + "\n").encode())):
            popen.return_value.stdin.write.side_effect = len
            return home_freefall.request(self.settings, "ask", "Gönder")

    def test_invalid_fields(self):
        for value in (None, "target", [], ["target"] * 6, ["recipient", "unknown"], [1], [{}]):
            with self.subTest(value=value), self.assertRaisesRegex(ValueError, "netleştirme"):
                self.worker(clarification=value)

    def observation(self, local):
        sock = Mock()
        base = dict(id="a" * 32, dry_run=True)
        replies = iter([dict(base, status="tool", step=1, tool="ekran_gorevi", args=dict(gorev="Gönder")),
                        dict(base, status="rejected")])
        with (patch.object(home_freefall, "request", return_value=local),
              patch.object(home_eller, "catalog", return_value={"ekran_gorevi": {}})):
            home_eller.run(sock, replies, dict(base, hands=2), "Gönder", threading.Event(),
                           Mock(), None, 100, hands=self.settings)
        return json.loads(sock.sendall.call_args.args[0])

    def test_clarification(self):
        for fields in (["target"], ["recipient", "content"], ["target"] * 5):
            result = self.observation(self.worker(clarification=fields))
            self.assertEqual(result["code"], "needs_clarification")
            data = json.loads(result["data"])
            self.assertEqual(data["message"], self.question)
            self.assertEqual(data["clarification"], fields)
            for phrase in ("Tekrar deneme", "tahmin etme", "kullanıcıya sor"):
                self.assertIn(phrase, data["instruction"])

    def test_plain_rejection(self):
        self.assertEqual(self.observation(self.worker())["code"], "failed")


if __name__ == "__main__":
    unittest.main()
