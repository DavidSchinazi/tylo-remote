#!/usr/bin/env python3
"""Long-running check of a bridge through a server (the live one from config.local.yaml, or a
local dev server with --url).

It keeps one viewer connected the whole time, like an open app, so the bridge keeps reporting
(bridges only send state while someone watches). Every minute it records the bridge's connection,
firmware, signal and health; every 10 minutes it toggles the light through the server like a
browser would, and records whether and how fast the command came back. It uses the access link
labelled --link (default "soak"). One JSON line per sample. `--summary` prints what happened.

  uv run tylo-admin link add soak
  uv run python tools/soak.py --hours 12 --out data/dev/soak.jsonl
  uv run python tools/soak.py --summary data/dev/soak.jsonl
"""

from __future__ import annotations

import argparse
import asyncio
import base64
import json
import time
import urllib.request

import websockets
from tylo_server.admin_cli import _defaults


def status(base: str, password: str) -> dict:
    auth = "Basic " + base64.b64encode(f"admin:{password}".encode()).decode()
    req = urllib.request.Request(f"{base}/admin/api/status", headers={"Authorization": auth, "Accept": "application/json"})
    return json.loads(urllib.request.urlopen(req, timeout=5).read())


async def toggle_light(ws_url: str, token: str, on: bool) -> tuple[bool, float, str | None]:
    t0 = time.monotonic()
    async with websockets.connect(ws_url) as ws:
        await ws.send(json.dumps({"type": "auth", "token": token}))
        await ws.send(json.dumps({"type": "cmd", "id": 1, "op": "set_light", "value": on}))
        while True:
            msg = json.loads(await asyncio.wait_for(ws.recv(), 15))
            if msg.get("type") == "ack" and msg.get("id") == 1:
                return bool(msg["ok"]), (time.monotonic() - t0) * 1000, msg.get("error")


class Viewer:
    """Stays connected as a client, reconnecting when dropped, and counts the drops."""

    def __init__(self, ws_url: str, token: str):
        self.ws_url, self.token = ws_url, token
        self.connected = False
        self.drops = 0
        self.last_error: str | None = None

    async def run(self) -> None:
        while True:
            try:
                async with websockets.connect(self.ws_url) as ws:
                    await ws.send(json.dumps({"type": "auth", "token": self.token}))
                    self.connected = True
                    async for _ in ws:
                        pass
            except Exception as e:  # noqa: BLE001
                self.last_error = str(e)
            if self.connected:
                self.drops += 1
            self.connected = False
            await asyncio.sleep(5)


async def run(args: argparse.Namespace) -> None:
    base = args.url.rstrip("/")
    ws_url = base.replace("http", "ws", 1) + "/ws/client"
    links = [li for li in status(base, args.password)["links"] if not li["revoked"] and li["label"] == args.link]
    if not links:
        raise SystemExit(f"no active access link labelled {args.link!r}: create one with `tylo-admin link add {args.link}`")
    token = links[0]["url"].rstrip("/").split("/a/")[1]
    viewer = Viewer(ws_url, token)
    viewer_task = asyncio.create_task(viewer.run())  # noqa: RUF006 - lives as long as the run.
    await asyncio.sleep(10)  # Let the bridge start reporting before the first sample.
    end = time.time() + args.hours * 3600
    n = 0
    light = False
    with open(args.out, "a") as out:
        while time.time() < end:
            sample: dict = {"t": round(time.time()), "viewer": viewer.connected, "viewer_drops": viewer.drops}
            try:
                d = status(base, args.password)["devices"][0]
                sample.update(
                    online=d["online"],
                    phase=(d["panel"] or {}).get("phase"),
                    fw=d["fw"],
                    rssi=d["rssi"],
                    sys=d.get("sys"),
                    connected_since=d.get("connected_since"),
                )
            except Exception as e:  # noqa: BLE001
                sample["error"] = f"status: {e}"
            if n % 10 == 0:
                light = not light
                try:
                    ok, ms, err = await toggle_light(ws_url, token, light)
                    sample["cmd"] = {"ok": ok, "ms": round(ms), "error": err}
                except Exception as e:  # noqa: BLE001
                    sample["cmd"] = {"ok": False, "error": str(e)}
            out.write(json.dumps(sample) + "\n")
            out.flush()
            n += 1
            await asyncio.sleep(60)
    viewer_task.cancel()


def summary(path: str) -> None:
    with open(path) as f:
        rows = [json.loads(line) for line in f]
    if not rows:
        print("no samples")
        return
    hours = (rows[-1]["t"] - rows[0]["t"]) / 3600
    offline = [r for r in rows if not r.get("online") or r.get("phase") != "connected"]
    cmds = [r["cmd"] for r in rows if "cmd" in r]
    bad = [c for c in cmds if not c["ok"]]
    uptimes = [(r["t"], r["sys"]["uptime_s"]) for r in rows if r.get("sys")]
    reboots = sum(1 for (_, a), (_, b) in zip(uptimes, uptimes[1:], strict=False) if b < a)
    heap = [r["sys"]["heap_free"] for r in rows if r.get("sys")]
    heap_min = [r["sys"]["heap_min"] for r in rows if r.get("sys")]
    ms = sorted(c["ms"] for c in cmds if c.get("ok"))
    print(f"{len(rows)} samples over {hours:.1f} h")
    print(f"not fully connected in {len(offline)} samples")
    print(f"bridge reboots: {reboots}; firmware: {sorted({r.get('fw') for r in rows if r.get('fw')})}")
    if heap:
        print(f"free heap: first {heap[0]}, last {heap[-1]}, lowest ever {min(heap_min)}")
    if cmds:
        print(f"commands: {len(cmds) - len(bad)}/{len(cmds)} ok", end="")
        print(f", median {ms[len(ms) // 2]} ms, max {ms[-1]} ms" if ms else "")
    for c in bad[:5]:
        print("  failed:", c.get("error"))
    if any("viewer_drops" in r for r in rows):
        print(f"viewer connection drops: {rows[-1].get('viewer_drops', 0)}")
    rssi = [r["rssi"] for r in rows if r.get("rssi")]
    if rssi:
        print(f"Wi-Fi signal: {min(rssi)} to {max(rssi)} dBm")


def main() -> None:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    url, password = _defaults()
    p.add_argument("--url", default=url, help=f"server (default {url})")
    p.add_argument("--password", default=password or "dev-password")
    p.add_argument("--link", default="soak", help="label of the access link to use (default soak)")
    p.add_argument("--hours", type=float, default=12)
    p.add_argument("--out", default="data/dev/soak.jsonl")
    p.add_argument("--summary", metavar="FILE")
    args = p.parse_args()
    if args.summary:
        summary(args.summary)
    else:
        asyncio.run(run(args))


if __name__ == "__main__":
    main()
