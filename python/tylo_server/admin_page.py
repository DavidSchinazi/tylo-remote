"""Server-rendered HTML for the landing, login and admin pages. Deliberately plain.

The only JavaScript is web/localtime.js, which shows times in the browser's time zone.
"""

from __future__ import annotations

import datetime as dt
import json
from html import escape

STYLE = """
body{margin:0;font:15px/1.4 -apple-system,BlinkMacSystemFont,"Segoe UI",Roboto,sans-serif;background:#2b2c2f;color:#eee}
main{max-width:900px;margin:0 auto;padding:16px}
h1{font-weight:300;font-size:26px}h2{font-weight:400;font-size:19px;margin-top:28px;border-bottom:1px solid #555;padding-bottom:4px}
a{color:#9cf}table{border-collapse:collapse;width:100%}td,th{text-align:left;padding:6px 8px;border-bottom:1px solid #444;vertical-align:top}
th{font-weight:500;color:#aaa}input,button,select{font:inherit;padding:6px 10px;border-radius:4px;border:1px solid #666;background:#3a3b3f;color:#eee}
button{cursor:pointer}button.danger{border-color:#a33}.muted{color:#999}.bad{color:#f66}.good{color:#6c6}
.banner{background:#7a2020;padding:10px;border-radius:4px;margin:12px 0}form.inline{display:inline}
code{font-size:13px;word-break:break-all}.center{text-align:center;margin-top:20vh}details summary{cursor:pointer}
"""


def _page(title: str, body: str) -> str:
    return (
        "<!doctype html><html lang=en><head><meta charset=utf-8>"
        '<meta name=viewport content="width=device-width,initial-scale=1">'
        f"<title>{escape(title)}</title><style>{STYLE}</style></head><body><main>{body}</main></body></html>"
    )


def landing() -> str:
    return _page("Sauna", "<div class=center><h1>Sauna</h1><p class=muted>Open the link or QR code you were given.</p></div>")


def invalid_link() -> str:
    return _page(
        "Sauna", "<div class=center><h1>Sauna</h1><p>This link is no longer valid.</p><p class=muted>Ask for a new one.</p></div>"
    )


def message(text: str) -> str:
    return _page("Admin", f"<h1>Admin</h1><p class=bad>{escape(text)}</p><p><a href=/admin>Back</a></p>")


def login(secure: bool, error: str | None = None) -> str:
    warn = "" if secure else "<div class=banner>This connection is not HTTPS. Login is disabled.</div>"
    err = f"<p class=bad>{escape(error)}</p>" if error else ""
    return _page(
        "Admin login",
        f"<h1>Admin</h1>{warn}{err}<form method=post action=/admin/login>"
        "<input type=password name=password placeholder=Password autofocus autocomplete=current-password> "
        "<button>Log in</button></form>",
    )


def _time(ts: str) -> str:
    """A UTC timestamp, which localtime.js turns into the browser's time zone."""
    return f'<time datetime="{escape(ts)}">{escape(ts)}</time>'


def _ago(ts: float | str | None) -> str:
    if not ts:
        return "never"
    if isinstance(ts, str):
        try:
            ts = dt.datetime.fromisoformat(ts.replace("Z", "+00:00")).timestamp()
        except ValueError:
            return escape(ts)
    secs = int(dt.datetime.now(dt.UTC).timestamp() - ts)
    for unit, n in (("d", 86400), ("h", 3600), ("min", 60)):
        if secs >= n:
            return f"{secs // n} {unit} ago"
    return "just now"


