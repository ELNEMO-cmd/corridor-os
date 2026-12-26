"""No sockets, screens, GPU or audio: fake transport protocol regressions."""
import unittest
from unittest.mock import Mock

from asistan.backend import RelayBackend
from asistan.eller_mcp import dispatch


class BackendTests(unittest.TestCase):
    def test_existing_relay_payload_and_result_are_preserved(self):
        send = Mock(return_value={"code": "ok", "data": "receipt"})
        backend = RelayBackend("unused.sock", send)
        result = dispatch("ignored", "tools/call", {
            "name": "ekran_gorevi", "arguments": {"gorev": "example"}}, backend=backend)
        send.assert_called_once_with("unused.sock", {
            "op": "call", "tool": "ekran_gorevi", "args": {"gorev": "example"}})
        self.assertFalse(result["isError"])
        self.assertEqual(backend.name, "hands-relay")

    def test_alternative_backend_needs_no_desktop_knowledge(self):
        backend = Mock()
        backend.request.return_value = {"tools": []}
        self.assertEqual(dispatch("unused", "tools/list", {}, backend=backend), {"tools": []})
        backend.request.assert_called_once_with({"op": "list"})

    def test_uncertain_transport_failure_is_not_replayed(self):
        backend = Mock()
        backend.request.side_effect = OSError("private failure")
        result = dispatch("unused", "tools/call", {"name": "ekran_gorevi"}, backend=backend)
        self.assertTrue(result["isError"])
        self.assertEqual(backend.request.call_count, 1)

    def test_handshake_does_not_contact_backend(self):
        backend = Mock()
        result = dispatch("unused", "initialize", {}, backend=backend)
        self.assertEqual(result["serverInfo"]["name"], "eller")
        backend.request.assert_not_called()


if __name__ == "__main__":
    unittest.main()
