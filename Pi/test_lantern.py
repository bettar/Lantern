import http.client
import json
import os
import sys
import threading
import unittest
from unittest.mock import MagicMock, Mock, patch
from types import SimpleNamespace

import lantern


class StartupTests(unittest.TestCase):
    def test_polarity_and_gpio_initial_state(self):
        for polarity, active_high in (("active-low", False), ("active-high", True)):
            with self.subTest(polarity=polarity):
                device = Mock()
                gpio = SimpleNamespace(OutputDevice=Mock(return_value=device))
                server = MagicMock()
                with patch.object(sys, "argv", ["lantern.py", "--relay-polarity", polarity]), \
                     patch.dict(os.environ, {"LANTERN_TOKEN": "test-token"}), \
                     patch.dict(sys.modules, {"gpiozero": gpio}), \
                     patch.object(lantern, "Server", return_value=server):
                    lantern.main()
                gpio.OutputDevice.assert_called_once_with(17, active_high=active_high, initial_value=False)
                device.off.assert_called_once_with()
                device.close.assert_called_once_with()


class ServerTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.device = Mock()
        cls.relay = lantern.Relay(cls.device)
        cls.server = lantern.Server(("127.0.0.1", 0), "test-token", cls.relay)
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()
        cls.thread.join()

    def request(self, method, path, body=None, token="test-token"):
        connection = http.client.HTTPConnection(*self.server.server_address, timeout=3)
        headers = {"Authorization": f"Bearer {token}"}
        if body is not None:
            headers["Content-Type"] = "application/json"
        connection.request(method, path, body=body, headers=headers)
        response = connection.getresponse()
        result = response.status, json.loads(response.read())
        connection.close()
        return result

    def test_list_and_dispatch(self):
        status, result = self.request("GET", "/commands")
        self.assertEqual(status, 200)
        self.assertEqual(len(result["commands"]), 8)
        called = []
        original = lantern.COMMANDS["command_2"]["action"]
        lantern.COMMANDS["command_2"]["action"] = lambda: called.append(True)
        try:
            self.assertEqual(self.request("POST", "/command", '{"id":"command_2"}'), (200, {"ok": True}))
            self.assertEqual(called, [True])
        finally:
            lantern.COMMANDS["command_2"]["action"] = original

    def test_light_on_off_and_refresh(self):
        self.relay.set(False)
        self.device.reset_mock()
        self.assertEqual(self.request("GET", "/commands")[1]["commands"][0],
                         {"id": "command_1", "label": "Light On", "on": True})
        status, response = self.request("POST", "/command", '{"id":"command_1","on":true}')
        self.assertEqual(status, 200)
        self.assertEqual(response["command"], {"id": "command_1", "label": "Light Off", "on": False})
        self.device.on.assert_called_once_with()
        self.assertEqual(self.request("GET", "/commands")[1]["commands"][0], response["command"])
        status, response = self.request("POST", "/command", '{"id":"command_1","on":false}')
        self.assertEqual(status, 200)
        self.assertEqual(response["command"]["label"], "Light On")
        self.device.off.assert_called_once_with()

    def test_light_requires_explicit_boolean(self):
        self.assertEqual(self.request("POST", "/command", '{"id":"command_1"}')[0], 400)
        self.assertEqual(self.request("POST", "/command", '{"id":"command_1","on":1}')[0], 400)

    def test_power_off_command(self):
        commands = self.request("GET", "/commands")[1]["commands"]
        self.assertEqual(commands[3], {"id": "command_4", "label": "Power off"})
        with patch.object(lantern.os, "system", return_value=0) as system:
            self.assertEqual(self.request("POST", "/command", '{"id":"command_4"}'), (200, {"ok": True}))
            system.assert_called_once_with("sudo poweroff")
        with patch.object(lantern.os, "system", return_value=256) as system:
            self.assertEqual(self.request("POST", "/command", '{"id":"command_4"}')[0], 500)
            system.assert_called_once_with("sudo poweroff")

    def test_gpio_failure_marks_state_unknown(self):
        device = Mock()
        device.on.side_effect = RuntimeError("GPIO failed")
        relay = lantern.Relay(device)
        with self.assertRaises(RuntimeError):
            relay.set(True)
        with self.assertRaises(RuntimeError):
            relay.command()
        with self.assertRaises(RuntimeError):
            relay.set(False)

    def test_invalid_requests(self):
        self.assertEqual(self.request("GET", "/commands", token="wrong")[0], 401)
        self.assertEqual(self.request("POST", "/command", '{"id":"missing"}')[0], 400)
        self.assertEqual(self.request("POST", "/command", "not json")[0], 400)
        self.assertEqual(self.request("POST", "/command", '[]')[0], 400)
        self.assertEqual(self.request("GET", "/missing")[0], 404)

    def test_action_failure_is_reported(self):
        original = lantern.COMMANDS["command_2"]["action"]
        def fail():
            raise RuntimeError("test failure")
        lantern.COMMANDS["command_2"]["action"] = fail
        try:
            self.assertEqual(self.request("POST", "/command", '{"id":"command_2"}')[0], 500)
        finally:
            lantern.COMMANDS["command_2"]["action"] = original


if __name__ == "__main__":
    unittest.main()
