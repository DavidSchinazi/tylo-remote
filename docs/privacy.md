# Privacy and security

## What is stored, and where

On the server, in the data directory:

- **Access links**: a label you chose (e.g. "Alice's phone"), the token, when it was created and
  last used, and whether it is revoked. Tokens are stored as-is (the file is readable only by its
  owner) so the admin page can show the QR code again.
- **Audit log**: one line per event, with who (the link's label, or "admin") and when: commands
  and their values, app opened and closed (with how long it stayed open), bridge connected and
  disconnected, link changes, admin logins (with the IP address), updates. Entries older than
  90 days are deleted automatically (`TYLO_AUDIT_DAYS`; 0 keeps them forever).
- **Firmware images** you uploaded.

In memory only, and only while someone has the app open: the sauna's latest state. When nobody is
watching, the bridge sends nothing about the sauna (temperature, mode, light, favourites, schedule,
errors) or about itself (signal strength, memory): the server only knows that the bridge is
connected and which firmware it runs. See `watch` in [messages.md](messages.md).

Server logs: the container doesn't log requests or connections (so no IP addresses or access-link
tokens), only startup, warnings and errors; Docker keeps at most 2 MB of it. A front door logs
whatever it is configured to: with nginx, `access_log off;` in the site keeps it from recording
visits at all.

On the bridge: Wi-Fi passwords, the device token and the panel PIN, compiled into the firmware.
Anyone with physical access to the device can read them out.

Nothing is sent anywhere else: no analytics, no third-party scripts or fonts, no cloud service
other than your own server.

## Security model

- **Admin**: one password (from the config), rate-limited login, a signed cookie valid 30 days,
  only over HTTPS.
- **Access links**: 128-bit random tokens. Anyone with the link can control the sauna, so it is
  shared like a house key. Revoke or rotate it on the admin page; open sessions using it are cut off
  within seconds.
- **Bridge**: authenticates to the server with its own token, over TLS checked against the standard
  CA bundle. It only opens outgoing connections. Over-the-air updates come only from the
  configured server.
- **Panel**: the local protocol has no encryption, and only an optional 4-digit PIN. Anyone on the
  sauna's Wi-Fi can already do what the official app does; tylo-remote doesn't change that.
- **Server**: holds no sauna credentials; it relays commands from authenticated users to the bridge,
  validates ranges, and logs who did what.

## Keeping the repository free of private data

The repository is public. Private settings live only in `config.local.yaml` (gitignored). The
pre-commit hook (`tools/githooks/pre-commit`, enabled by `make setup`) refuses commits that contain
any string listed in the gitignored `.private-denylist`: put your domain, names and anything else
you don't want published in it, one per line.
