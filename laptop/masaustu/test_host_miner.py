"""python3 -B -m unittest test_host_miner   (no root, no real card)"""
import json, socket, struct, subprocess, tempfile, threading, time, unittest
from pathlib import Path
from unittest.mock import patch
import host_miner as m

HEADER = struct.Struct("<6sII")


class CardReturn(unittest.TestCase):
    def test_failed_attach_keeps_retry_and_skips_success_notice(self):
        status = {"lease": "host", "doors": {"windows": {"state": "running", "booted": True}}}
        with patch.object(m, "gpu_present", return_value=True), patch.object(m, "Qmp") as qmp, \
                patch.object(m.os.path, "realpath", return_value="/mock/vfio-pci"), \
                patch.object(m.time, "time", return_value=105), patch.object(m, "log"), \
                patch.object(m, "windows_rescan") as scan, patch.object(m, "notify") as notify, \
                patch.object(m.subprocess, "run") as run:
            qmp.return_value.__enter__.return_value.ask.return_value = []
            run.side_effect = subprocess.CalledProcessError(1, "attach")
            self.assertEqual(m.windows_card(status, True, 100), (True, 100))
            self.assertTrue(run.call_args.kwargs["check"])
            scan.assert_not_called()
            notify.assert_not_called()


class Eject(unittest.TestCase):
    def listen(self, events):
        folder = tempfile.mkdtemp(); path = folder + "/s"
        server = socket.socket(socket.AF_UNIX); server.bind(path); server.listen(2)
        def serve():
            c, _ = server.accept(); size = HEADER.unpack(c.recv(14))[1]; self.asked = json.loads(c.recv(size))
            for kind, value in [(2, {"success": True}), *events]:
                body = json.dumps(value).encode(); c.sendall(HEADER.pack(b"i3-ipc", len(body), kind) + body)
            time.sleep(.5)
        threading.Thread(target=serve, daemon=True).start()
        urgent, eject = threading.Event(), threading.Event()
        ticks = m.SwayTicks(urgent, eject); ticks.socket_path = lambda: path; ticks.start(); time.sleep(.3)
        return urgent.is_set(), eject.is_set()

    def test_shortcut_and_menu(self):
        self.assertEqual(self.listen([(0x80000005, {"binding": {"command": "nop corridor-gpu-detach"}})]), (True, True))
        self.assertEqual(set(self.asked), {"tick", "binding"})
        self.assertEqual(self.listen([(0x80000007, {"payload": "nop corridor-gpu-detach"})]), (True, True))

    def test_other_keys(self):
        self.assertEqual(self.listen([(0x80000005, {"binding": {"command": "nop ada-max"}})]), (False, False))

    def test_survives_restart(self):
        with patch.object(m, "RUN", Path(tempfile.mkdtemp())), patch.object(m, "EJECTED", Path(tempfile.mkdtemp(), "ejected")):
            self.assertEqual(m.load_eject(), 0.0)
            m.save_eject(12.5); self.assertEqual(m.load_eject(), 12.5)
            m.save_eject(0.0); self.assertEqual(m.load_eject(), 0.0)

    def test_pulled_cable_kills_guest(self):
        guest, wake, lost = m.Guest(), threading.Event(), [False]
        guest.process = subprocess.Popen(["sleep", "30"])
        with patch.object(m, "card_lost", lambda: lost[0]):
            m.CardWatch(guest, wake).start(); time.sleep(.6); self.assertTrue(guest.running)
            lost[0] = True; guest.process.wait(2)
            self.assertTrue(wake.wait(1))


if __name__ == "__main__":
    unittest.main()
