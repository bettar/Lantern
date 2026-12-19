The file `mercusys_sms.py` is a Python script that sends an SMS by emulating what a user does by interactively usgin the web interface of a router Mercusys.

The hardware that is actually sending out the SMS is a router [Microsys MB115-4G](https://www.amazon.it/-/en/Mercusys-MB115-4G-Antennas-Wireless-Connection/dp/B0DZ32G7XY/)

	- Firmware Version: 1.11.0 0.9.1
	- equipped with a SIM [Iliad Domotica](https://www.iliad.it/offerta-iliad-domotica-199.html) 1.99 €, 100 SMS per month

---

To avoid having to supply the `router` parameter, put `mwlogin.net` in the hosts file

# Usage on macOS

		cd ~/Downloads
		python3 -m venv ~/mb115-sms-venv
		~/mb115-sms-venv/bin/pip install cryptography
		~/mb115-sms-venv/bin/python mercusys_sms.py 'NUMBER' --message 'Test message' --insecure --password-file ~/.mercusys-password

	Use `--insecure` only on a trusted network; it disables certificate verification

# Usage on Raspberry Pi

		sudo apt install python3-cryptography
		python mercusys_sms.py 'NUMBER' --message 'Test message' --password-file ~/.mercusys-password