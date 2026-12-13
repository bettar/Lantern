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


class CameraTests(unittest.TestCase):
    def test_motion_state_and_commands(self):
        camera = lantern.Camera()
        inactive = SimpleNamespace(stdout="LoadState=loaded\nActiveState=inactive\n")
        active = SimpleNamespace(stdout="LoadState=loaded\nActiveState=active\n")
        with patch.object(lantern.subprocess, "run", side_effect=[inactive, active, inactive]), \
             patch.object(lantern.os, "system", return_value=0) as system:
            self.assertEqual(camera.command()["label"], "Camera On")
            self.assertEqual(camera.set(True)["label"], "Camera Off")
            self.assertEqual(camera.set(False)["label"], "Camera On")
            self.assertEqual([call.args[0] for call in system.call_args_list],
                             ["sudo systemctl restart motion", "sudo systemctl stop motion"])

    def test_motion_errors_are_not_reported_as_success(self):
        camera = lantern.Camera()
        with patch.object(lantern.os, "system", return_value=256):
            with self.assertRaises(RuntimeError):
                camera.set(True)
        with patch.object(lantern.os, "system", return_value=0), \
             patch.object(lantern.subprocess, "run", return_value=SimpleNamespace(stdout="LoadState=loaded\nActiveState=inactive\n")):
            with self.assertRaises(RuntimeError):
                camera.set(True)
        for output in ("LoadState=not-found\nActiveState=inactive\n", "LoadState=loaded\nActiveState=activating\n"):
            with self.subTest(output=output), \
                 patch.object(lantern.subprocess, "run", return_value=SimpleNamespace(stdout=output)):
                with self.assertRaises(RuntimeError):
                    camera.command()


class ServerTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.device = Mock()
        cls.relay = lantern.Relay(cls.device)
        cls.camera = Mock()
        cls.camera.command.return_value = {"id": "command_2", "label": "Camera On", "on": True}
        cls.server = lantern.Server(("127.0.0.1", 0), "test-token", cls.relay, cls.camera)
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
        original = lantern.COMMANDS["command_5"]["action"]
        lantern.COMMANDS["command_5"]["action"] = lambda: called.append(True)
        try:
            self.assertEqual(self.request("POST", "/command", '{"id":"command_5"}'), (200, {"ok": True}))
            self.assertEqual(called, [True])
        finally:
            lantern.COMMANDS["command_5"]["action"] = original

    def test_stats_speaks_time_then_disk_usage(self):
        commands = self.request("GET", "/commands")[1]["commands"]
        self.assertEqual(commands[2], {"id": "command_3", "label": "Stats"})
        with patch.object(lantern, "datetime") as clock, \
             patch.object(lantern.os.path, "ismount", return_value=True) as mounted, \
             patch.object(lantern.shutil, "disk_usage", return_value=SimpleNamespace(used=251, free=749)) as usage, \
             patch.object(lantern.subprocess, "run") as run:
            clock.now.return_value.astimezone.return_value.strftime.return_value = "Date and time"
            self.assertEqual(self.request("POST", "/command", '{"id":"command_3"}'), (200, {"ok": True}))
            mounted.assert_called_once_with("/media/usbstick")
            usage.assert_called_once_with("/media/usbstick")
            self.assertEqual([call.args[0] for call in run.call_args_list],
                             [["espeak", "Date and time"], ["espeak", "USB disk usage is 26 percent."]])

    def test_stats_missing_mount_reports_error(self):
        with patch.object(lantern.os.path, "ismount", return_value=False), \
             patch.object(lantern.shutil, "disk_usage") as usage, \
             patch.object(lantern.subprocess, "run") as run:
            status, response = self.request("POST", "/command", '{"id":"command_3"}')
            self.assertEqual(status, 500)
            self.assertIn("not mounted", response["error"])
            usage.assert_not_called()
            self.assertEqual(run.call_count, 1)

    def test_stats_missing_espeak_reports_error(self):
        with patch.object(lantern.subprocess, "run", side_effect=FileNotFoundError):
            status, response = self.request("POST", "/command", '{"id":"command_3"}')
            self.assertEqual(status, 500)
            self.assertIn("eSpeak is not installed", response["error"])

    def test_camera_dispatch_and_unavailability(self):
        updated = {"id": "command_2", "label": "Camera Off", "on": False}
        self.camera.set.return_value = updated
        self.camera.set.reset_mock()
        self.assertEqual(self.request("POST", "/command", '{"id":"command_2","on":true}'),
                         (200, {"ok": True, "command": updated}))
        self.camera.set.assert_called_once_with(True)
        self.assertEqual(self.request("POST", "/command", '{"id":"command_2"}')[0], 400)
        with patch.object(self.camera, "command", side_effect=RuntimeError("not found")):
            status, response = self.request("GET", "/commands")
            self.assertEqual(status, 200)
            self.assertEqual(response["commands"][1],
                             {"id": "command_2", "label": "Camera unavailable", "available": False})
            self.assertEqual(len(response["commands"]), 8)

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
        original = lantern.COMMANDS["command_5"]["action"]
        def fail():
            raise RuntimeError("test failure")
        lantern.COMMANDS["command_5"]["action"] = fail
        try:
            self.assertEqual(self.request("POST", "/command", '{"id":"command_5"}')[0], 500)
        finally:
            lantern.COMMANDS["command_5"]["action"] = original


if __name__ == "__main__":
    unittest.main()
