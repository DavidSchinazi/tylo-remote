#!/usr/bin/env python3
"""Runs the whole stack locally for development: server (dev mode), panel emulator and Python bridge.

Prints an admin password and an access link. Data goes to ./data/dev (gitignored). Ctrl-C stops all.

With --hardware, a real bridge (ATOM Matrix) takes the place of the Python one: the emulator
announces on the local network so the bridge can find it, and the server accepts the device tokens
from config.local.yaml. Build the firmware with `server_url: ws://<this machine's IP>:8780`.
"""

import argparse
import base64
import json
import os
import pathlib
import signal
import subprocess
import sys
import time
import urllib.request

ROOT = pathlib.Path(__file__).resolve().parent.parent
PORT = int(os.environ.get("TYLO_DEV_PORT", "8780"))
TOKEN = "dev-device-token-0123456789"
PASSWORD = "dev-password"


def main() -> None:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--hardware", action="store_true", help="test a real bridge instead of the Python one")
    args = p.parse_args()
    devices = {"sauna1": TOKEN}
    if args.hardware:
        sys.path.insert(0, str(ROOT / "python"))
        from tylo.config_tool import load_config

        devices = {name: str(dev["token"]) for name, dev in load_config()["devices"].items()}
    data = ROOT / "data" / "dev"
    data.mkdir(parents=True, exist_ok=True)
    env = dict(
        os.environ,
        TYLO_DEV="1",
        TYLO_DATA=str(data),
        TYLO_LISTEN=f"0.0.0.0:{PORT}",
        TYLO_PUBLIC_URL=f"http://localhost:{PORT}",
        TYLO_ADMIN_PASSWORD=PASSWORD,
        TYLO_DEVICES=json.dumps(devices),
    )
    procs = [
        subprocess.Popen(["uv", "run", "tylo-server"], cwd=ROOT, env=env),
        subprocess.Popen(
            ["uv", "run", "tylo-panel-emu", "--speed", "20", *([] if args.hardware else ["--no-broadcast"])], cwd=ROOT
        ),
    ]
    time.sleep(2)
    if not args.hardware:
        bridge = ["uv", "run", "tylo-bridge", "--server", f"ws://127.0.0.1:{PORT}", "--token", TOKEN, "--host", "127.0.0.1"]
        procs.append(subprocess.Popen(bridge, cwd=ROOT))
    # Make sure a dev access link exists and print it.
    auth = "Basic " + base64.b64encode(f"admin:{PASSWORD}".encode()).decode()
    req = urllib.request.Request(f"http://127.0.0.1:{PORT}/admin/api/status", headers={"Authorization": auth})
    status = json.loads(urllib.request.urlopen(req).read())
    links = [li for li in status["links"] if li["label"] == "dev" and not li["revoked"]]
    if not links:
        req = urllib.request.Request(
            f"http://127.0.0.1:{PORT}/admin/api/links",
            data=json.dumps({"label": "dev"}).encode(),
            headers={"Authorization": auth, "Content-Type": "application/json", "Accept": "application/json"},
            method="POST",
        )
        url = json.loads(urllib.request.urlopen(req).read())["url"]
    else:
        url = links[0]["url"]
    print(f"\n  Sauna UI:  {url}\n  Admin:     http://localhost:{PORT}/admin  (password: {PASSWORD})\n", flush=True)
    try:
        while all(p.poll() is None for p in procs):
            time.sleep(0.5)
    except KeyboardInterrupt:
        pass
    finally:
        for p in procs:
            p.send_signal(signal.SIGINT)
        for p in procs:
            try:
                p.wait(5)
            except subprocess.TimeoutExpired:
                p.kill()
    sys.exit(0)


if __name__ == "__main__":
    main()
