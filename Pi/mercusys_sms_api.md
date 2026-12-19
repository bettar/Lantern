# Mercusys MB115-4G SMS command-line API

This document describes `mercusys_sms.py`, a command-line client for the
Mercusys MB115-4G's local web interface. It covers sending SMS, listing the
inbox, managing outbox messages and drafts, and viewing or changing SMS settings.

The script has been used successfully with the router's older RSA login and
with the updated elliptic-curve login. Sending was verified on the user's
updated firmware. The user reports that inbox listing, list-backed `get`, and
the revised `delete` appear to work. The outbox, draft, and settings operations
and multi-page listing still need validation; see
[Validation still needed](#validation-still-needed).

## Install

The script requires Python 3 and `cryptography`.

On Raspberry Pi OS:

```bash
sudo apt install python3-cryptography
```

Or, in an existing virtual environment:

```bash
python3 -m pip install cryptography
```

Save the router password in a private file if commands will run unattended. The
file is plaintext, so restrict its permissions:

```bash
umask 077
python3 - <<'PY'
import getpass
from pathlib import Path

password = getpass.getpass("Router password: ")
if not password:
    raise SystemExit("Password not saved: it was empty.")
Path.home().joinpath(".mercusys-password").write_text(password, encoding="utf-8")
PY
chmod 600 ~/.mercusys-password
```

Alternatively, omit `--password-file` to be prompted for the password.

## Commands

The examples assume the script is in `~/bin/mercusys_sms.py`; adjust the path
for your installation. `http://mwlogin.net` is the default router address.

### List received messages

```bash
python3 ~/bin/mercusys_sms.py list --password-file ~/.mercusys-password
```

Output is JSON on standard output:

```json
{
  "count": 1,
  "messages": [
    {
      "id": "1,0,0,0,0,0",
      "index": "1",
      "from": "+46700000000",
      "content": "Example message",
      "receivedTime": "2026-12-19 08:00:00",
      "unread": true
    }
  ]
}
```

The timestamp and phone number above are illustrative. `count` is the number of
messages returned. The client requests page numbers starting at 1 and stops
when a page has no entries, with a 100-page safety limit.

### Read one message

Copy the `id` value from `list`:

```bash
python3 ~/bin/mercusys_sms.py get '1,0,0,0,0,0' --password-file ~/.mercusys-password
```

The response is one JSON record with `id`, `index`, `from`, `content`,
`receivedTime`, and `unread`. `get` retrieves the inbox using the same paging
requests as `list`, then selects the requested ID locally; it is not a direct
single-message request. Whether these operations mark messages as read has not
been verified.

### Delete one message

Deletion is permanent. The command asks for confirmation on an interactive
terminal:

```bash
python3 ~/bin/mercusys_sms.py delete '1,0,0,0,0,0' --password-file ~/.mercusys-password
```

For intentional, non-interactive use, `--yes` explicitly confirms deletion:

```bash
python3 ~/bin/mercusys_sms.py delete '1,0,0,0,0,0' \
  --password-file ~/.mercusys-password --yes
```

The ID is the router's opaque entry-stack value, **not** the visible `index`.
Copy it exactly from a recent `list` result. Stack IDs can change when messages
are removed or the inbox changes; list again before deleting. Never guess an ID.
Before deleting, the client initializes the inbox, finds the ID in a fresh
listing, reselects its page, and checks that its fields still match. This cannot
prove that an ID copied from an earlier session still names the intended SMS.
The revised delete appears to work on this firmware. A success response indicates
only that the router accepted the request; confirm the result in the web interface.

### Send

The original positional send syntax continues to work:

```bash
python3 ~/bin/mercusys_sms.py '+46700000000' \
  --message 'Test message' --password-file ~/.mercusys-password
```

The explicit subcommand is also available:

```bash
python3 ~/bin/mercusys_sms.py send '+46700000000' \
  --message 'Test message' --password-file ~/.mercusys-password
```

Sending is a real carrier SMS and may incur a charge. A router-reported send
success does not confirm delivery to the recipient.

### Outbox

```bash
python3 ~/bin/mercusys_sms.py outbox list --password-file ~/.mercusys-password
python3 ~/bin/mercusys_sms.py outbox get '1,0,0,0,0,0' --password-file ~/.mercusys-password
python3 ~/bin/mercusys_sms.py outbox delete '1,0,0,0,0,0' --password-file ~/.mercusys-password
python3 ~/bin/mercusys_sms.py outbox forward '1,0,0,0,0,0' \
  --to '+46700000000' --password-file ~/.mercusys-password
```

Use an ID from a fresh **outbox** list, not the inbox or drafts. Forward sends
the existing text to the specified number; `--message` or `--message-file`
replaces the text. Forwarding sends a real SMS and may incur charges.

### Drafts

```bash
python3 ~/bin/mercusys_sms.py drafts list --password-file ~/.mercusys-password
python3 ~/bin/mercusys_sms.py drafts get '1,0,0,0,0,0' --password-file ~/.mercusys-password
python3 ~/bin/mercusys_sms.py drafts create '+46700000000' \
  --message 'Example' --password-file ~/.mercusys-password
python3 ~/bin/mercusys_sms.py drafts edit '1,0,0,0,0,0' \
  --message 'Updated example' --password-file ~/.mercusys-password
python3 ~/bin/mercusys_sms.py drafts send '1,0,0,0,0,0' --password-file ~/.mercusys-password
python3 ~/bin/mercusys_sms.py drafts delete '1,0,0,0,0,0' --password-file ~/.mercusys-password
```

Use an ID from a fresh **drafts** list. `edit` accepts `--to` and/or
`--message` / `--message-file`. `send` accepts the same optional overrides;
otherwise it sends the draft as stored. Sending may incur charges.

Editing creates a replacement draft before attempting to delete the original.
Sending leaves the original until the router reports a successful send, then
attempts to delete it. This differs from the web interface's delete-first
sequence. These are **not atomic**: if a step fails or times out, inspect
Drafts and, for sending, Outbox before retrying. An error can leave two drafts
or a sent SMS with the original draft still present. A router-reported send
success does not confirm delivery.

### SMS settings

```bash
python3 ~/bin/mercusys_sms.py settings get --password-file ~/.mercusys-password
python3 ~/bin/mercusys_sms.py settings set --center on --number '+46700000000' \
  --password-file ~/.mercusys-password
python3 ~/bin/mercusys_sms.py settings set --center off --password-file ~/.mercusys-password
```

`settings get` returns the router's raw `messageCenter` (`"0"` or `"1"`) and
`messageCenterNumber` values as JSON. The number above is an example, not a
carrier configuration. Changing these settings can affect SMS service. The
client asks for confirmation unless `--yes` is supplied; off sends an empty
number, matching the web interface. Confirm the result in the web interface.

## Router address and transport

Override the default with `--router`, for example:

```bash
python3 ~/bin/mercusys_sms.py list --router http://192.168.30.1 \
  --password-file ~/.mercusys-password
```

This firmware commonly uses a self-signed HTTPS certificate. Prefer a trusted
certificate with `--ca-file`. `--insecure` disables TLS certificate
verification; only use it on a trusted local network. HTTP (`mwlogin.net` in
the examples above) does not protect the session or SMS data from other devices
on the local network.

## Is this an HTTP-method API?

Not in the usual REST sense. The router uses HTTP as a transport, but its web
interface sends encrypted **HTTP POST** requests to `/cgi_gdpr`. Inside that
encrypted request body, the router protocol has its own action type and object
identifier. This client exposes those domain operations as CLI verbs:

| CLI verb | Router action | Inbox object |
|---|---|---|
| `list` | Set inbox page, then get-list | `LTE_SMS_RECVMSGBOX`, `LTE_SMS_RECVMSGENTRY` |
| `get ID` | Set inbox page, get-list, then select ID locally | `LTE_SMS_RECVMSGBOX`, `LTE_SMS_RECVMSGENTRY` |
| `delete ID` | Initialize and list inbox, recheck page, then delete entry stack | `LTE_SMS_RECVMSGBOX`, `LTE_SMS_RECVMSGENTRY` |
| `send` | Set send-new-message, then get send status | `LTE_SMS_SENDNEWMSG` |
| `outbox list/get/delete` | Set page, get-list, optionally delete | `LTE_SMS_SENDMSGBOX`, `LTE_SMS_SENDMSGENTRY` |
| `drafts list/get/delete` | Set page, get-list, optionally delete | `LTE_SMS_DRAFTMSGBOX`, `LTE_SMS_DRAFTMSGENTRY` |
| `drafts create/edit/send` | Set send-new-message with `index=2` for save or `index=1` for send; optionally delete old draft | `LTE_SMS_SENDNEWMSG`, `LTE_SMS_DRAFTMSGENTRY` |
| `settings get/set` | Get/set `messageCenter`, `messageCenterNumber` | `LTE_SMS_CONFIG` |

The action numbers used by the router include `1` for get, `2` for set, `4` for
delete, and `5` for get-list. Those numbers are **not HTTP methods**.

## Security and output

Treat inbox JSON as private: it contains SMS text, senders, timestamps, and
router-local IDs. Avoid putting message text or passwords directly in shell
history. Do not share HAR files, cookies, tokens, or unredacted command output.

Each invocation creates a router session and attempts to log out afterward.
The router generally permits only one active management session, so log out
from its web interface first if the script reports an active session.

## Validation still needed

The supplied HAR captured login and sending before the firmware update; it did
not capture inbox paging, reading, or deletion. Inbox listing and list-backed
`get` appear to work on the updated firmware, but multi-page listing has not
been confirmed. Both a direct get action and an earlier delete attempt returned
error 9805. The captured older firmware's error definitions name 9805
`CMM_INSTANCE_NOT_FOUND`; the cause on the updated firmware is not established.
The updated Inbox page initializes and lists the inbox before deleting a stack;
the client now does likewise, and the user reports that deletion appears to work.
Outbox, drafts, and settings actions are derived from the updated firmware's
page code but have not yet been tested on the router.

To validate safely, send or receive a disposable SMS, then:

1. Run `list` and confirm the record fields and whether messages spanning
   multiple pages are all returned.
2. Run `get` with that record's `id` and check that it returns the same
   message.
3. Only if you are comfortable permanently deleting that disposable message,
   run `delete` for its ID and confirm it disappears from the web interface.

If a command fails, provide the firmware version, the subcommand used, the
complete error text, and whether the same action works in the web interface.
To diagnose pagination or field mismatches, provide a HAR recorded after the
firmware update while opening the Inbox and moving to another page. To
diagnose single-read or delete mismatches, capture the corresponding action
with a disposable message. Review and redact passwords, cookies, `TokenID`,
phone numbers, SMS text, and any personally identifying content before
sharing. A sanitized HAR is useful only if it retains the request/response
structure and status codes.

For a safer first diagnostic, run `list --debug` and share only lines beginning
with `DEBUG`. The trace reports action types, field names, result codes, and
redacted object-header shapes; it does not print message text, phone numbers,
or stack IDs. The response parser accepts both named object headers and the
compact stack-only headers observed on the updated firmware.
