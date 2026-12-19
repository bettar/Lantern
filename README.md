# Lantern

A small, offline iPhone-to-Raspberry Pi command panel. The iOS app (Objective-C, iOS 15 or later) talks directly to a Python 3.9+ server over the local Wi-Fi network. The Pi needs the `gpiozero` package and a working GPIO backend; no Internet connection is required during operation.

{This repository also includes a Python script to send and manage SMS through a WiFi router + SIM, from any device on the LAN to any real phone number anywhere on earth. An application could be to receive an SMS (wherever you are) when the main door of the holiday house is opened. Note that SMS}

## What the buttons do

The first button controls a relay on **BCM GPIO 17** (physical header pin 11). Its label shows the next action: **Light On** when the Pi last set the relay off, and **Light Off** when it last set it on. The Pi starts with the relay commanded off. Labels reflect the last successfully commanded GPIO state, not a sensor measurement of the actual relay or light. If another client changes the light, tap Refresh to update the display.

The second button controls the Pi's `motion` systemd service. **Camera On** runs `sudo systemctl restart motion`; **Camera Off** runs `sudo systemctl stop motion`. The label shows the next action based on the service's reported state, not whether the camera is actually recording. Install and configure Motion on the Pi, and allow the server account to run these two commands through sudo without an interactive password. If the service is missing, changing state, or its status cannot be queried, the camera button is unavailable; check Motion and tap Refresh. External service changes appear after Refresh.

The third button, **Stats**, uses `espeak` twice on the Pi: first for its local date and time, then for disk usage at `/media/usbstick`. Install `espeak`, configure a working audio output for the server account, and mount the USB disk there. The spoken date and time depend on the Pi's clock and timezone; an offline Pi may need a real-time clock or manual time setting. Usage is rounded up to a whole percent of used space divided by used plus space available to ordinary users, like `df`. If the disk is not mounted, the date and time are still spoken, but the app reports an error instead of announcing the root filesystem's usage. Only one Stats announcement can run at a time.

The fourth button, **Power off**, asks for confirmation and then runs `sudo poweroff` on the Pi. The server account must be permitted to run that command through sudo without an interactive password; configure only the required privilege using the Pi's sudo policy. Otherwise the command can fail or wait for a password. Shutdown can interrupt the connection before a reply arrives; a timeout does not establish whether the Pi powered off.

Commands 5–8 only print a message on the Pi. Edit the `COMMANDS` dictionary in `Pi/lantern.py` to replace these example handlers with your own Python functions. Each command has a stable ID, a label, and an `action` callable. For example:

```python
def turn_light_on():
    print("Replace this with your device-specific code")

COMMANDS = {
    "command_5": {"label": "Example action", "action": turn_light_on},
}
```

Add or remove entries to change the other buttons; commands 1–4 are used by the relay, Motion, Stats and power off. The app obtains labels and IDs from the Pi when it connects or when you tap Refresh. Handlers run on request threads; synchronize any shared hardware or state as needed. A successful response means the Python function returned without an exception; it does not independently verify physical effects.

## Relay precautions

The relay module's input polarity is **not yet known**. Check its documentation before choosing `active-low` or `active-high`; the script refuses to start without an explicit choice. Do not guess: the wrong setting can energize the relay instead of turning it off. Use a relay module and driver compatible with the Pi's 3.3 V GPIO; never connect a bare relay coil or mains voltage directly to a GPIO pin. Have a qualified electrician handle any mains wiring.

The off command applies only after the script successfully configures the GPIO. Boot, power loss, crashes and pin release can leave the GPIO floating or in another state; use suitable hardware fail-safe circuitry if the load could be hazardous. On normal shutdown the script attempts to turn the relay off before releasing the pin, but cannot guarantee its physical state afterward. Do not use this software for safety-critical control.

## Start the Pi

1. Copy the `Pi` directory to the Raspberry Pi. Connect it and the iPhone to the same Wi-Fi network. Find the Pi's private IPv4 address, for example using `hostname -I`; use the address for the Wi-Fi interface. Raspberry Pi OS needs `gpiozero` and a compatible GPIO backend (such as `lgpio` on recent Raspberry Pi OS); install the appropriate OS packages if missing. Installation may require Internet or an offline package source.
2. Choose a long random token containing only printable ASCII characters without spaces. Generate one locally, for example `python3 -c 'import secrets; print(secrets.token_hex(32))'`. Save it securely.
3. In a terminal, set the token and start the server:

   ```sh
   export LANTERN_TOKEN='replace-with-your-token'
   python3 lantern.py --relay-polarity YOUR_RELAY_POLARITY
   ```

   Run these commands from the `Pi` directory. Replace `YOUR_RELAY_POLARITY` with `active-low` or `active-high` once you know which matches your relay. The default port is 8765; add `--port 8766` to change it. Ctrl-C stops the server. To use it after a reboot, arrange for your own service manager to start it with the token in a protected environment file.

## Install and use the app

1. Open `iOS/Lantern.xcodeproj` in Xcode. In the Lantern target's **Signing & Capabilities**, select your development team and, if needed, change the bundle identifier to a unique one.
2. Connect an iPhone, select it as the run destination, and build and run. Follow any device trust/developer-mode prompts.
3. On the iPhone, tap **Setup**, enter the Pi's private IPv4 address (or a working `.local` hostname), port and the same token, then save. Allow Local Network access when iOS asks. The app stores the token in the device Keychain.
4. The eight default buttons are visible before connection but disabled. Once the app connects, the Pi's actual command list replaces them and becomes available. Tap a command; the status shows completion or an error. Refresh reloads the button list. If the connection fails, the last list fetched in this app session remains visible but disabled.

The Pi needs a stable address; configure a DHCP reservation if possible. If connection fails, check Wi-Fi, address, port, token, Local Network permission in iOS Settings, and the Pi's firewall. Some routers isolate Wi-Fi clients; disable client isolation on a trusted network.

## Security and operation

The protocol uses HTTP on the LAN, **not encrypted TLS**. The token and commands are visible to anyone able to observe LAN traffic, and a malicious LAN device could impersonate the Pi. Use only a trusted, isolated network; do not expose or forward the port to the Internet, and do not use it for safety-critical actions. Keep the token secret. A token limits accidental or unauthorized requests but does not protect against a network observer.

The server listens on all interfaces by default; `--host` can restrict it to the Pi's Wi-Fi IP. It does not execute arbitrary shell commands received over the network: only the relay, camera and IDs in `COMMANDS` are dispatched. Commands may run concurrently if multiple clients send requests; relay operations and camera operations are each serialized. A network timeout does **not** prove a command did not run: the app disables the buttons after an error until Refresh. Light and camera requests specify the desired state rather than blindly toggling it.

The app only accepts RFC 1918 private IPv4, IPv4 link-local, or `.local` names, and never needs a public Internet endpoint. The token is sent in the `Authorization: Bearer ...` header. `GET /commands` returns `{"commands":[{"id":"...","label":"..."}]}`. The light and camera entries also have an `on` boolean indicating the next requested state; an unavailable camera has `"available":false` instead. `POST /command` accepts `{"id":"command_1","on":true}` or `false` for the light, the same format with `command_2` for the camera, and `{"id":"..."}` for other commands; on success it returns `{"ok":true}` plus an updated `command` for the light or camera. Errors have an `error` string and a non-2xx status. If a GPIO operation fails, the server refuses further light operations and reports an unknown state until restarted.

## Server tests

From `Pi`, run `python3 -m unittest -v`. The tests use loopback and do not require hardware or network access.
