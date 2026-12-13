import http.client
import json
import threading
import unittest

import lantern


class ServerTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.server = lantern.Server(("127.0.0.1", 0), "test-token")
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
        original = lantern.COMMANDS["command_1"]["action"]
        lantern.COMMANDS["command_1"]["action"] = lambda: called.append(True)
        try:
            self.assertEqual(self.request("POST", "/command", '{"id":"command_1"}'), (200, {"ok": True}))
            self.assertEqual(called, [True])
        finally:
            lantern.COMMANDS["command_1"]["action"] = original

    def test_invalid_requests(self):
        self.assertEqual(self.request("GET", "/commands", token="wrong")[0], 401)
        self.assertEqual(self.request("POST", "/command", '{"id":"missing"}')[0], 400)
        self.assertEqual(self.request("POST", "/command", "not json")[0], 400)
        self.assertEqual(self.request("POST", "/command", '[]')[0], 400)
        self.assertEqual(self.request("GET", "/missing")[0], 404)

    def test_action_failure_is_reported(self):
        original = lantern.COMMANDS["command_1"]["action"]
        def fail():
            raise RuntimeError("test failure")
        lantern.COMMANDS["command_1"]["action"] = fail
        try:
            self.assertEqual(self.request("POST", "/command", '{"id":"command_1"}')[0], 500)
        finally:
            lantern.COMMANDS["command_1"]["action"] = original


if __name__ == "__main__":
    unittest.main()
