#!/usr/bin/env python3
"""Lantern's LAN command server."""

import argparse
import hmac
import json
import os
import shutil
import socket
import subprocess
import threading
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer


def example_action(command_id):
    # Replace these examples with your own Python functions.
    print(f"Received {command_id}", flush=True)


def power_off():
    status = os.system('sudo poweroff')
    if status != 0:
        raise RuntimeError(f"sudo poweroff failed with status {status}")


_stats_lock = threading.Lock()


def announce_stats():
    if not _stats_lock.acquire(blocking=False):
        raise RuntimeError("Stats announcement is already in progress")
    try:
        now = datetime.now().astimezone()
        speak(now.strftime("Today is %A, %d %B %Y. The time is %H:%M."))
        path = "/media/usbstick"
        if not os.path.ismount(path):
            raise RuntimeError("USB disk is not mounted at /media/usbstick")
        try:
            usage = shutil.disk_usage(path)
        except OSError as exc:
            raise RuntimeError("Could not read USB disk usage") from exc
        available = usage.used + usage.free
        if available <= 0:
            raise RuntimeError("USB disk usage is unavailable")
        percent = (usage.used * 100 + available - 1) // available
        speak(f"USB disk usage is {percent} percent.")
    finally:
        _stats_lock.release()


def speak(message):
    try:
        subprocess.run(["espeak", message], check=True, timeout=30)
    except FileNotFoundError as exc:
        raise RuntimeError("eSpeak is not installed on the Pi") from exc
    except (OSError, subprocess.SubprocessError) as exc:
        raise RuntimeError("eSpeak failed or timed out on the Pi") from exc


COMMANDS = {
    f"command_{n}": (
        {"label": "Stats", "action": announce_stats} if n == 3 else
        {"label": "Power off", "action": power_off} if n == 4 else
        {"label": f"Command {n}", "action": lambda n=n: example_action(f"command_{n}")}
    )
    for n in range(3, 9)
}


class Camera:
    def __init__(self):
        self._lock = threading.Lock()

    def _command(self):
        try:
            result = subprocess.run(
                ["systemctl", "show", "motion", "--property=LoadState", "--property=ActiveState"],
                capture_output=True, text=True, timeout=5, check=True,
            )
        except (OSError, subprocess.SubprocessError) as exc:
            raise RuntimeError(f"Cannot query Motion: {exc}") from exc
        properties = dict(line.split("=", 1) for line in result.stdout.splitlines() if "=" in line)
        state = properties.get("ActiveState")
        if properties.get("LoadState") != "loaded" or state not in ("active", "inactive", "failed"):
            raise RuntimeError(f"Motion is unavailable or changing state: {properties}")
        on = state == "active"
        return {"id": "command_2", "label": "Camera Off" if on else "Camera On", "on": not on}

    def command(self):
        with self._lock:
            return self._command()

    def set(self, on):
        with self._lock:
            status = os.system('sudo systemctl restart motion' if on else 'sudo systemctl stop motion')
            if status != 0:
                raise RuntimeError(f"Motion command failed with status {status}")
            command = self._command()
            if command["on"] == on:
                raise RuntimeError("Motion did not reach the requested state")
            return command


class Relay:
    def __init__(self, device):
        self.device = device
        self._on = False
        self._lock = threading.Lock()

    def _command(self):
        if self._on is None:
            raise RuntimeError("Relay state is unknown; restart the server")
        return {"id": "command_1", "label": "Light Off" if self._on else "Light On", "on": not self._on}

    def command(self):
        with self._lock:
            return self._command()

    def set(self, on):
        with self._lock:
            self._command()
            try:
                self.device.on() if on else self.device.off()
            except Exception:
                self._on = None
                raise
            self._on = on
            return self._command()

    def close(self):
        try:
            self.device.off()
        finally:
            self.device.close()


class Server(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True

    def __init__(self, address, token, relay, camera):
        super().__init__(address, Handler)
        self.token = token.encode("utf-8")
        self.relay = relay
        self.camera = camera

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
        try:
            light = self.server.relay.command()
        except RuntimeError as exc:
            print(f"Cannot report relay state: {exc}", flush=True)
            self.respond(503, {"error": "Relay state unknown; restart the server"})
            return
        try:
            camera = self.server.camera.command()
        except RuntimeError as exc:
            print(f"Cannot report camera state: {exc}", flush=True)
            camera = {"id": "command_2", "label": "Camera unavailable", "available": False}
        self.respond(200, {"commands": [light, camera] + [{"id": key, "label": value["label"]} for key, value in COMMANDS.items()]})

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
        if not isinstance(command_id, str) or (command_id not in ("command_1", "command_2") and command_id not in COMMANDS):
            self.respond(400, {"error": "Unknown command"})
            return
        if command_id in ("command_1", "command_2") and not isinstance(payload.get("on"), bool):
            self.respond(400, {"error": "Command requires an on/off state"})
            return
        try:
            if command_id == "command_1":
                command = self.server.relay.set(payload["on"])
            elif command_id == "command_2":
                command = self.server.camera.set(payload["on"])
            else:
                COMMANDS[command_id]["action"]()
        except Exception as exc:
            print(f"Command {command_id} failed: {exc}", flush=True)
            message = str(exc) if command_id == "command_3" and isinstance(exc, RuntimeError) else "Command failed on the Pi"
            self.respond(500, {"error": message})
            return
        self.respond(200, {"ok": True, "command": command} if command_id in ("command_1", "command_2") else {"ok": True})


def main():
    parser = argparse.ArgumentParser(description="Run the Lantern LAN server")
    parser.add_argument("--host", default="0.0.0.0", help="Interface to bind (default: all)")
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument("--relay-polarity", choices=("active-low", "active-high"), required=True,
                        help="Relay input polarity; check the module documentation before setting this")
    args = parser.parse_args()
    token = os.environ.get("LANTERN_TOKEN", "")
    if not token or not token.isascii() or any(not 33 <= ord(c) <= 126 for c in token):
        parser.error("Set LANTERN_TOKEN to a nonempty ASCII token without whitespace")
    if not 1 <= args.port <= 65535:
        parser.error("Port must be between 1 and 65535")
    try:
        from gpiozero import OutputDevice
    except ImportError:
        parser.error("gpiozero is required on the Raspberry Pi; see README.md")
    relay = Relay(OutputDevice(17, active_high=args.relay_polarity == "active-high", initial_value=False))
    try:
        with Server((args.host, args.port), token, relay, Camera()) as server:
            print(f"Lantern listening on {args.host}:{args.port}; relay initially off", flush=True)
            try:
                server.serve_forever()
            except KeyboardInterrupt:
                print("\nStopping Lantern", flush=True)
    finally:
        relay.close()


if __name__ == "__main__":
    main()
