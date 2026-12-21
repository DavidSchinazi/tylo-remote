"""A fake Tylö Elite panel for development and testing.

It broadcasts announcements, answers announcement requests, accepts logins (optionally checking a
PIN), echoes keepalives, applies commands and simulates a heating sauna. Point the official app, the
`tylo` CLI, the Python bridge or the ESP32 at it.

With --record FILE every datagram is appended to FILE as JSON lines, which is how we capture what the
official app sends.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import logging
import random
import time
import uuid
from dataclasses import dataclass, field

from . import messages as m
from .client import _Proto, _udp_socket

log = logging.getLogger("tylo.emulator")

EPOCH_2000 = 946684800  # Unix time of 2000-01-01T00:00:00Z


@dataclass
class Session:
    addr: tuple[str, int]
    last_rx: float
    alive: bool = True


@dataclass
class Sauna:
    """Very small thermal model of a sauna room."""

    mode: int = m.STATE_OFF
    t_cur: float = 21.0
    t_set: float = 80.0
    t_min: float = 40.0
    t_max: float = 110.0
    light: bool = False
    bath_time_min: int = 90
    max_bath_time_min: int = 360
    run_time_left_min: int | None = None
    ambient: float = 21.0
    standby_offset: float = 20.0
    favorites: dict[int, m.Favorite] = field(default_factory=dict)
    errors: dict[int, dict] = field(default_factory=dict)
    _run_started: float | None = None

    def tick(self, dt_s: float, speed: float) -> None:
        dt_min = dt_s * speed / 60
        target = None
        if self.mode == m.STATE_ON:
            target = self.t_set
        elif self.mode == m.STATE_STANDBY:
            target = self.t_set - self.standby_offset
        if target is not None and self.t_cur < target:
            self.t_cur = min(target, self.t_cur + 2.0 * dt_min)  # ~2 °C per minute when heating.
        else:
            floor = target if target is not None else self.ambient
            self.t_cur = max(floor, self.t_cur - (self.t_cur - self.ambient) * 0.02 * dt_min)
        if self.mode in (m.STATE_ON, m.STATE_STANDBY) and self._run_started is not None:
            elapsed_min = (time.monotonic() - self._run_started) * speed / 60
            self.run_time_left_min = max(0, self.bath_time_min - int(elapsed_min))
            if self.run_time_left_min == 0:
                log.info("bath time over; switching off")
                self.set_mode(m.STATE_OFF)

    def set_mode(self, mode: int) -> None:
        if mode == self.mode:
            return
        self.mode = mode
        if mode in (m.STATE_ON, m.STATE_STANDBY):
            self._run_started = self._run_started or time.monotonic()
            self.run_time_left_min = self.bath_time_min
        else:
            self._run_started = None
            self.run_time_left_min = None


class PanelEmulator:
    def __init__(
        self,
        name: str = "Emulated Sauna",
        system_id: str | None = None,
        pin: str | None = None,
        control_port: int = 0,
        door_switch: bool = True,
        fahrenheit: bool = False,
        speed: float = 1.0,
        announce_interval: float = 3.0,
        discovery_port: int = m.DISCOVERY_PORT,
        announce_request_port: int = m.ANNOUNCE_REQUEST_PORT,
        broadcast: bool = True,
        record_path: str | None = None,
        max_sessions: int = 4,
    ):
        self.name = name
        self.system_id = system_id or str(uuid.uuid4())
        self.pin = pin or None
        self.control_port_wanted = control_port
        self.door_switch = door_switch
        self.fahrenheit = fahrenheit
        self.speed = speed
        self.announce_interval = announce_interval
        self.discovery_port = discovery_port
        self.announce_request_port = announce_request_port
        self.broadcast = broadcast
        self.max_sessions = max_sessions
        self.keepalive_timeout_s = 10
        self.lost_timeout_s = 30
        self.sauna = Sauna()
        self.sauna.favorites = {
            0: m.Favorite(index=0, name="Evening", t_set=80, bath_time_min=120, light=True),
            1: m.Favorite(index=1, name="Quick", t_set=70, bath_time_min=45, light=True),
        }
        # One weekly program: Fridays 18:00, ready at, 85 °C for 2 h (time is panel-local, ms since 2000).
        friday_18 = (6 * 86400 + 18 * 3600) * 1000  # 2000-01-01 was a Saturday; +6 days is a Friday.
        self.calendar = {
            22 + 4 * 6: m.CalendarProgram(
                index=22 + 4 * 6, activation_time=friday_18, bath_time_min=120, t_set=85, weekly=True, ready_at=True
            )
        }
        self.sessions: dict[tuple[str, int], Session] = {}
        self._record = open(record_path, "a") if record_path else None  # noqa: SIM115
        self._ctrl: asyncio.DatagramTransport | None = None
        self._areq: asyncio.DatagramTransport | None = None
        self._tasks: list[asyncio.Task] = []
        self.control_port = 0

    # -- lifecycle ------------------------------------------------------------------------------

    async def start(self) -> None:
        loop = asyncio.get_running_loop()
        port = self.control_port_wanted or random.randint(30000, 60000)
        self._ctrl, _ = await loop.create_datagram_endpoint(lambda: _Proto(self._on_control), sock=_udp_socket(port))
        self.control_port = self._ctrl.get_extra_info("sockname")[1]
        try:
            sock = _udp_socket(self.announce_request_port, reuse=True)
            self._areq, _ = await loop.create_datagram_endpoint(lambda: _Proto(self._on_announce_request), sock=sock)
        except OSError as e:
            log.warning("cannot listen for announcement requests on %d: %s", self.announce_request_port, e)
        log.info(
            "emulated panel %r (%s) on control port %d, PIN %s",
            self.name,
            self.system_id,
            self.control_port,
            "set" if self.pin else "none",
        )
        self._tasks = [asyncio.create_task(self._announce_loop()), asyncio.create_task(self._physics_loop())]

    async def stop(self) -> None:
        for t in self._tasks:
            t.cancel()
        for t in (self._ctrl, self._areq):
            if t:
                t.close()
        if self._record:
            self._record.close()

    # -- I/O ------------------------------------------------------------------------------------

    def _rec(self, direction: str, data: bytes, addr: tuple[str, int]) -> None:
        if self._record:
            self._record.write(
                json.dumps({"t": time.time(), "dir": direction, "peer": f"{addr[0]}:{addr[1]}", "hex": data.hex()}) + "\n"
            )
            self._record.flush()

    def _send(self, data: bytes, addr: tuple[str, int]) -> None:
        self._rec("tx", data, addr)
        assert self._ctrl is not None
        self._ctrl.sendto(data, addr)

    def announcement(self) -> bytes:
        return m.Announcement(
            system_id=self.system_id,
            port=self.control_port,
            brand=40,
            board_type=37,
            system_type=20,
            name=self.name,
            clear_text_login=True,
        ).encode()

    async def _announce_loop(self) -> None:
        while True:
            data = self.announcement()
            targets = [("127.0.0.1", self.discovery_port)]
            if self.broadcast:
                targets.append(("255.255.255.255", self.discovery_port))
            for target in targets:
                try:
                    self._send(data, target)
                except OSError as e:
                    log.debug("announce to %s failed: %s", target, e)
            await asyncio.sleep(self.announce_interval)

    def _on_announce_request(self, data: bytes, addr: tuple[str, int]) -> None:
        self._rec("rx-areq", data, addr)
        if m.parse_announcement_request(data) is None:
            return
        log.debug("announcement request from %s", addr)
        self._send(self.announcement(), addr)

    def _on_control(self, data: bytes, addr: tuple[str, int]) -> None:
        self._rec("rx", data, addr)
        try:
            msg = m.parse_external_to_sauna(data)
        except ValueError as e:
            log.warning("bad datagram from %s: %s", addr, e)
            return
        now = time.monotonic()
        if msg.connect is not None:
            self._handle_connect(msg.connect, addr, now)
            return
        session = self.sessions.get(addr)
        if session is None or not session.alive:
            self._send(m.PanelMessageBuilder().no_connection().to_bytes(), addr)
            return
        session.last_rx = now
        if msg.disconnect:
            log.info("client %s disconnected", addr)
            del self.sessions[addr]
            return
        if msg.keep_alive_seq is not None:
            self._send(m.PanelMessageBuilder().keep_alive(msg.keep_alive_seq).to_bytes(), addr)
        if m.CMD_SEND_STATE in msg.general_commands:
            self._send(self.full_state(), addr)
        changed = False
        if msg.state is not None:
            log.info("%s: set state %s", addr, m.STATE_NAMES.get(msg.state, msg.state))
            if msg.state in (m.STATE_OFF, m.STATE_ON, m.STATE_STANDBY):
                self.sauna.set_mode(msg.state)
                changed = True
        for key, value in msg.integers:
            changed = True
            if key == m.REQ_TARGET_TEMPERATURE:
                self.sauna.t_set = min(self.sauna.t_max, max(self.sauna.t_min, m.wire_to_c(value)))
                log.info("%s: target temperature %.1f", addr, self.sauna.t_set)
            elif key == m.REQ_BATH_TIME:
                self.sauna.bath_time_min = min(self.sauna.max_bath_time_min, max(1, value))
                if self.sauna._run_started is not None:
                    self.sauna._run_started = time.monotonic()
                    self.sauna.run_time_left_min = self.sauna.bath_time_min
                log.info("%s: bath time %d min", addr, self.sauna.bath_time_min)
            elif key == m.REQ_START_FAVORITE:
                fav = self.sauna.favorites.get(value)
                log.info("%s: start favorite %d (%s)", addr, value, fav.name if fav else "missing")
                if fav:
                    self.sauna.t_set = fav.t_set or self.sauna.t_set
                    self.sauna.bath_time_min = fav.bath_time_min or self.sauna.bath_time_min
                    if fav.light is not None:
                        self.sauna.light = fav.light
                    self.sauna.set_mode(m.STATE_ON)
            else:
                log.info("%s: unhandled integer key %d = %d", addr, key, value)
        for key, value in msg.booleans:
            if key == m.BOOL_LIGHT:
                self.sauna.light = value
                changed = True
                log.info("%s: light %s", addr, value)
        for fav in msg.favorites:
            changed = True
            if fav.valid:
                self.sauna.favorites[fav.index] = fav
            else:
                self.sauna.favorites.pop(fav.index, None)
            log.info("%s: favorite %d %s", addr, fav.index, "saved" if fav.valid else "deleted")
            self._broadcast_to_sessions(m.PanelMessageBuilder().favorite(fav).to_bytes())
        if changed:
            self._broadcast_to_sessions(self.dynamic_state())

    def _handle_connect(self, req: dict, addr: tuple[str, int], now: float) -> None:
        log.info("connect from %s profile=%s app=%r pin=%s", addr, req["profile"], req["app"], "given" if req["pin"] else "none")
        b = m.PanelMessageBuilder()
        status = m.CONNECT_ACCEPTED
        if self.pin and req["pin"] != self.pin:
            status = m.CONNECT_REJECTED_PIN
        elif not self.door_switch:
            status = m.CONNECT_REJECTED_DOOR_SWITCH
        elif addr not in self.sessions and len(self.sessions) >= self.max_sessions:
            status = m.CONNECT_REJECTED
        b.connect_reply(
            status,
            self.system_id,
            keepalive_timeout_s=self.keepalive_timeout_s,
            lost_timeout_s=self.lost_timeout_s,
            name=self.name,
        )
        self._send(b.to_bytes(), addr)
        if status == m.CONNECT_ACCEPTED:
            self.sessions[addr] = Session(addr=addr, last_rx=now)
            self._send(self.full_state(), addr)
        else:
            log.info("rejected %s: %s", addr, m.CONNECT_STATUS_NAMES[status])

    def _panel_time_ms(self) -> int:
        return int((time.time() - EPOCH_2000) * 1000)

    def dynamic_state(self) -> bytes:
        s = self.sauna
        b = m.PanelMessageBuilder()
        b.state(s.mode, self._panel_time_ms())
        b.integer(m.VAL_TARGET_TEMPERATURE, m.c_to_wire(s.t_set))
        b.integer(m.VAL_BATH_TIME, s.bath_time_min)
        if s.run_time_left_min is not None:
            b.integer(m.VAL_RUN_TIME_LEFT, s.run_time_left_min)
        b.boolean(m.BOOL_LIGHT, s.light)
        b.integer(m.VAL_EXTERNAL_TEMPERATURE, m.c_to_wire(s.t_cur))
        b.presented_temperature(m.c_to_wire(s.t_cur))
        return b.to_bytes()

    def full_state(self) -> bytes:
        s = self.sauna
        b = m.PanelMessageBuilder()
        b.user_settings(m.UNIT_FAHRENHEIT if self.fahrenheit else m.UNIT_CELSIUS)
        b.integer(m.VAL_LOWER_LIMIT_TEMPERATURE, m.c_to_wire(s.t_min))
        b.integer(m.VAL_UPPER_LIMIT_TEMPERATURE, m.c_to_wire(s.t_max))
        b.integer(m.VAL_MAX_BATH_TIME, s.max_bath_time_min)
        b.boolean(m.BOOL_DOOR_SWITCH_CONNECTED, self.door_switch)
        for i in range(m.NUM_FAVORITES):
            b.favorite(s.favorites.get(i) or m.Favorite(index=i, valid=False))
        for prog in self.calendar.values():
            b.calendar(prog)
        for idx, err in s.errors.items():
            b.error(idx, err["code"], err["raise_time"], err.get("acknowledged", False))
        return b.to_bytes() + self.dynamic_state()

    def _broadcast_to_sessions(self, data: bytes) -> None:
        for addr, session in list(self.sessions.items()):
            if session.alive:
                self._send(data, addr)

    def raise_error(self, code: int) -> None:
        idx = len(self.sauna.errors)
        self.sauna.errors[idx] = {"code": code, "raise_time": self._panel_time_ms(), "acknowledged": False}
        b = m.PanelMessageBuilder().error(idx, code, self.sauna.errors[idx]["raise_time"])
        self._broadcast_to_sessions(b.to_bytes())

    async def _physics_loop(self) -> None:
        last = time.monotonic()
        last_pushed: tuple | None = None
        while True:
            await asyncio.sleep(1)
            now = time.monotonic()
            self.sauna.tick(now - last, self.speed)
            last = now
            for addr, session in list(self.sessions.items()):
                if now - session.last_rx > self.lost_timeout_s:
                    log.info("session %s timed out", addr)
                    del self.sessions[addr]
            s = self.sauna
            snapshot = (s.mode, round(s.t_cur), s.run_time_left_min, s.light, s.t_set, s.bath_time_min)
            if snapshot != last_pushed:
                last_pushed = snapshot
                self._broadcast_to_sessions(self.dynamic_state())


def main() -> None:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--name", default="Emulated Sauna")
    p.add_argument("--system-id", help="UUID to announce (default: random)")
    p.add_argument("--pin", help="require this 4-digit PIN (default: no PIN)")
    p.add_argument("--port", type=int, default=0, help="control port (default: random, like the real panel)")
    p.add_argument("--no-door-switch", action="store_true", help="reject logins with 'no door switch'")
    p.add_argument("--fahrenheit", action="store_true")
    p.add_argument("--speed", type=float, default=10.0, help="simulation speed multiplier (default 10)")
    p.add_argument("--no-broadcast", action="store_true", help="only announce to 127.0.0.1")
    p.add_argument("--error", type=int, action="append", default=[], help="raise this error code at start")
    p.add_argument("--record", help="append every datagram to this JSON-lines file")
    p.add_argument("-v", "--verbose", action="store_true")
    args = p.parse_args()
    logging.basicConfig(level=logging.DEBUG if args.verbose else logging.INFO, format="%(asctime)s %(name)s %(message)s")

    async def run() -> None:
        emu = PanelEmulator(
            name=args.name,
            system_id=args.system_id,
            pin=args.pin,
            control_port=args.port,
            door_switch=not args.no_door_switch,
            fahrenheit=args.fahrenheit,
            speed=args.speed,
            broadcast=not args.no_broadcast,
            record_path=args.record,
        )
        await emu.start()
        for code in args.error:
            emu.raise_error(code)
        await asyncio.Event().wait()

    try:
        asyncio.run(run())
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