def dashboard(ctx: dict) -> str:
    parts = [
        '<h1>Admin</h1><p><a href="/">Open the sauna controls</a> · '
        "<form class=inline method=post action=/admin/logout><button>Log out</button></form></p>"
    ]
    if ctx["error"]:
        parts.append(f"<div class=banner>{escape(ctx['error'])}</div>")

    parts.append(
        "<h2>Devices</h2><table><tr><th>Name</th><th>Bridge</th><th>Panel</th><th>Firmware</th><th>Last seen</th><th>LEDs</th><th>Update</th></tr>"
    )
    for d in ctx["devices"]:
        panel = (d.get("panel") or {}).get("phase", "—")
        ota = d.get("ota") or {}
        ota_text = escape(f"{ota.get('status')} {ota.get('version') or ''} {ota.get('detail') or ''}") if ota else ""
        options = "".join(f"<option>{escape(f['version'])}</option>" for f in reversed(ctx["firmware"]))
        push = (
            f"<form class=inline method=post action=/admin/ota><input type=hidden name=device value='{escape(d['device'])}'>"
            f"<select name=version>{options}</select> <button>Install</button></form>"
            if options and d["online"]
            else ""
        )
        leds_on = d.get("leds", True)
        leds = (
            f"<form class=inline method=post action=/admin/leds><input type=hidden name=device value='{escape(d['device'])}'>"
            f"<input type=hidden name=on value={'off' if leds_on else 'on'}>{'on' if leds_on else 'off'} "
            f"<button>{'Turn off' if leds_on else 'Turn on'}</button></form>"
        )
        parts.append(
            f"<tr><td>{escape(d['device'])}</td>"
            f"<td class={'good' if d['online'] else 'bad'}>{'online' if d['online'] else 'offline'}</td>"
            f"<td>{escape(str(panel))}</td><td>{escape(str(d.get('fw') or '—'))}</td>"
            f"<td>{_ago(d.get('last_seen'))}</td><td>{leds}</td><td>{push} <span class=muted>{ota_text}</span></td></tr>"
        )
    parts.append("</table>")

    parts.append(
        "<h2>Access links</h2><table><tr><th>Label</th><th>Last used</th><th>Last control</th><th>Link</th><th></th></tr>"
    )
    for link in ctx["links"]:
        lid = escape(link["id"])
        state = "<span class=bad>revoked</span>" if link["revoked"] else ""
        actions = (
            f"<form class=inline method=post action=/admin/links/{lid}/restore><button>Restore</button></form>"
            if link["revoked"]
            else f"<form class=inline method=post action=/admin/links/{lid}/revoke><button class=danger>Revoke</button></form>"
        )
        actions += (
            f" <form class=inline method=post action=/admin/links/{lid}/rotate><button>New token</button></form>"
            f" <form class=inline method=post action=/admin/links/{lid}/delete><button class=danger>Delete</button></form>"
        )
        qr = (
            ""
            if link["revoked"]
            else f"<details><summary>Show QR code and link</summary><img src='/admin/links/{lid}/qr.svg' alt='QR code' "
            f"style='background:#fff;padding:8px;margin:8px 0'><br><code>{escape(link['url'])}</code></details>"
        )
        parts.append(
            f"<tr><td>{escape(link['label'])} {state}</td><td>{_ago(link['last_used'])}</td><td>{_ago(link.get('last_control'))}</td><td>{qr}</td><td>{actions}</td></tr>"
        )
    parts.append(
        '</table><p><form method=post action=/admin/links><input name=label placeholder="Label, e.g. Alice\'s phone" required> '
        "<button>Create link</button></form></p>"
    )

    parts.append("<h2>Firmware</h2><table><tr><th>Version</th><th>Size</th><th>Uploaded</th><th>SHA-256</th></tr>")
    for f in reversed(ctx["firmware"]):
        parts.append(
            f"<tr><td>{escape(f['version'])}</td><td>{f['size'] // 1024} KiB</td><td>{_time(f['uploaded'])}</td>"
            f"<td><code>{escape(f['sha256'][:16])}…</code></td></tr>"
        )
    parts.append(
        "</table><p><form method=post action=/admin/firmware enctype=multipart/form-data>"
        "<input type=file name=file accept=.bin required> <button>Upload</button></form></p>"
    )

    parts.append(
        "<h2>Audit log</h2><table><tr><th>Time (<span class=tz>UTC</span>)</th><th>Event</th><th>Who</th><th>Details</th></tr>"
    )
    for e in ctx["audit"]:
        details = {k: v for k, v in e.items() if k not in ("ts", "event", "who")}
        parts.append(
            f"<tr><td>{_time(e.get('ts', ''))}</td><td>{escape(e.get('event', ''))}</td><td>{escape(str(e.get('who', '')))}</td>"
            f"<td><code>{escape(json.dumps(details, ensure_ascii=False))}</code></td></tr>"
        )
    parts.append('</table><script src="/static/localtime.js"></script>')
    return _page("Admin", "".join(parts))
