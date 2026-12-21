#!/usr/bin/env python3
"""Long-running check of a bridge against a local dev server (make dev or make dev-hw).

Every minute it records the bridge's connection, firmware, signal and health; every 10 minutes it
toggles the light through the server like a browser would, and records whether and how fast the
command came back. One JSON line per sample. `--summary` prints what happened.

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


async def run(args: argparse.Namespace) -> None:
    base = args.url.rstrip("/")
    ws_url = base.replace("http", "ws", 1) + "/ws/client"
    links = [li for li in status(base, args.password)["links"] if not li["revoked"]]
    token = links[0]["url"].rstrip("/").split("/a/")[1]
    end = time.time() + args.hours * 3600
    n = 0
    light = False
    with open(args.out, "a") as out:
        while time.time() < end:
            sample: dict = {"t": round(time.time())}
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
    rssi = [r["rssi"] for r in rows if r.get("rssi")]
    if rssi:
        print(f"Wi-Fi signal: {min(rssi)} to {max(rssi)} dBm")


def main() -> None:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--url", default="http://127.0.0.1:8780")
    p.add_argument("--password", default="dev-password")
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
