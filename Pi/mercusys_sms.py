#!/usr/bin/env python3
"""Read and manage SMS through a Mercusys MB115-4G web interface.

Requires Python 3 and the cryptography package. Run with --help for options.
"""

import argparse
import base64
import getpass
import hashlib
import hmac
import http.client
import http.cookiejar
import json
import re
import secrets
import ssl
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

try:
    from cryptography.hazmat.primitives import padding
    from cryptography.hazmat.primitives.asymmetric import ec
    from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes
except ImportError:
    sys.exit("Missing dependency: install python3-cryptography (or pip install cryptography).")


STACK = "0,0,0,0,0,0"
SMS_FIELDS = ["index", "from", "content", "receivedTime", "unread"]
MAILBOXES = {
    "inbox": ("LTE_SMS_RECVMSGBOX", "LTE_SMS_RECVMSGENTRY", SMS_FIELDS),
    "outbox": ("LTE_SMS_SENDMSGBOX", "LTE_SMS_SENDMSGENTRY", ["index", "to", "content", "sendTime"]),
    "drafts": ("LTE_SMS_DRAFTMSGBOX", "LTE_SMS_DRAFTMSGENTRY", ["index", "to", "content"]),
}
GSM = set(
    "@£$¥èéùìòÇ\nØø\rÅåΔ_ΦΓΛΩΠΨΣΘΞ\x1bÆæßÉ"
    " !\"#¤%&'()*+,-./0123456789:;<=>?¡"
    "ABCDEFGHIJKLMNOPQRSTUVWXYZÄÖÑÜ§¿"
    "abcdefghijklmnopqrstuvwxyzäöñüà"
)
GSM_EXT = set("^{}\\[~]|€")


class RouterError(Exception):
    pass


def display_entry(entry, mailbox):
    fields = MAILBOXES[mailbox][2]
    result = {"id": entry["id"]}
    for field in fields:
        value = entry.get(field, "")
        if field == "content":
            value = value.replace("\x12", "\n").replace("\x11", "\r")
        elif field == "unread":
            value = value == "1"
        result[field] = value
    return result


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        raise RouterError("Router sent an unexpected redirect; refusing to forward session data.")


def validate_message(number, message):
    if not re.fullmatch(r"\+?[0-9]+", number) or len(number) > 20:
        raise RouterError("Phone number must contain 1–20 characters: digits and an optional leading +.")
    if not message:
        raise RouterError("The SMS message is empty.")
    if any(ord(c) < 32 and c not in "\r\n" for c in message):
        raise RouterError("The message contains an unsupported control character.")
    if all(c in GSM or c in GSM_EXT for c in message):
        size = sum(2 if c in GSM_EXT else 1 for c in message)
        limit = 765
    else:
        size = len(message.encode("utf-16-le")) // 2
        limit = 335
    if size > limit:
        raise RouterError(f"Message exceeds the router's limit ({size} > {limit}).")


