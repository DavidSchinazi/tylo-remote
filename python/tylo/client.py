"""Asyncio client for a Tylö Elite panel: discovery, login, keepalive, state tracking and commands."""

from __future__ import annotations

import asyncio
import contextlib
import logging
import socket
import time
from collections.abc import Callable
from dataclasses import dataclass

from . import messages as m
from .state import SaunaState

log = logging.getLogger("tylo.client")

DEFAULT_KEEPALIVE_S = 10
DEFAULT_LOST_S = 30


def _udp_socket(port: int = 0, reuse: bool = False) -> socket.socket:
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM, socket.IPPROTO_UDP)
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
    if reuse:
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        if hasattr(socket, "SO_REUSEPORT"):
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEPORT, 1)
    sock.bind(("0.0.0.0", port))
    sock.setblocking(False)
    return sock


class _Proto(asyncio.DatagramProtocol):
    def __init__(self, on_datagram: Callable[[bytes, tuple[str, int]], None]):
        self._on_datagram = on_datagram

    def datagram_received(self, data: bytes, addr: tuple[str, int]) -> None:
        self._on_datagram(data, addr)

    def error_received(self, exc: Exception) -> None:
        log.debug("socket error: %s", exc)


@dataclass
class ClientStatus:
    phase: str = "discovering"  # discovering | connecting | connected | rejected
    panel_ip: str | None = None
    panel_port: int | None = None
    system_id: str | None = None
    last_reject: str | None = None
    last_rx: float | None = None

    def to_json(self) -> dict:
        return {
            "phase": self.phase,
            "panel_ip": self.panel_ip,
            "panel_port": self.panel_port,
            "last_reject": self.last_reject,
        }


