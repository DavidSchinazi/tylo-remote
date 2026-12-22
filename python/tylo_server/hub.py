"""Relays state from devices (ESP32 bridges) to browsers, and commands back. See docs/messages.md.

Privacy: the server only holds sauna state while someone is watching (a phone or the admin with
the app open). It tells each bridge with a "watch" message; while nobody watches, bridges send no
state, the server drops any that arrives anyway, and it forgets what it had.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import time
import uuid
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

from starlette.websockets import WebSocket

from .store import AuditLog
from .webapp import PROTOCOL

log = logging.getLogger("tylo.hub")

COMMAND_TIMEOUT_S = 10


class CommandError(ValueError):
    pass


def validate_command(op: str, value: Any) -> Any:
    """Returns the normalised value, or raises CommandError."""

    def number(lo: float, hi: float) -> float:
        if isinstance(value, bool) or not isinstance(value, (int, float)) or not lo <= value <= hi:
            raise CommandError(f"{op} needs a number between {lo} and {hi}")
        return value

    if op == "set_mode":
        if value not in ("on", "off", "standby"):
            raise CommandError("set_mode needs on, off or standby")
        return value
    if op == "set_temp":
        return round(float(number(30, 130)), 1)
    if op == "set_bath_time":
        return int(number(1, 720))
    if op == "set_light":
        if not isinstance(value, bool):
            raise CommandError("set_light needs true or false")
        return value
    if op == "start_favorite":
        return int(number(0, 7))
    if op == "save_favorite":
        if not isinstance(value, dict):
            raise CommandError("save_favorite needs an object")
        name = value.get("name", "")
        if not isinstance(name, str) or len(name) > 20:
            raise CommandError("favorite name must be at most 20 characters")
        fav = {
            "index": int(validate_command("start_favorite", value.get("index"))),
            "name": name,
            "t_set": validate_command("set_temp", value.get("t_set")),
            "bath_time_min": validate_command("set_bath_time", value.get("bath_time_min")),
            "light": validate_command("set_light", bool(value.get("light", False))),
        }
        return fav
    if op == "refresh":
        return None
    raise CommandError(f"unknown operation {op!r}")


@dataclass
class Device:
    name: str
    ws: WebSocket | None = None
    state: dict | None = None
    panel: dict | None = None
    fw: str | None = None
    rssi: int | None = None
    sys: dict | None = None  # Bridge health: uptime_s, heap_free, heap_min, reset_reason.
    ota: dict | None = None
    connected_since: float | None = None
    last_seen: float | None = None

    @property
    def online(self) -> bool:
        return self.ws is not None

    def forget(self) -> None:
        """Drops everything the bridge reported about the sauna and itself."""
        self.state = self.panel = self.rssi = self.sys = None

    def to_json(self) -> dict:
        return {
            "type": "state",
            "device": self.name,
            "online": self.online,
            "state": self.state,
            "panel": self.panel,
            "fw": self.fw,
            "rssi": self.rssi,
            "sys": self.sys,
            "ota": self.ota,
            "last_seen": self.last_seen,
        }


@dataclass(eq=False)
class Client:
    ws: WebSocket
    who: str
    role: str  # "regular" | "admin"
    token: str | None = None  # Access-link token, re-checked so revocation takes effect immediately.
    since: float = field(default_factory=time.monotonic)


@dataclass
class Pending:
    client: Client
    client_id: Any
    device: str
    op: str
    value: Any
    timer: asyncio.TimerHandle | None = None


@dataclass
class Hub:
    audit: AuditLog
    app_version: Callable[[], str] = lambda: ""  # The web app's version, sent in the hello.
    devices: dict[str, Device] = field(default_factory=dict)
    clients: set[Client] = field(default_factory=set)
    pending: dict[str, Pending] = field(default_factory=dict)

    @property
    def watched(self) -> bool:
        return bool(self.clients)

    async def _tell_devices_watch(self) -> None:
        on = self.watched
        for dev in self.devices.values():
            if not on:
                dev.forget()
            if dev.ws is not None:
                await self.send_to_device(dev.name, {"type": "watch", "on": on})

    def device(self, name: str) -> Device:
        if name not in self.devices:
            self.devices[name] = Device(name=name)
        return self.devices[name]

    # -- devices --------------------------------------------------------------------------------

    async def device_connected(self, name: str, ws: WebSocket) -> None:
        dev = self.device(name)
        if dev.ws is not None:
            log.info("device %s reconnected; closing the old socket", name)
            with contextlib.suppress(Exception):
                await dev.ws.close(code=4000)
        dev.ws = ws
        dev.connected_since = dev.last_seen = time.time()
        if dev.ota and dev.ota.get("status") == "requested":
            # The request went to a connection that was already dead (the bridge had silently
            # dropped off and is only now back): it never started.
            dev.ota = {**dev.ota, "status": "failed", "detail": "the bridge reconnected before starting; try again"}
        self.audit.write("device_connected", device=name)
        await self.send_to_device(name, {"type": "watch", "on": self.watched})
        await self.broadcast(dev.to_json())

    async def device_disconnected(self, name: str, ws: WebSocket) -> None:
        dev = self.device(name)
        if dev.ws is not ws:
            return
        dev.ws = None
        dev.panel = None
        self.audit.write("device_disconnected", device=name)
        for sid, p in list(self.pending.items()):
            if p.device == name:
                await self._finish(sid, False, "bridge disconnected")
        await self.broadcast(dev.to_json())

    async def device_message(self, name: str, msg: dict) -> None:
        dev = self.device(name)
        dev.last_seen = time.time()
        kind = msg.get("type")
        if kind == "state":
            if not self.watched:
                return  # Nobody asked for it (an older bridge, or a message already in flight).
            for key in ("state", "panel", "fw", "rssi", "sys"):
                if key in msg:
                    setattr(dev, key, msg[key])
            await self.broadcast(dev.to_json())
        elif kind == "ack":
            await self._finish(str(msg.get("id")), bool(msg.get("ok")), msg.get("error"))
        elif kind == "ota_status":
            dev.ota = {k: msg.get(k) for k in ("status", "version", "detail", "progress")}
            if msg.get("status") in ("failed", "done", "rebooting"):
                self.audit.write("ota_status", device=name, **{k: v for k, v in dev.ota.items() if v is not None})
            await self.broadcast(dev.to_json(), admin_only=False)
        elif kind == "hello":
            dev.fw = msg.get("fw", dev.fw)
            ota = dev.ota or {}
            if ota.get("status") in ("requested", "starting", "downloading", "rebooting") and dev.fw == ota.get("version"):
                dev.ota = {**ota, "status": "done", "detail": None, "progress": None}
                self.audit.write("ota_status", device=name, status="done", version=dev.fw)
            elif ota.get("status") == "rebooting" and dev.fw != ota.get("version"):
                # It rebooted into the new image, which never got far enough to keep itself.
                detail = f"the bridge rolled back to {dev.fw}"
                dev.ota = {**ota, "status": "failed", "detail": detail, "progress": None}
                self.audit.write("ota_status", device=name, status="failed", version=ota.get("version"), detail=detail)
            await self.broadcast(dev.to_json())
        elif kind == "log":
            log.info("[%s] %s", name, msg.get("msg"))
        else:
            log.debug("device %s sent unknown message type %r", name, kind)

    async def send_to_device(self, name: str, msg: dict) -> bool:
        dev = self.devices.get(name)
        if not dev or not dev.ws:
            return False
        try:
            await dev.ws.send_json(msg)
            return True
        except Exception as e:  # noqa: BLE001
            log.warning("send to %s failed: %s", name, e)
            return False

    # -- clients --------------------------------------------------------------------------------

    async def client_connected(self, client: Client) -> None:
        first = not self.watched
        self.clients.add(client)
        self.audit.write("client_connected", who=client.who, role=client.role)
        if first:
            await self._tell_devices_watch()
        await client.ws.send_json(
            {
                "type": "hello",
                "protocol": PROTOCOL,
                "app": self.app_version(),
                "role": client.role,
                "who": client.who,
                "devices": sorted(self.devices),
            }
        )
        for dev in self.devices.values():
            await client.ws.send_json(dev.to_json())

    async def client_disconnected(self, client: Client) -> None:
        await self._drop_client(client)

    async def _drop_client(self, client: Client) -> None:
        """Forgets a client (idempotent), and tells the bridges if nobody is left watching."""
        if client not in self.clients:
            return
        self.clients.discard(client)
        self.audit.write(
            "client_disconnected", who=client.who, role=client.role, duration_s=round(time.monotonic() - client.since)
        )
        if not self.watched:
            await self._tell_devices_watch()

    async def client_command(self, client: Client, msg: dict) -> None:
        client_id = msg.get("id")
        op = str(msg.get("op", ""))
        device = msg.get("device") or (sorted(self.devices)[0] if self.devices else "")
        try:
            value = validate_command(op, msg.get("value"))
        except CommandError as e:
            await client.ws.send_json({"type": "ack", "id": client_id, "ok": False, "error": str(e)})
            return
        sid = uuid.uuid4().hex[:12]
        pending = Pending(client=client, client_id=client_id, device=device, op=op, value=value)
        self.pending[sid] = pending
        if not await self.send_to_device(device, {"type": "cmd", "id": sid, "op": op, "value": value}):
            await self._finish(sid, False, "sauna bridge is offline")
            return
        loop = asyncio.get_running_loop()
        pending.timer = loop.call_later(COMMAND_TIMEOUT_S, lambda: asyncio.ensure_future(self._finish(sid, False, "timed out")))

    async def _finish(self, sid: str, ok: bool, error: str | None) -> None:
        p = self.pending.pop(sid, None)
        if p is None:
            return
        if p.timer:
            p.timer.cancel()
        self.audit.write(
            "command", who=p.client.who, device=p.device, op=p.op, value=p.value, ok=ok, **({"error": error} if error else {})
        )
        with contextlib.suppress(Exception):
            await p.client.ws.send_json({"type": "ack", "id": p.client_id, "ok": ok, "error": error})

    async def broadcast(self, msg: dict, admin_only: bool = False) -> None:
        for client in list(self.clients):
            if admin_only and client.role != "admin":
                continue
            try:
                await client.ws.send_json(msg)
            except Exception:  # noqa: BLE001
                await self._drop_client(client)

    async def kick_tokens(self, valid_tokens: set[str]) -> None:
        """Closes client sockets whose access link was revoked or deleted."""
        for client in list(self.clients):
            if client.role == "regular" and client.token not in valid_tokens:
                with contextlib.suppress(Exception):
                    await client.ws.close(code=4003)
                await self._drop_client(client)
