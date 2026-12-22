"""`tylo-bridge`: the ESP32's job, in Python. Connects a panel (or the emulator) to the relay server.

It keeps a panel session alive with TyloClient, and a WebSocket to the server's /ws/device endpoint
authenticated with the device token. Useful for development and as a fallback on installation day.

  tylo-bridge --server ws://127.0.0.1:8780 --token <device token> [--host <panel ip>] [--pin 1234]
  tylo-bridge --config config.local.yaml --device sauna1 [--server ...]
"""

from __future__ import annotations

import argparse
import asyncio
import json
import logging
import time

import websockets

from . import messages as m
from .client import TyloClient

log = logging.getLogger("tylo.bridge")

VERSION = "py-bridge"


def apply_command(client: TyloClient, op: str, value) -> str | None:
    """Sends a validated command to the panel. Returns an error string or None."""
    if not client.connected:
        return "sauna panel is not connected"
    if op == "set_mode":
        client.set_mode(value)
    elif op == "set_temp":
        client.set_temperature(float(value))
    elif op == "set_bath_time":
        client.set_bath_time(int(value))
    elif op == "set_light":
        client.set_light(bool(value))
    elif op == "start_favorite":
        client.start_favorite(int(value))
    elif op == "save_favorite":
        client.save_favorite(
            m.Favorite(
                index=int(value["index"]),
                name=value["name"],
                t_set=float(value["t_set"]),
                bath_time_min=int(value["bath_time_min"]),
                light=bool(value["light"]),
            )
        )
    elif op == "refresh":
        client.request_state()
    else:
        return f"unsupported operation {op}"
    return None


class Bridge:
    def __init__(self, client: TyloClient, server: str, token: str):
        self.client = client
        self.url = server.rstrip("/") + "/ws/device"
        self.token = token
        self._ws = None
        self._dirty = asyncio.Event()
        self._watched = False  # Sends state only while the server says someone is watching.

    def _snapshot(self) -> dict:
        return {"type": "state", "state": self.client.state.to_json(), "panel": self.client.status.to_json(), "fw": VERSION}

    async def run(self) -> None:
        self.client.on_state = lambda _s: self._dirty.set()
        self.client.on_status = lambda _s: self._dirty.set()
        await self.client.start()
        backoff = 1.0
        while True:
            try:
                async with websockets.connect(
                    self.url, additional_headers={"Authorization": f"Bearer {self.token}"}, ping_interval=30
                ) as ws:
                    log.info("connected to %s", self.url)
                    backoff = 1.0
                    self._ws = ws
                    self._watched = False
                    await ws.send(json.dumps({"type": "hello", "fw": VERSION}))
                    await asyncio.gather(self._pump_state(ws), self._read(ws))
            except (OSError, websockets.WebSocketException) as e:
                log.warning("server connection lost: %s; retrying in %.0fs", e, backoff)
            self._ws = None
            await asyncio.sleep(backoff)
            backoff = min(backoff * 2, 60)

    async def _pump_state(self, ws) -> None:
        last_sent = 0.0
        while True:
            try:
                await asyncio.wait_for(self._dirty.wait(), 60)
            except TimeoutError:
                pass
            self._dirty.clear()
            if not self._watched:
                continue
            # Coalesce bursts of updates (e.g. full state after login) into one message.
            await asyncio.sleep(max(0.0, 0.2 - (time.monotonic() - last_sent)))
            await ws.send(json.dumps(self._snapshot()))
            last_sent = time.monotonic()

    async def _read(self, ws) -> None:
        async for raw in ws:
            try:
                msg = json.loads(raw)
            except json.JSONDecodeError:
                continue
            if msg.get("type") == "watch":
                self._watched = bool(msg.get("on"))
                if self._watched:
                    self._dirty.set()  # Whoever started watching needs the state now.
            elif msg.get("type") == "cmd":
                error = apply_command(self.client, msg.get("op"), msg.get("value"))
                await ws.send(json.dumps({"type": "ack", "id": msg.get("id"), "ok": error is None, "error": error}))
            elif msg.get("type") == "ota":
                await ws.send(
                    json.dumps(
                        {
                            "type": "ota_status",
                            "status": "failed",
                            "version": msg.get("version"),
                            "detail": "the Python bridge cannot update itself",
                        }
                    )
                )


def main() -> None:
    p = argparse.ArgumentParser(prog="tylo-bridge", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--config", help="read server URL, token and PIN from this config.local.yaml")
    p.add_argument("--device", default=None, help="device name in the config (default: the first one)")
    p.add_argument("--server", help="server base URL, ws:// or wss:// (default from --config)")
    p.add_argument("--token", help="device token (default from --config)")
    p.add_argument("--host", help="panel IP (default: discover)")
    p.add_argument("--pin", help="panel PIN (default from --config, else none)")
    p.add_argument("--profile", type=int, default=m.PROFILE_SMART_PHONE_APP)
    p.add_argument("-v", "--verbose", action="store_true")
    args = p.parse_args()
    logging.basicConfig(level=logging.DEBUG if args.verbose else logging.INFO, format="%(asctime)s %(name)s %(message)s")

    server, token, pin = args.server, args.token, args.pin
    if args.config:
        from .config_tool import load_config

        cfg = load_config(args.config)
        name = args.device or next(iter(cfg["devices"]))
        dev = cfg["devices"][name]
        token = token or dev["token"]
        pin = pin if pin is not None else (dev.get("pin") or None)
        server = server or f"wss://{cfg['server']['domain']}"
    if not server or not token:
        p.error("need --server and --token, or --config")
    client = TyloClient(host=args.host, pin=pin, profile=args.profile)
    try:
        asyncio.run(Bridge(client, server, token).run())
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
