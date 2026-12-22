# WebSocket messages

All messages are JSON objects with a `type`. Both WebSockets go through the same server.

## Bridge to server: `/ws/device`

The bridge (ATOM Matrix, or `tylo-bridge` in Python) authenticates with
`Authorization: Bearer <device token>` on the upgrade request. A new connection with the same token
replaces the old one.

Bridge to server:

| type | fields | when |
| --- | --- | --- |
| `hello` | `fw` | after connecting |
| `state` | `state`, `panel`, `fw`, `rssi`, `sys` (`uptime_s`, `heap_free`, `heap_min`, `reset_reason`) | **only while watched** (see `watch`): right away when watching starts, then on every change (coalesced) and at least once a minute. Always a full snapshot. |
| `ack` | `id`, `ok`, `error` | for each `cmd`. `ok` means sent to the panel, not that the panel accepted it: watch `state`. |
| `ota_status` | `status` (`starting`, `downloading`, `rebooting`, `failed`), `version`, `detail`, `progress` (%) | during an update |
| `log` | `msg` | optional diagnostics |

Server to bridge:

| type | fields |
| --- | --- |
| `leds` | `on` (bool): the LED matrix setting from the admin page. Sent after `watch` when the bridge connects, and whenever it changes. |
| `watch` | `on` (bool): whether anyone (a phone or the admin) has the app open. Sent right after the bridge connects and whenever that changes. |
| `cmd` | `id` (string), `op`, `value`: see the ops below |
| `ota` | `version`, `url` (path on the server, e.g. `/fw/0.2.0.bin`), `sha256`, `size` |

While nobody is watching, the bridge sends no `state` at all: only WebSocket pings cross the
connection, plus `hello`, and `ota_status` during an update. The server drops any `state` that
arrives unwatched, and forgets the last one when the last viewer leaves, so it never holds the
sauna's state when nobody is looking at it.

`state.state` is the sauna:

```json
{
  "system_id": "…", "name": "Sauna", "mode": "on", "unit": "C",
  "t_cur": 62.2, "t_set": 80, "t_min": 40, "t_max": 110,
  "light": true, "bath_time_min": 90, "max_bath_time_min": 360,
  "run_time_left_min": 75, "time_to_allowed_start_min": 0, "door_switch": true,
  "favorites": [{"index": 0, "name": "Evening", "t_set": 80, "bath_time_min": 120, "light": true}],
  "calendar": [{"index": 46, "time": 789652800000, "bath_time_min": 120, "t_set": 85,
                "weekly": true, "ready_at": true, "standby": false, "favorite": null}],
  "errors": [{"index": 0, "code": 3, "acknowledged": false, "raise_time": 789652800000}]
}
```

Temperatures are always °C; `unit` says what the panel displays and the UI converts. `mode` is
`off`, `on`, `standby` or another panel state name. Unknown values are `null`.

`state.panel` is the bridge's view of the panel connection: `phase` (`discovering`, `connecting`,
`connected`, `rejected`), `panel_ip`, `panel_port`, `last_reject` (`wrong_pin`, `no_door_switch`, …).

## Browser to server: `/ws/client`

The first message must authenticate, unless the browser has an admin session cookie:

```json
{"type": "auth", "token": "<access link token>", "protocol": 1, "app": "3f2a9c41d0be"}
```

The token is never put in the WebSocket URL, so it doesn't end up in logs. `protocol` is the
version of this protocol the app speaks, and `app` the version of the app itself (from the page's
`tylo-app` meta tag). Admins send the same message; their cookie is what authenticates them.

**Versions and updates.** The app's version is a hash of the files in `web/`. The page (never
cached) loads `app.js` and `style.css` with `?v=<version>`, and those are cached for good, so a
new version is downloaded as soon as a page names it. The server's `hello` says which version it
serves: an open app that has a different one reloads itself once nothing would be lost (no
command in flight, no edit sheet open), at most once per version. Deploying restarts the server,
which drops every connection, so every open app reconnects and updates within seconds.

`protocol` changes only when an older app could no longer work with the server: bump `PROTOCOL`
in `python/tylo_server/webapp.py` and `web/app.js`, and raise `MIN_CLIENT_PROTOCOL` to have older
apps sent `reload` and disconnected (code 4004). Apps from before versioning send no `protocol`,
which counts as 0.

Server to browser:

| type | fields |
| --- | --- |
| `hello` | `protocol`, `app` (the version served), `role` (`admin` or `regular`), `who`, `devices` |
| `state` | `device`, `online`, `state`, `panel`, `fw`, `rssi`, `ota`, `last_seen` |
| `ack` | `id` (the browser's), `ok`, `error` |
| `error` | `error`: `invalid_link` (then the socket closes) |
| `reload` | `reason`: the app must reload (sent when its `protocol` is too old; then the socket closes) |

Browser to server:

```json
{"type": "cmd", "id": 7, "device": "sauna1", "op": "set_temp", "value": 80}
```

`device` may be omitted when there is one device. The server checks values, then forwards the
command with its own id, and answers the browser with `ack` once the bridge does (or after 10 s).
Every command is written to the audit log with who sent it.

## Ops

| op | value |
| --- | --- |
| `set_mode` | `"on"`, `"off"` or `"standby"` |
| `set_temp` | °C, 30–130 |
| `set_bath_time` | minutes, 1–720 |
| `set_light` | `true` / `false` |
| `start_favorite` | index 0–7 |
| `save_favorite` | `{"index", "name" (≤ 20 chars), "t_set", "bath_time_min", "light"}` |
| `refresh` | none: asks the panel to resend everything |

## Over-the-air updates

The admin uploads an ESP-IDF app image (`firmware.bin`); the server reads its version from the app
descriptor. "Install" sends `ota` to the bridge, which downloads `/fw/<file>` with its bearer token,
checks the version and the image, writes it to the spare slot and reboots. The new image has to stay
connected to the server for a minute before it marks itself good. The server shows the update as
`requested`, then the bridge's own statuses, then `done` once the bridge reconnects running the new
version (or `failed`, with a reason). If it crashes or can't reach the
server within 15 minutes, the bootloader goes back to the previous image.