class Router:
    def __init__(self, base_url, username, password, context, timeout):
        self.base = base_url.rstrip("/")
        self.username = username
        self.password = password
        self.timeout = timeout
        self.context = context
        self.jar = http.cookiejar.CookieJar()
        self.http = urllib.request.build_opener(
            urllib.request.HTTPCookieProcessor(self.jar),
            urllib.request.HTTPSHandler(context=context),
            NoRedirect(),
        )
        self.authenticated = False
        self.cgi_connection = None
        self.key = "".join(secrets.choice("0123456789") for _ in range(16)).encode()
        self.iv = "".join(secrets.choice("0123456789") for _ in range(16)).encode()
        self.scheme = None

    def request(self, path, *, data=None, token=None):
        headers = {
            "User-Agent": "Mozilla/5.0",
            "Accept": "*/*",
            "Origin": self.base,
            "Referer": self.base + "/",
        }
        if token is not None:
            headers["TokenID"] = token
            headers["Content-Type"] = "text/plain"
        request = urllib.request.Request(self.base + path, data=data, headers=headers)
        try:
            with self.http.open(request, timeout=self.timeout) as response:
                return response.read()
        except urllib.error.HTTPError as exc:
            raise RouterError(f"{path.split('?')[0]} returned HTTP {exc.code}.") from exc
        except (urllib.error.URLError, TimeoutError, OSError, http.client.HTTPException) as exc:
            raise RouterError(f"Network error during {path.split('?')[0]}: {exc.reason if isinstance(exc, urllib.error.URLError) else exc}") from exc

    def json_request(self, path, *, data=None, token=None):
        try:
            value = json.loads(self.request(path, data=data, token=token))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise RouterError(f"Invalid JSON response from {path.split('?')[0]}.") from exc
        if not isinstance(value, dict) or value.get("ret") != 0:
            raise RouterError(f"{path.split('?')[0]} returned an error or an invalid response.")
        return value

    def read_parameters(self, *, post, token=None):
        response = self.json_request("/cgi/getParm", data=b"" if post else None, token=token)
        try:
            sequence = int(response["seq"])
            if "nn" in response and "ee" in response:
                scheme = "rsa"
                modulus = int(response["nn"], 16)
                exponent = int(response["ee"], 16)
                if modulus.bit_length() != 512 or exponent < 3:
                    raise ValueError("invalid RSA key")
                public_key = (modulus, exponent)
            elif "eccPubKey_X_HEX" in response and "eccPubKey_Y_HEX" in response:
                scheme = "ecc"
                x = int(response["eccPubKey_X_HEX"], 16)
                y = int(response["eccPubKey_Y_HEX"], 16)
                public_key = ec.EllipticCurvePublicNumbers(x, y, ec.SECP224R1()).public_key()
            else:
                raise ValueError("unrecognized key format")
        except (KeyError, TypeError, ValueError, OverflowError) as exc:
            raise RouterError("Invalid router encryption parameters.") from exc
        if sequence < 0:
            raise RouterError("Unsupported router encryption parameters.")
        if self.authenticated and self.scheme != scheme:
            raise RouterError("Router changed encryption protocol during login.")
        if not self.authenticated:
            self.scheme = scheme
            self.public_key = public_key
            credentials = (self.username + self.password).encode("utf-8")
            self.digest = (hashlib.sha256(credentials) if scheme == "ecc"
                           else hashlib.md5(credentials)).hexdigest()
        self.sequence = sequence

    def encrypt(self, text):
        padder = padding.PKCS7(128).padder()
        padded = padder.update(text.encode("utf-8")) + padder.finalize()
        encryptor = Cipher(algorithms.AES(self.key), modes.CBC(self.iv)).encryptor()
        return base64.b64encode(encryptor.update(padded) + encryptor.finalize()).decode("ascii")

    def decrypt(self, encoded):
        try:
            ciphertext = base64.b64decode(encoded.strip(), validate=True)
            decryptor = Cipher(algorithms.AES(self.key), modes.CBC(self.iv)).decryptor()
            padded = decryptor.update(ciphertext) + decryptor.finalize()
            unpadder = padding.PKCS7(128).unpadder()
            return (unpadder.update(padded) + unpadder.finalize()).decode("utf-8")
        except (ValueError, UnicodeDecodeError) as exc:
            raise RouterError("Unable to decrypt the router's response.") from exc

    def sign(self, data, plaintext, login=False):
        prefix = f"key={self.key.decode()}&iv={self.iv.decode()}&" if login else ""
        text = f"{prefix}h={self.digest}&s={self.sequence + len(data)}".encode("ascii")
        if self.scheme == "ecc":
            ephemeral = ec.generate_private_key(ec.SECP224R1())
            shared = ephemeral.exchange(ec.ECDH(), self.public_key)
            wrapping_key = hashlib.sha256(shared).digest()[:16]
            iv = secrets.token_bytes(16)
            padder = padding.PKCS7(128).padder()
            padded = padder.update(text) + padder.finalize()
            encryptor = Cipher(algorithms.AES(wrapping_key), modes.CBC(iv)).encryptor()
            ciphertext = encryptor.update(padded) + encryptor.finalize()
            point = ephemeral.public_key().public_numbers()
            tag = point.x.to_bytes(28, "big") + point.y.to_bytes(28, "big")
            mac = hmac.new(self.key, plaintext.encode("utf-8"), hashlib.sha256).hexdigest()
            return json.dumps({"iv": iv.hex(), "ct": ciphertext.hex(),
                               "tag": tag.hex(), "hmac": mac}, separators=(",", ":"))
        modulus, exponent = self.public_key
        parts = []
        for offset in range(0, len(text), 64):
            block = text[offset:offset + 64].ljust(64, b"\0")
            value = int.from_bytes(block, "big")
            if value >= modulus:
                raise RouterError("RSA input exceeds the router's modulus.")
            parts.append(f"{pow(value, exponent, modulus):0128x}")
        return "".join(parts)

    def login(self):
        busy = self.json_request("/cgi/getBusy", data=b"")
        if busy.get("isBusy") not in (0, 1) or busy.get("isLogined") not in (0, 1):
            raise RouterError("Router returned invalid management-session status.")
        if busy["isLogined"] != 0:
            raise RouterError("Another management session is active; log out there first.")
        if busy["isBusy"] != 0:
            print("Warning: router reports busy; SMS submission may fail.", file=sys.stderr)
        self.read_parameters(post=True)
        plaintext = self.username + "\n" + self.password
        data = self.encrypt(plaintext)
        query = urllib.parse.urlencode({
            "data": data, "sign": self.sign(data, plaintext, login=True), "Action": "1", "LoginStatus": "0"
        })
        self.json_request("/cgi/login?" + query, data=b"")
        self.authenticated = True
        page = self.request("/").decode("utf-8", errors="replace")
        match = re.search(r"""var\s+token\s*=\s*["']([^"']+)["']""", page)
        if not match:
            raise RouterError("Login did not return the expected page token.")
        self.token = match.group(1)
        self.read_parameters(post=False, token=self.token)

    def logout(self):
        if self.cgi_connection is not None:
            self.cgi_connection.close()
            self.cgi_connection = None
        self.request("/cgi/logout", token=getattr(self, "token", None))
        self.authenticated = False

    def cgi_request(self, data):
        url = urllib.parse.urlsplit(self.base)
        if self.cgi_connection is None:
            if url.scheme == "https":
                self.cgi_connection = http.client.HTTPSConnection(
                    url.hostname, url.port, timeout=self.timeout, context=self.context
                )
            else:
                self.cgi_connection = http.client.HTTPConnection(
                    url.hostname, url.port, timeout=self.timeout
                )
        headers = {
            "User-Agent": "Mozilla/5.0",
            "Accept": "*/*",
            "Origin": self.base,
            "Referer": self.base + "/",
            "Content-Type": "text/plain",
            "TokenID": self.token,
            "Connection": "keep-alive",
        }
        cookie_request = urllib.request.Request(self.base + "/cgi_gdpr")
        self.jar.add_cookie_header(cookie_request)
        cookie = cookie_request.get_header("Cookie")
        if cookie:
            headers["Cookie"] = cookie
        try:
            self.cgi_connection.request("POST", "/cgi_gdpr", body=data, headers=headers)
            response = self.cgi_connection.getresponse()
            content = response.read()
            self.jar.extract_cookies(response, cookie_request)
        except (OSError, http.client.HTTPException) as exc:
            self.cgi_connection.close()
            self.cgi_connection = None
            raise RouterError(f"Network error during /cgi_gdpr: {exc}") from exc
        if response.status != 200:
            raise RouterError(f"/cgi_gdpr returned HTTP {response.status}.")
        return content

    def action(self, kind, attributes):
        return self.object_action(kind, "LTE_SMS_SENDNEWMSG", attributes)

    def object_action(self, kind, oid, attributes=None, stack=STACK, pstack=STACK):
        if kind not in (1, 2, 4, 5):
            raise RouterError(f"Unsupported router action type: {kind}.")
        if not re.fullmatch(r"[A-Za-z0-9_]+", oid):
            raise RouterError("Invalid router object identifier.")
        if not re.fullmatch(r"[0-9,]+", stack) or not re.fullmatch(r"[0-9,]+", pstack):
            raise RouterError("Invalid router stack identifier.")
        attributes = attributes or []
        for attribute in attributes:
            name, separator, value = attribute.partition("=")
            if not re.fullmatch(r"[A-Za-z][A-Za-z0-9]*", name):
                raise RouterError("Invalid router action attribute.")
            if separator:
                if "\r" in value or "\n" in value:
                    raise RouterError("Invalid router action attribute.")
            elif kind not in (1, 5):
                raise RouterError("Invalid router action attribute.")
        body = f"{kind}\r\n[{oid}#{stack}#{pstack}]0,{len(attributes)}\r\n"
        body += "".join(attribute + "\r\n" for attribute in attributes)
        if getattr(self, "debug", False):
            fields = []
            for attribute in attributes:
                name, separator, value = attribute.partition("=")
                fields.append(f"{name}={value}" if separator and name == "PageNumber" else name)
            print(
                f"DEBUG request action={kind} oid={oid} "
                f"stack={'<entry>' if stack != STACK else '<default>'} fields={fields}",
                file=sys.stderr,
                flush=True,
            )
        data = self.encrypt(body)
        encrypted = f"sign={self.sign(data, body)}\r\ndata={data}\r\n".encode("ascii")
        result = self.decrypt(self.cgi_request(encrypted))
        if getattr(self, "debug", False):
            header_shapes = []
            field_names = set()
            result_codes = []
            for line in result.splitlines():
                if line.startswith("[") and "]" in line:
                    marker = line[1:line.index("]")]
                    if marker == "error":
                        match = re.match(r"\[error\](-?\d+)", line)
                        if match:
                            result_codes.append(match.group(1))
                    else:
                        parts = marker.split("#")
                        shape = []
                        for part in parts:
                            if part == oid:
                                shape.append("oid")
                            elif re.fullmatch(r"[0-9,]+", part):
                                shape.append("numeric-stack")
                            else:
                                shape.append("other")
                        header_shapes.append(shape)
                elif line.startswith("$.ret="):
                    match = re.match(r"\$\.ret=(-?\d+)", line)
                    if match:
                        result_codes.append(match.group(1))
                elif "=" in line:
                    field_names.add(line.split("=", 1)[0])
            print(
                f"DEBUG response action={kind} oid={oid} "
                f"object_count={len(header_shapes)} header_shapes={header_shapes} "
                f"fields={sorted(field_names)} result_codes={result_codes}",
                file=sys.stderr,
                flush=True,
            )
        matches = re.findall(r"(?m)^(?:\[error\](-?\d+)|\s*\$\.ret=(-?\d+);?)\s*$", result)
        errors = [first or second for first, second in matches]
        if not errors:
            raise RouterError("Router action response lacks an explicit result code.")
        if any(int(code) != 0 for code in errors):
            raise RouterError(f"Router action failed with error code {', '.join(errors)}.")
        return result

    @staticmethod
    def parse_entries(response, oid):
        entries = []
        current = None
        for line in response.splitlines():
            if line.startswith("[") and "]" in line:
                marker, separator, slot = line[1:].partition("]")
                if not separator or not slot.strip().split(",", 1)[0].isdigit():
                    current = None
                    continue
                fields = marker.split("#")
                if len(fields) == 1 and re.fullmatch(r"[0-9,]+", fields[0]):
                    current = {"id": fields[0], "__pstack": STACK}
                elif len(fields) == 3 and fields[0] == oid:
                    current = {"id": fields[1], "__pstack": fields[2]}
                else:
                    current = None
                    continue
                entries.append(current)
            elif current is not None and "=" in line:
                name, value = line.split("=", 1)
                if re.fullmatch(r"[A-Za-z][A-Za-z0-9]*", name):
                    current[name] = value
        return entries

    def list_box(self, mailbox):
        entries = []
        seen_ids = set()
        box_oid, oid, fields = MAILBOXES[mailbox]
        if mailbox != "inbox":
            self.object_action(2, box_oid, ["PageNumber=0"])
            self.object_action(1, box_oid, ["totalNumber"])
        for page in range(1, 101):
            self.object_action(2, box_oid, [f"PageNumber={page}"])
            response = self.object_action(5, oid, fields)
            page_entries = self.parse_entries(response, oid)
            if not page_entries:
                return entries
            page_ids = [entry["id"] for entry in page_entries]
            if any(not identifier for identifier in page_ids):
                raise RouterError("Router returned an SMS without a stack ID.")
            if len(set(page_ids)) != len(page_ids) or any(
                identifier in seen_ids for identifier in page_ids
            ):
                raise RouterError(
                    "Router repeated an SMS page; results may be incomplete. "
                    f"Provide the {mailbox} pagination trace before using delete."
                )
            seen_ids.update(page_ids)
            for entry in page_entries:
                entry["__page"] = page
            entries.extend(page_entries)
        raise RouterError(f"{mailbox} exceeds the 100-page safety limit; results may be incomplete.")

    def list_received(self):
        return self.list_box("inbox")

    def get_box_entry(self, mailbox, identifier):
        if not re.fullmatch(r"[0-9,]+", identifier):
            raise RouterError("SMS ID must be the opaque numeric stack ID returned by `list`.")
        matches = [record for record in self.list_box(mailbox) if record["id"] == identifier]
        if len(matches) != 1:
            raise RouterError(f"Router returned {len(matches)} SMS records for ID {identifier!r}.")
        return matches[0]

    def get_received(self, identifier):
        return display_entry(self.get_box_entry("inbox", identifier), "inbox")

    def delete_box_entry(self, mailbox, identifier, expected=None):
        if not re.fullmatch(r"[0-9,]+", identifier):
            raise RouterError("SMS ID must be the opaque numeric stack ID returned by `list`.")
        box_oid, entry_oid, fields = MAILBOXES[mailbox]
        if mailbox == "inbox":
            self.object_action(2, box_oid, ["PageNumber=0"])
            self.object_action(1, box_oid, ["totalNumber"])
        target = self.get_box_entry(mailbox, identifier)
        if expected is not None and any(target.get(field) != expected.get(field) for field in fields):
            raise RouterError(f"{mailbox} changed; original message was not deleted.")
        self.object_action(2, box_oid, [f"PageNumber={target['__page']}"])
        response = self.object_action(5, entry_oid, fields)
        current = [record for record in self.parse_entries(response, entry_oid)
                   if record["id"] == identifier]
        if len(current) != 1 or any(current[0].get(field) != target.get(field) for field in fields):
            raise RouterError(f"{mailbox} changed while preparing deletion; nothing was deleted. List again.")
        self.object_action(4, entry_oid, [], stack=identifier)

    def delete_received(self, identifier):
        self.delete_box_entry("inbox", identifier)

    def save_draft(self, number, message):
        validate_message(number, message)
        encoded = message.replace("\n", "\x12").replace("\r", "\x11")
        self.action(2, ["index=2", "to=" + number, "textContent=" + encoded])

    def get_settings(self):
        response = self.object_action(1, "LTE_SMS_CONFIG", ["messageCenter", "messageCenterNumber"])
        values = {}
        for line in response.splitlines():
            if "=" in line and not line.startswith("$"):
                name, value = line.split("=", 1)
                if name in ("messageCenter", "messageCenterNumber"):
                    if name in values:
                        raise RouterError("Router returned duplicate SMS settings.")
                    values[name] = value
        if values.get("messageCenter") not in ("0", "1") or "messageCenterNumber" not in values:
            raise RouterError("Router returned incomplete or invalid SMS settings.")
        return values

    def set_settings(self, enabled, number):
        current = self.get_settings()
        if enabled:
            if current["messageCenterNumber"] == "CDMANOCENT":
                raise RouterError("Router reports that this modem does not support a message center.")
            if not re.fullmatch(r"\+?[0-9]+", number) or len(number) >= 20:
                raise RouterError("Message Center Number must contain 1–19 characters: digits and an optional leading +.")
        self.object_action(2, "LTE_SMS_CONFIG", [
            f"messageCenter={int(enabled)}", "messageCenterNumber=" + (number if enabled else "")
        ])

    def send(self, number, message, poll_seconds):
        encoded = message.replace("\n", "\x12").replace("\r", "\x11")
        self.action(2, ["index=1", "to=" + number, "textContent=" + encoded])
        deadline = time.monotonic() + poll_seconds
        while True:
            response = self.action(1, ["sendResult"])
            match = re.search(r"(?m)^sendResult=(\d+)\s*$", response)
            if not match:
                raise RouterError("SMS was submitted, but the router returned no send status. Do not retry blindly.")
            status = int(match.group(1))
            if status == 1:
                return
            if status == 2:
                raise RouterError("SMS was submitted but the router reports busy. Check its outbox before retrying.")
            if status != 3:
                raise RouterError(f"SMS was submitted but the router reports failure (status {status}).")
            if time.monotonic() >= deadline:
                raise RouterError("SMS was submitted, but status is still pending. Check the outbox before retrying.")
            time.sleep(0.5)