class TyloClient:
    """Keeps one session with a panel alive and tracks its state.

    host: panel IP, or None to discover it by broadcast.
    pin: four-digit PIN, or None/"" if the panel has none.
    """

    def __init__(
        self,
        host: str | None = None,
        pin: str | None = None,
        profile: int = m.PROFILE_SMART_PHONE_APP,
        system_id: str | None = None,
        discovery_port: int = m.DISCOVERY_PORT,
        announce_request_port: int = m.ANNOUNCE_REQUEST_PORT,
        listen_broadcasts: bool = True,
        app_version: str | None = None,
    ):
        self.host = host
        self.pin = pin or None
        self.profile = profile
        self.wanted_system_id = system_id
        self.discovery_port = discovery_port
        self.announce_request_port = announce_request_port
        self.listen_broadcasts = listen_broadcasts
        self.app_version = app_version
        self.state = SaunaState()
        self.status = ClientStatus()
        self.on_state: Callable[[dict], None] | None = None
        self.on_status: Callable[[dict], None] | None = None
        self.on_raw: Callable[[str, bytes, tuple[str, int]], None] | None = None
        self.announcements: dict[str, tuple[m.Announcement, str]] = {}
        self._ctrl: asyncio.DatagramTransport | None = None
        self._disc: asyncio.DatagramTransport | None = None
        self._task: asyncio.Task | None = None
        self._wake = asyncio.Event()
        self._connect_reply: asyncio.Future | None = None
        self._keepalive_s = DEFAULT_KEEPALIVE_S
        self._lost_s = DEFAULT_LOST_S
        self._seq = 0
        self._stopping = False

    # -- lifecycle ------------------------------------------------------------------------------

    async def start(self) -> None:
        loop = asyncio.get_running_loop()
        self._ctrl, _ = await loop.create_datagram_endpoint(
            lambda: _Proto(lambda d, a: self._on_datagram("ctrl", d, a)), sock=_udp_socket()
        )
        if self.listen_broadcasts:
            try:
                sock = _udp_socket(self.discovery_port, reuse=True)
                self._disc, _ = await loop.create_datagram_endpoint(
                    lambda: _Proto(lambda d, a: self._on_datagram("disc", d, a)), sock=sock
                )
            except OSError as e:
                log.warning(
                    "cannot listen for announcements on %d (%s); using announcement requests only", self.discovery_port, e
                )
        self._task = asyncio.create_task(self._run())

    async def stop(self) -> None:
        self._stopping = True
        if self.status.phase == "connected":
            self._send(m.disconnect_request())
        if self._task:
            self._task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._task
        for t in (self._ctrl, self._disc):
            if t:
                t.close()

    # -- commands -------------------------------------------------------------------------------

    @property
    def connected(self) -> bool:
        return self.status.phase == "connected"

    def send_command(self, payload: bytes) -> bool:
        if not self.connected:
            return False
        self._send(payload)
        return True

    def set_mode(self, mode: str) -> bool:
        return self.send_command(m.set_state(mode))

    def set_temperature(self, celsius: float) -> bool:
        return self.send_command(m.set_target_temperature(celsius))

    def set_bath_time(self, minutes: int) -> bool:
        return self.send_command(m.set_bath_time(minutes))

    def set_light(self, on: bool) -> bool:
        return self.send_command(m.set_light(on))

    def start_favorite(self, index: int) -> bool:
        return self.send_command(m.start_favorite(index))

    def save_favorite(self, fav: m.Favorite) -> bool:
        return self.send_command(m.save_favorite(fav))

    def request_state(self) -> bool:
        return self.send_command(m.send_state_request())

    # -- internals ------------------------------------------------------------------------------

    def _send(self, payload: bytes, addr: tuple[str, int] | None = None) -> None:
        if addr is None:
            if self.status.panel_ip is None or self.status.panel_port is None:
                return
            addr = (self.status.panel_ip, self.status.panel_port)
        if self.on_raw:
            self.on_raw("tx", payload, addr)
        assert self._ctrl is not None
        self._ctrl.sendto(payload, addr)

    def _set_phase(self, phase: str) -> None:
        if self.status.phase != phase:
            log.info("phase: %s -> %s", self.status.phase, phase)
            self.status.phase = phase
            if self.on_status:
                self.on_status(self.status.to_json())

    def _on_datagram(self, which: str, data: bytes, addr: tuple[str, int]) -> None:
        if self.on_raw:
            self.on_raw("rx-" + which, data, addr)
        ip = addr[0]
        if self.host and ip != self.host:
            return
        # Announcements arrive on the discovery socket (broadcast) or the control socket (reply to an
        # AnnouncementRequest). They use field numbers 1..7 while session messages use 2000+, so an
        # announcement parse never succeeds on a session message.
        ann = m.Announcement.parse(data)
        if ann is not None:
            self._on_announcement(ann, ip)
            return
        if which == "disc":
            return
        try:
            update = m.parse_sauna_to_external(data)
        except ValueError as e:
            log.debug("undecodable datagram from %s: %s", addr, e)
            return
        self.status.last_rx = time.monotonic()
        if update.connect_reply is not None and self._connect_reply and not self._connect_reply.done():
            self._connect_reply.set_result(update.connect_reply)
        if update.no_connection:
            log.info("panel reports no connection; reconnecting")
            self._set_phase("connecting")
            self._wake.set()
        if self.state.apply(update) and self.on_state:
            self.on_state(self.state.to_json())

    def _on_announcement(self, ann: m.Announcement, ip: str) -> None:
        self.announcements[ann.system_id] = (ann, ip)
        if self.wanted_system_id and ann.system_id != self.wanted_system_id:
            return
        if self.status.phase == "discovering" or (
            self.status.system_id == ann.system_id and (self.status.panel_port != ann.port or self.status.panel_ip != ip)
        ):
            if self.status.phase != "discovering":
                log.info("panel moved to %s:%d; reconnecting", ip, ann.port)
            self.status.panel_ip = ip
            self.status.panel_port = ann.port
            self.status.system_id = ann.system_id
            self._set_phase("connecting")
            self._wake.set()

    async def _sleep_or_wake(self, seconds: float) -> None:
        self._wake.clear()
        with contextlib.suppress(asyncio.TimeoutError):
            await asyncio.wait_for(self._wake.wait(), seconds)

    async def _run(self) -> None:
        backoff = 1.0
        while not self._stopping:
            phase = self.status.phase
            if phase in ("discovering", "rejected"):
                target = (self.host or "255.255.255.255", self.announce_request_port)
                self._send(m.announcement_request(self.profile), target)
                await self._sleep_or_wake(3 if phase == "discovering" else 30)
                if self.status.phase == "rejected":
                    self._set_phase("connecting")
            elif phase == "connecting":
                ok = await self._login()
                if ok:
                    backoff = 1.0
                else:
                    await asyncio.sleep(backoff)
                    backoff = min(backoff * 2, 30)
            elif phase == "connected":
                await self._sleep_or_wake(max(1.0, self._keepalive_s / 2))
                if self.status.phase != "connected":
                    continue
                silent = time.monotonic() - (self.status.last_rx or 0)
                if silent > self._lost_s:
                    log.warning("no data from panel for %.0fs; rediscovering", silent)
                    self._set_phase("discovering")
                    continue
                self._seq = (self._seq + 1) & 0xFFFFFFFF
                self._send(m.keep_alive(self._seq))

    async def _login(self) -> bool:
        self._connect_reply = asyncio.get_running_loop().create_future()
        self._send(m.connect_request(self.pin, self.profile, app_version=self.app_version))
        try:
            reply: m.ConnectReply = await asyncio.wait_for(self._connect_reply, 3)
        except TimeoutError:
            log.info("no connect reply from %s:%s", self.status.panel_ip, self.status.panel_port)
            # The control port may have changed; listen for a fresh announcement.
            self._set_phase("discovering")
            return False
        if reply.status != m.CONNECT_ACCEPTED:
            log.warning("panel rejected login: %s", reply.status_name)
            self.status.last_reject = reply.status_name
            self._set_phase("rejected")
            return False
        self._keepalive_s = reply.keepalive_timeout_s or DEFAULT_KEEPALIVE_S
        self._lost_s = reply.lost_timeout_s or DEFAULT_LOST_S
        self.status.last_reject = None
        self.status.last_rx = time.monotonic()
        self.state.apply(m.PanelUpdate(connect_reply=reply))
        self._set_phase("connected")
        self._send(m.send_state_request())
        return True
