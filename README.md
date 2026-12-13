# Lantern

A small, offline iPhone-to-Raspberry Pi command panel. The iOS app (Objective-C, iOS 15 or later) talks directly to a Python 3.9+ server over the local Wi-Fi network. No cloud account, third-party packages, or Internet connection is required during operation.

## What the buttons do

The eight initial commands **only print a message on the Pi**. The intended real-world actions were not specified, so edit `Pi/lantern.py` to replace the example handlers with your own Python functions. Each command has a stable ID, a label, and an `action` callable. For example:

```python
def turn_light_on():
    print("Replace this with your device-specific code")

COMMANDS = {
    "light_on": {"label": "Turn light on", "action": turn_light_on},
    "status": {"label": "Check status", "action": check_status},
}
```

Define `check_status` before using this example. Add or remove entries to change the buttons; the app obtains labels and IDs from the Pi when it connects or when you tap Refresh. Handlers run on request threads; synchronize any shared hardware or state as needed. A successful response means the Python function returned without an exception; it does not independently verify physical effects.

## Start the Pi

1. Copy the `Pi` directory to the Raspberry Pi. Connect it and the iPhone to the same Wi-Fi network. Find the Pi's private IPv4 address, for example using `hostname -I`; use the address for the Wi-Fi interface.
2. Choose a long random token containing only printable ASCII characters without spaces. Generate one locally, for example `python3 -c 'import secrets; print(secrets.token_hex(32))'`. Save it securely.
3. In a terminal, set the token and start the server:

   ```sh
   export LANTERN_TOKEN='replace-with-your-token'
   python3 lantern.py
   ```

   Run these commands from the `Pi` directory. The default port is 8765; `python3 lantern.py --port 8766` changes it. Ctrl-C stops the server. To use it after a reboot, arrange for your own service manager to start it with the token in a protected environment file.

## Install and use the app

1. Open `iOS/Lantern.xcodeproj` in Xcode. In the Lantern target's **Signing & Capabilities**, select your development team and, if needed, change the bundle identifier to a unique one.
2. Connect an iPhone, select it as the run destination, and build and run. Follow any device trust/developer-mode prompts.
3. On the iPhone, tap **Setup**, enter the Pi's private IPv4 address (or a working `.local` hostname), port and the same token, then save. Allow Local Network access when iOS asks. The app stores the token in the device Keychain.
4. The eight default buttons are visible before connection but disabled. Once the app connects, the Pi's actual command list replaces them and becomes available. Tap a command; the status shows completion or an error. Refresh reloads the button list. If the connection fails, the last list fetched in this app session remains visible but disabled.

The Pi needs a stable address; configure a DHCP reservation if possible. If connection fails, check Wi-Fi, address, port, token, Local Network permission in iOS Settings, and the Pi's firewall. Some routers isolate Wi-Fi clients; disable client isolation on a trusted network.

## Security and operation

The protocol uses HTTP on the LAN, **not encrypted TLS**. The token and commands are visible to anyone able to observe LAN traffic, and a malicious LAN device could impersonate the Pi. Use only a trusted, isolated network; do not expose or forward the port to the Internet, and do not use it for safety-critical actions. Keep the token secret. A token limits accidental or unauthorized requests but does not protect against a network observer.

The server listens on all interfaces by default; `--host` can restrict it to the Pi's Wi-Fi IP. It does not execute arbitrary shell commands received over the network: only IDs in `COMMANDS` are dispatched. Commands may run concurrently if multiple clients send requests. A network timeout does **not** prove a command did not run; avoid retrying non-idempotent actions blindly.

The app only accepts RFC 1918 private IPv4, IPv4 link-local, or `.local` names, and never needs a public Internet endpoint. The token is sent in the `Authorization: Bearer ...` header. `GET /commands` returns `{"commands":[{"id":"...","label":"..."}]}` and `POST /command` accepts `{"id":"..."}` and returns `{"ok":true}` on success. Errors have an `error` string and a non-2xx status.

## Server tests

From `Pi`, run `python3 -m unittest -v`. The tests use loopback and do not require hardware or network access.
