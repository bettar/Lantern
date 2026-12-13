#!/usr/bin/env python3
"""Lantern's dependency-free LAN command server."""

import argparse
import hmac
import json
import os
import socket
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer


def example_action(command_id):
    # Replace these examples with your own Python functions.
    print(f"Received {command_id}", flush=True)


COMMANDS = {
    f"command_{n}": {"label": f"Command {n}", "action": lambda n=n: example_action(f"command_{n}")}
    for n in range(1, 9)
}


class Server(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True

    def __init__(self, address, token):
        super().__init__(address, Handler)
        self.token = token.encode("utf-8")

    def get_request(self):
        connection, address = super().get_request()
        connection.settimeout(10)
        return connection, address


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def respond(self, status, data):
        body = json.dumps(data, ensure_ascii=True).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("Connection", "close")
        self.end_headers()
        self.wfile.write(body)
        self.close_connection = True

    def authenticated(self):
        header = self.headers.get("Authorization", "")
        try:
            provided = header.removeprefix("Bearer ").encode("utf-8")
        except UnicodeError:
            provided = b""
        if not header.startswith("Bearer ") or not hmac.compare_digest(provided, self.server.token):
            self.respond(401, {"error": "Unauthorized"})
            return False
        return True

    def do_GET(self):
        if not self.authenticated():
            return
        if self.path != "/commands":
            self.respond(404, {"error": "Not found"})
            return
        self.respond(200, {"commands": [{"id": key, "label": value["label"]} for key, value in COMMANDS.items()]})

    def do_POST(self):
        if not self.authenticated():
            return
        if self.path != "/command":
            self.respond(404, {"error": "Not found"})
            return
        if self.headers.get("Transfer-Encoding"):
            self.respond(400, {"error": "Transfer encoding is not supported"})
            return
        try:
            length = int(self.headers.get("Content-Length", ""))
        except ValueError:
            self.respond(400, {"error": "Invalid content length"})
            return
        if not 0 < length <= 4096:
            self.respond(400, {"error": "Invalid content length"})
            return
        try:
            payload = json.loads(self.rfile.read(length))
        except (ValueError, UnicodeDecodeError, socket.timeout):
            self.respond(400, {"error": "Invalid JSON"})
            return
        command_id = payload.get("id") if isinstance(payload, dict) else None
        if not isinstance(command_id, str) or command_id not in COMMANDS:
            self.respond(400, {"error": "Unknown command"})
            return
        try:
            COMMANDS[command_id]["action"]()
        except Exception as exc:
            print(f"Command {command_id} failed: {exc}", flush=True)
            self.respond(500, {"error": "Command failed on the Pi"})
            return
        self.respond(200, {"ok": True})


def main():
    parser = argparse.ArgumentParser(description="Run the Lantern LAN server")
    parser.add_argument("--host", default="0.0.0.0", help="Interface to bind (default: all)")
    parser.add_argument("--port", type=int, default=8765)
    args = parser.parse_args()
    token = os.environ.get("LANTERN_TOKEN", "")
    if not token or not token.isascii() or any(not 33 <= ord(c) <= 126 for c in token):
        parser.error("Set LANTERN_TOKEN to a nonempty ASCII token without whitespace")
    if not 1 <= args.port <= 65535:
        parser.error("Port must be between 1 and 65535")
    with Server((args.host, args.port), token) as server:
        print(f"Lantern listening on {args.host}:{args.port}", flush=True)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            print("\nStopping Lantern", flush=True)


if __name__ == "__main__":
    main()