def add_common_arguments(parser):
    parser.add_argument("--router", default="http://mwlogin.net", help="router origin (default: %(default)s)")
    parser.add_argument("--username", default="admin", help="local management username (default: %(default)s)")
    parser.add_argument("--password-file", help="file containing the local router password; omit to prompt")
    parser.add_argument("--ca-file", help="CA certificate to verify the router's HTTPS certificate")
    parser.add_argument("--insecure", action="store_true", help="disable TLS certificate verification (trusted LAN only)")
    parser.add_argument("--timeout", type=float, default=15, help="network timeout per request in seconds")
    parser.add_argument("--debug", action="store_true", help="log redacted router action details to stderr")


def add_message_arguments(parser, required=False):
    group = parser.add_mutually_exclusive_group(required=required)
    group.add_argument("--message", help="message text (visible in process arguments)")
    group.add_argument("--message-file", help="UTF-8 message file, or - to read standard input")


def read_message_argument(args):
    if args.message is not None:
        return args.message
    if args.message_file == "-":
        return sys.stdin.read()
    if args.message_file is not None:
        return Path(args.message_file).read_text(encoding="utf-8")
    return None


def confirm(prompt):
    if not sys.stdin.isatty():
        raise RouterError("This operation requires terminal confirmation; use --yes to confirm explicitly.")
    return input(prompt + " [y/N] ").strip().lower() in ("y", "yes")


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    commands = {"send", "list", "get", "delete", "outbox", "drafts", "settings"}
    # Keep the original `NUMBER --message ...` syntax working.
    if argv and argv[0] not in commands and argv[0] not in ("-h", "--help"):
        argv.insert(0, "send")

    parser = argparse.ArgumentParser(description=__doc__)
    subparsers = parser.add_subparsers(dest="command", required=True)

    send_parser = subparsers.add_parser("send", help="send an SMS")
    add_common_arguments(send_parser)
    send_parser.add_argument("number", help="destination number, e.g. +46700000000")
    add_message_arguments(send_parser, required=True)
    send_parser.add_argument("--poll-seconds", type=float, default=30, help="maximum time to poll SMS status")

    list_parser = subparsers.add_parser("list", help="list received SMS messages as JSON")
    add_common_arguments(list_parser)

    get_parser = subparsers.add_parser("get", help="read one received SMS by ID")
    add_common_arguments(get_parser)
    get_parser.add_argument("id", help="opaque stack ID returned by `list`")

    delete_parser = subparsers.add_parser("delete", help="delete one received SMS by ID")
    add_common_arguments(delete_parser)
    delete_parser.add_argument("id", help="opaque stack ID returned by `list`")
    delete_parser.add_argument("--yes", action="store_true", help="skip the interactive delete confirmation")

    for mailbox in ("outbox", "drafts"):
        box_parser = subparsers.add_parser(mailbox, help=f"manage {mailbox} messages")
        box_commands = box_parser.add_subparsers(dest="box_command", required=True)
        for verb in ("list", "get", "delete"):
            command = box_commands.add_parser(verb)
            add_common_arguments(command)
            if verb != "list":
                command.add_argument("id", help="opaque stack ID from this mailbox's list")
            if verb == "delete":
                command.add_argument("--yes", action="store_true", help="confirm deletion")
        if mailbox == "outbox":
            forward = box_commands.add_parser("forward", help="send an outbox message to a destination")
            add_common_arguments(forward)
            forward.add_argument("id")
            forward.add_argument("--to", required=True, help="destination number")
            add_message_arguments(forward)
            forward.add_argument("--poll-seconds", type=float, default=30)
        else:
            create = box_commands.add_parser("create", help="save a new draft")
            add_common_arguments(create)
            create.add_argument("number", help="destination number")
            add_message_arguments(create, required=True)
            for verb in ("edit", "send"):
                command = box_commands.add_parser(verb)
                add_common_arguments(command)
                command.add_argument("id")
                command.add_argument("--to", help="replace the destination number")
                add_message_arguments(command)
                if verb == "send":
                    command.add_argument("--poll-seconds", type=float, default=30)

    settings_parser = subparsers.add_parser("settings", help="view or change SMS settings")
    settings_commands = settings_parser.add_subparsers(dest="settings_command", required=True)
    settings_get = settings_commands.add_parser("get")
    add_common_arguments(settings_get)
    settings_set = settings_commands.add_parser("set")
    add_common_arguments(settings_set)
    settings_set.add_argument("--center", choices=("on", "off"), required=True)
    settings_set.add_argument("--number", help="Message Center Number, required when on")
    settings_set.add_argument("--yes", action="store_true", help="confirm the settings change")

    args = parser.parse_args(argv)
    try:
        url = urllib.parse.urlsplit(args.router)
        if url.scheme not in ("http", "https") or not url.hostname or url.username or url.password or url.path not in ("", "/") or url.query or url.fragment:
            raise RouterError("--router must be an HTTP(S) origin without a path or credentials.")
        if args.timeout <= 0 or (hasattr(args, "poll_seconds") and args.poll_seconds <= 0):
            raise RouterError("Timeout values must be positive.")
        if args.ca_file and args.insecure:
            raise RouterError("Choose either --ca-file or --insecure, not both.")
        message = read_message_argument(args) if hasattr(args, "message") else None
        if args.command == "send" or (args.command == "drafts" and args.box_command == "create"):
            validate_message(args.number, message)
        if args.command == "drafts" and args.box_command == "edit" and args.to is None and message is None:
            raise RouterError("Draft edit requires --to, --message, or --message-file.")
        if args.command == "settings" and args.settings_command == "set":
            if (args.center == "on") != (args.number is not None):
                raise RouterError("--number is required with --center on and must be omitted with --center off.")
        is_delete = args.command == "delete" or (
            args.command in ("outbox", "drafts") and args.box_command == "delete"
        )
        if is_delete and not args.yes:
            if not confirm(f"Delete SMS {args.id!r}?"):
                print("Delete cancelled.")
                return 0
        if args.command == "settings" and args.settings_command == "set" and not args.yes:
            if not confirm(f"Change Message Center setting to {args.center}?"):
                print("Settings change cancelled.")
                return 0
        if args.password_file:
            password = Path(args.password_file).read_text(encoding="utf-8").removesuffix("\n").removesuffix("\r")
        else:
            if not sys.stdin.isatty():
                raise RouterError("For unattended use, provide --password-file.")
            password = getpass.getpass("Router password: ")
        if not password:
            raise RouterError("Router password is empty.")
        context = ssl.create_default_context(cafile=args.ca_file)
        if args.insecure:
            context.check_hostname = False
            context.verify_mode = ssl.CERT_NONE
            print("Warning: TLS certificate verification is disabled.", file=sys.stderr)
        if url.scheme == "http":
            print("Warning: HTTP does not protect the router session on the network.", file=sys.stderr)
        router = Router(args.router, args.username, password, context, args.timeout)
        router.debug = args.debug
        try:
            router.login()
            if args.command == "send":
                try:
                    router.send(args.number, message, args.poll_seconds)
                except RouterError as exc:
                    raise RouterError(f"{exc} The SMS may have been submitted; check the router before retrying.") from exc
            elif args.command == "list":
                entries = router.list_received()
                messages = [display_entry(entry, "inbox") for entry in entries]
                print(json.dumps({"count": len(messages), "messages": messages}, ensure_ascii=False, indent=2))
            elif args.command == "get":
                print(json.dumps(router.get_received(args.id), ensure_ascii=False, indent=2))
            elif args.command == "delete":
                router.delete_received(args.id)
                print(json.dumps({"deleted": True, "id": args.id}, ensure_ascii=False))
            elif args.command == "settings":
                if args.settings_command == "get":
                    print(json.dumps(router.get_settings(), ensure_ascii=False, indent=2))
                else:
                    router.set_settings(args.center == "on", args.number)
                    print("Router accepted the SMS settings change; verify it in the web interface.")
            elif args.box_command == "list":
                entries = router.list_box(args.command)
                messages = [display_entry(entry, args.command) for entry in entries]
                print(json.dumps({"count": len(messages), "messages": messages}, ensure_ascii=False, indent=2))
            elif args.box_command == "get":
                record = router.get_box_entry(args.command, args.id)
                print(json.dumps(display_entry(record, args.command), ensure_ascii=False, indent=2))
            elif args.box_command == "delete":
                router.delete_box_entry(args.command, args.id)
                print(json.dumps({"deleted": True, "id": args.id}, ensure_ascii=False))
            elif args.command == "drafts" and args.box_command == "create":
                try:
                    router.save_draft(args.number, message)
                except RouterError as exc:
                    raise RouterError(f"{exc} The draft may have been saved; check Drafts before retrying.") from exc
                print("Router accepted the draft; verify it in Drafts.")
            else:
                record = router.get_box_entry(args.command, args.id)
                shown = display_entry(record, args.command)
                number = args.to if args.to is not None else shown["to"]
                text = message if message is not None else shown["content"]
                validate_message(number, text)
                if args.command == "drafts" and args.box_command == "edit":
                    if number == shown["to"] and text == shown["content"]:
                        print("Draft unchanged.")
                    else:
                        try:
                            router.save_draft(number, text)
                        except RouterError as exc:
                            raise RouterError(f"{exc} A replacement draft may have been saved; check Drafts before retrying.") from exc
                        try:
                            router.delete_box_entry("drafts", args.id, expected=record)
                        except RouterError as exc:
                            raise RouterError(f"{exc} Replacement draft was saved; original deletion is unconfirmed. Check Drafts before retrying.") from exc
                        print("Router accepted the replacement draft and deletion of the original; verify Drafts.")
                else:
                    try:
                        router.send(number, text, args.poll_seconds)
                    except RouterError as exc:
                        raise RouterError(f"{exc} The SMS may have been submitted; check the outbox before retrying. Any original draft was not deleted by the client.") from exc
                    if args.command == "drafts":
                        try:
                            router.delete_box_entry("drafts", args.id, expected=record)
                        except RouterError as exc:
                            raise RouterError(f"{exc} The router reported the SMS sent; draft deletion is unconfirmed. Check Drafts and the outbox before retrying.") from exc
                    print("Router reports that the SMS was sent; recipient delivery is not confirmed.")
        finally:
            if router.authenticated:
                try:
                    router.logout()
                except RouterError as exc:
                    print(f"Warning: logout failed: {exc}", file=sys.stderr)
        if args.command == "send":
            print("Router reports that the SMS was sent; recipient delivery is not confirmed.")
    except (RouterError, OSError, UnicodeError, ssl.SSLError) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
