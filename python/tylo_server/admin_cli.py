"""`tylo-admin`: manage a running server from the command line.

Talks to the server's admin API with the admin password. Inside the container it uses
$TYLO_LISTEN and $TYLO_ADMIN_PASSWORD; in a checkout with config.local.yaml it uses
https://<server.domain> and server.admin_password from there.

  tylo-admin status
  tylo-admin link add "Alice's phone"      # prints the link and a QR code in the terminal
  tylo-admin link qr "Alice's phone"
  tylo-admin link revoke "Alice's phone"
  tylo-admin fw upload firmware.bin
  tylo-admin ota sauna1 0.2.0
  tylo-admin leds sauna1 off              # the bridge's LED matrix (a short button press shows it)
"""

from __future__ import annotations

import argparse
import base64
import getpass
import json
import os
import sys
import urllib.error
import urllib.parse
import urllib.request

import segno


def _request(
    args: argparse.Namespace, method: str, path: str, body: bytes | None = None, ctype: str = "application/json"
) -> dict:
    if not (args.password or args.default_password):
        args.default_password = getpass.getpass("admin password: ")
    password = args.password or args.default_password
    req = urllib.request.Request(args.url.rstrip("/") + path, data=body, method=method)
    req.add_header("Authorization", "Basic " + base64.b64encode(f"admin:{password}".encode()).decode())
    req.add_header("Accept", "application/json")
    if body is not None:
        req.add_header("Content-Type", ctype)
    try:
        with urllib.request.urlopen(req) as resp:
            return json.loads(resp.read())
    except urllib.error.HTTPError as e:
        try:
            detail = json.loads(e.read()).get("error")
        except (ValueError, AttributeError):
            detail = e.reason
        sys.exit(f"error: {e.code} {detail}")
    except urllib.error.URLError as e:
        sys.exit(f"error: cannot reach {args.url}: {e.reason}")


def _show_qr(url: str) -> None:
    print(url)
    segno.make(url, error="m").terminal(compact=True)


def _defaults() -> tuple[str, str]:
    if "TYLO_ADMIN_PASSWORD" in os.environ:
        url = "http://" + os.environ.get("TYLO_LISTEN", "127.0.0.1:8780").replace("0.0.0.0", "127.0.0.1")
        return url, os.environ["TYLO_ADMIN_PASSWORD"]
    try:
        from tylo.config_tool import load_config

        server = load_config()["server"]
        return f"https://{server['domain']}", str(server["admin_password"])
    except Exception:  # noqa: BLE001 - no usable config: fall back to a local server.
        return "http://127.0.0.1:8780", ""


def main() -> None:
    default_url, default_password = _defaults()
    p = argparse.ArgumentParser(prog="tylo-admin", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--url", default=default_url, help=f"server base URL (default {default_url})")
    p.add_argument("--password", help="admin password (default: $TYLO_ADMIN_PASSWORD or config.local.yaml)")
    sub = p.add_subparsers(dest="cmd", required=True)
    sub.add_parser("status")
    link = sub.add_parser("link").add_subparsers(dest="action", required=True)
    for action in ("add", "qr", "revoke", "rotate"):
        link.add_parser(action).add_argument("label")
    fw = sub.add_parser("fw").add_subparsers(dest="action", required=True)
    fw.add_parser("upload").add_argument("file")
    ota = sub.add_parser("ota")
    ota.add_argument("device")
    ota.add_argument("version")
    leds = sub.add_parser("leds")
    leds.add_argument("device")
    leds.add_argument("state", choices=["on", "off"])
    args = p.parse_args()
    args.default_password = default_password

    if args.cmd == "status":
        st = _request(args, "GET", "/admin/api/status")
        if st.get("error"):
            print("WARNING:", st["error"])
        for d in st["devices"]:
            print(
                f"device {d['device']}: {'online' if d['online'] else 'offline'}, fw {d.get('fw')}, panel {(d.get('panel') or {}).get('phase')}, LEDs {'on' if d.get('leds', True) else 'off'}"
            )
            if ota := d.get("ota"):
                extra = ", ".join(str(x) for x in (ota.get("progress") and f"{ota['progress']}%", ota.get("detail")) if x)
                print(f"  update to {ota.get('version')}: {ota.get('status')}" + (f" ({extra})" if extra else ""))
        for li in st["links"]:
            print(
                f"link {li['label']!r}: {'revoked' if li['revoked'] else 'active'}, last used {li['last_used'] or 'never'}, last control {li.get('last_control') or 'never'}"
            )
        for f in st["firmware"]:
            print(f"firmware {f['version']} ({f['size']} bytes)")
    elif args.cmd == "link":
        if args.action == "add":
            res = _request(args, "POST", "/admin/api/links", json.dumps({"label": args.label}).encode())
            _show_qr(res["url"])
        else:
            st = _request(args, "GET", "/admin/api/status")
            match = [li for li in st["links"] if li["label"] == args.label]
            if not match:
                sys.exit(f"no link labelled {args.label!r}")
            lid = match[0]["id"]
            if args.action == "qr":
                _show_qr(match[0]["url"])
            else:
                _request(args, "POST", f"/admin/api/links/{urllib.parse.quote(lid)}/{args.action}", b"{}")
                if args.action == "rotate":
                    st = _request(args, "GET", "/admin/api/status")
                    _show_qr(next(li for li in st["links"] if li["label"] == args.label)["url"])
                else:
                    print("revoked")
    elif args.cmd == "fw":
        with open(args.file, "rb") as f:
            res = _request(args, "POST", "/admin/api/firmware", f.read(), "application/octet-stream")
        print(f"uploaded {res['version']} ({res['size']} bytes, sha256 {res['sha256'][:16]}…)")
    elif args.cmd == "ota":
        _request(args, "POST", "/admin/api/ota", json.dumps({"device": args.device, "version": args.version}).encode())
        print(f"asked {args.device} to install {args.version}; watch progress with `tylo-admin status`")
    elif args.cmd == "leds":
        _request(args, "POST", "/admin/api/leds", json.dumps({"device": args.device, "on": args.state == "on"}).encode())
        print(f"{args.device} LEDs {args.state}")


if __name__ == "__main__":
    main()
