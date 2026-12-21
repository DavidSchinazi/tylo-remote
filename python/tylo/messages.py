"""Builders and parsers for the Tylö panel messages described in proto/tylo.proto."""

from __future__ import annotations

from dataclasses import dataclass, field

from .pb import Message, Writer

DISCOVERY_PORT = 54377  # Panel broadcasts Announcement here.
ANNOUNCE_REQUEST_PORT = 54378  # Panel listens here for AnnouncementRequest.

# Profiles.
PROFILE_SMART_PHONE_APP = 20
PROFILE_HOME_AUTOMATION = 30

# ExternalToSauna fields.
E2S_CONNECT_REQUEST = 1000
E2S_DISCONNECT_REQUEST = 1001
E2S_KEEP_ALIVE = 1002
E2S_GENERAL_COMMAND = 1040
E2S_INTEGER_VALUE = 1050
E2S_BOOLEAN_VALUE = 1060
E2S_FAVORITE = 1070
E2S_SAUNA_STATE = 1080

# SaunaToExternal fields.
S2E_CONNECT_REPLY = 2000
S2E_NO_CONNECTION = 2001
S2E_KEEP_ALIVE = 2002
S2E_INTEGER_VALUE = 2010
S2E_BOOLEAN_VALUE = 2011
S2E_USER_SETTINGS = 2020
S2E_PRESENTED_VALUE = 2030
S2E_FAVORITE = 2040
S2E_CALENDAR = 2045
S2E_SAUNA_STATE = 2050
S2E_ERROR = 2080

# Connect reply status.
CONNECT_ACCEPTED = 10
CONNECT_REJECTED_PIN = 20
CONNECT_REJECTED_COMPATIBILITY = 21
CONNECT_REJECTED = 22
CONNECT_REJECTED_DOOR_SWITCH = 23
CONNECT_STATUS_NAMES = {
    CONNECT_ACCEPTED: "accepted",
    CONNECT_REJECTED_PIN: "wrong_pin",
    CONNECT_REJECTED_COMPATIBILITY: "incompatible",
    CONNECT_REJECTED: "rejected",
    CONNECT_REJECTED_DOOR_SWITCH: "no_door_switch",
}

# General commands.
CMD_SEND_STATE = 3

# Integer keys, client -> panel.
REQ_TARGET_TEMPERATURE = 10
REQ_BATH_TIME = 14
REQ_START_FAVORITE = 16

# Integer keys, panel -> client.
VAL_TARGET_TEMPERATURE = 10
VAL_EXTERNAL_TEMPERATURE = 12  # Room temperature, unfiltered.
VAL_LOWER_LIMIT_TEMPERATURE = 13
VAL_UPPER_LIMIT_TEMPERATURE = 14
VAL_BATH_TIME = 17
VAL_MAX_BATH_TIME = 18
VAL_RUN_TIME_LEFT = 22
VAL_TIME_TO_ALLOWED_START = 23

# Boolean keys.
BOOL_LIGHT = 10  # Same key in both directions.
BOOL_DOOR_SWITCH_CONNECTED = 15  # Panel -> client only.

# Sauna states.
STATE_OFF = 10
STATE_ON = 11
STATE_STANDBY = 12
STATE_NAMES = {10: "off", 11: "on", 12: "standby", 13: "dryup", 14: "cleanup", 15: "descaling"}
STATE_VALUES = {"off": STATE_OFF, "on": STATE_ON, "standby": STATE_STANDBY}

UNIT_CELSIUS = 10
UNIT_FAHRENHEIT = 11
TEMP_PRESENTATION_FILTERED = 10
TEMP_PRESENTATION_DIRECT = 11

NUM_FAVORITES = 8


def c_to_wire(celsius: float) -> int:
    return round(celsius * 9)


def wire_to_c(value: int) -> float:
    return round(value / 9, 1)


# ---------------------------------------------------------------------------------------------------
# Discovery.


@dataclass
class Announcement:
    system_id: str
    port: int
    brand: int | None = None
    board_type: int | None = None
    system_type: int | None = None
    name: str | None = None
    clear_text_login: bool | None = None

    @classmethod
    def parse(cls, data: bytes) -> Announcement | None:
        try:
            m = Message(data)
        except ValueError:
            return None
        system_id = m.string(1)
        port = m.uint(2)
        if not system_id or not port:
            return None
        features = m.message(6)
        return cls(
            system_id=system_id,
            port=port,
            brand=m.uint(3),
            board_type=m.uint(4),
            system_type=m.uint(7),
            name=m.utf16(5),
            clear_text_login=features.bool(1) if features else None,
        )

    def encode(self) -> bytes:
        w = Writer().string(1, self.system_id).uint(2, self.port).uint(3, self.brand).uint(4, self.board_type)
        w.utf16(5, self.name)
        if self.clear_text_login is not None:
            w.message(6, Writer().bool(1, self.clear_text_login))
        return w.uint(7, self.system_type).to_bytes()


def announcement_request(profile: int = PROFILE_SMART_PHONE_APP) -> bytes:
    return Writer().uint(1, profile).to_bytes()


def parse_announcement_request(data: bytes) -> int | None:
    try:
        return Message(data).uint(1)
    except ValueError:
        return None


# ---------------------------------------------------------------------------------------------------
# Client -> panel.


DEFAULT_PIN = "0000"


def connect_request(
    pin: str | None,
    profile: int = PROFILE_SMART_PHONE_APP,
    app_description: str = "tylo-remote",
    app_version: str | None = None,
) -> bytes:
    inner = Writer().uint(1, profile)
    # The PIN is mandatory: a panel without a configured PIN uses the factory default, and the
    # official app sends "0000" unless told otherwise.
    inner.string(2, pin or DEFAULT_PIN)
    inner.utf16(5, app_description).utf16(6, app_version)
    inner.message(7, Writer().bool(10, True))
    return Writer().message(E2S_CONNECT_REQUEST, inner).to_bytes()


def disconnect_request() -> bytes:
    return Writer().raw(E2S_DISCONNECT_REQUEST, b"").to_bytes()


def keep_alive(seq: int) -> bytes:
    return Writer().message(E2S_KEEP_ALIVE, Writer().uint(1, seq)).to_bytes()


def send_state_request() -> bytes:
    return Writer().message(E2S_GENERAL_COMMAND, Writer().uint(1, CMD_SEND_STATE)).to_bytes()


def set_state(state: str) -> bytes:
    return Writer().message(E2S_SAUNA_STATE, Writer().uint(10, STATE_VALUES[state])).to_bytes()


def set_target_temperature(celsius: float) -> bytes:
    inner = Writer().uint(1, REQ_TARGET_TEMPERATURE).uint(2, c_to_wire(celsius))
    return Writer().message(E2S_INTEGER_VALUE, inner).to_bytes()


def set_bath_time(minutes: int) -> bytes:
    return Writer().message(E2S_INTEGER_VALUE, Writer().uint(1, REQ_BATH_TIME).uint(2, int(minutes))).to_bytes()


def start_favorite(index: int) -> bytes:
    return Writer().message(E2S_INTEGER_VALUE, Writer().uint(1, REQ_START_FAVORITE).uint(2, int(index))).to_bytes()


def set_light(on: bool) -> bytes:
    return Writer().message(E2S_BOOLEAN_VALUE, Writer().uint(1, BOOL_LIGHT).uint(2, int(bool(on)))).to_bytes()


@dataclass
class Favorite:
    index: int
    valid: bool = True
    name: str = ""
    t_set: float | None = None  # °C
    bath_time_min: int | None = None
    light: bool | None = None

    def writer(self) -> Writer:
        w = Writer().uint(1, self.index).bool(2, self.valid)
        if self.valid:
            w.utf16(3, self.name)
            w.uint(5, None if self.t_set is None else c_to_wire(self.t_set))
            w.uint(6, self.bath_time_min)
            w.bool(7, self.light)
        return w

    @classmethod
    def parse(cls, m: Message) -> Favorite:
        t = m.uint(5)
        return cls(
            index=m.uint(1, 0),
            valid=bool(m.bool(2, False)),
            name=m.utf16(3) or "",
            t_set=None if t is None else wire_to_c(t),
            bath_time_min=m.uint(6),
            light=m.bool(7),
        )

    def to_json(self) -> dict:
        return {
            "index": self.index,
            "name": self.name,
            "t_set": self.t_set,
            "bath_time_min": self.bath_time_min,
            "light": self.light,
        }


def save_favorite(fav: Favorite) -> bytes:
    return Writer().message(E2S_FAVORITE, fav.writer()).to_bytes()


@dataclass
class CalendarProgram:
    index: int
    valid: bool = True
    activation_time: int | None = None  # ms since 2000-01-01, panel local time.
    bath_time_min: int | None = None
    t_set: float | None = None  # °C
    weekly: bool = False
    ready_at: bool = False  # True: the sauna should be warm at activation_time; False: start then.
    standby: bool = False
    favorite: int | None = None

    def writer(self) -> Writer:
        w = Writer().uint(1, self.index).bool(2, self.valid)
        if self.valid:
            w.uint(3, self.activation_time).uint(4, self.bath_time_min)
            w.uint(6, None if self.t_set is None else c_to_wire(self.t_set))
            w.bool(7, self.weekly).uint(8, 2 if self.ready_at else 1).bool(9, self.standby)
            w.uint(10, 100 if self.favorite is None else self.favorite)
        return w

    @classmethod
    def parse(cls, m: Message) -> CalendarProgram:
        t = m.uint(6)
        fav = m.uint(10)
        return cls(
            index=m.uint(1, 0),
            valid=bool(m.bool(2, False)),
            activation_time=m.uint(3),
            bath_time_min=m.uint(4),
            t_set=None if t is None else wire_to_c(t),
            weekly=bool(m.bool(7, False)),
            ready_at=m.uint(8) == 2,
            standby=bool(m.bool(9, False)),
            favorite=None if fav is None or fav == 100 else fav,
        )

    def to_json(self) -> dict:
        return {
            "index": self.index,
            "time": self.activation_time,
            "bath_time_min": self.bath_time_min,
            "t_set": self.t_set,
            "weekly": self.weekly,
            "ready_at": self.ready_at,
            "standby": self.standby,
            "favorite": self.favorite,
        }


# ---------------------------------------------------------------------------------------------------
# Panel -> client.


@dataclass
class ConnectReply:
    status: int
    system_id: str | None = None
    keepalive_timeout_s: int | None = None
    lost_timeout_s: int | None = None
    board_type: int | None = None
    name: str | None = None
    app_version: str | None = None

    @property
    def status_name(self) -> str:
        return CONNECT_STATUS_NAMES.get(self.status, f"status_{self.status}")


@dataclass
class PanelUpdate:
    """Everything one SaunaToExternal datagram may carry. None means 'not present in this message'."""

    connect_reply: ConnectReply | None = None
    no_connection: bool = False
    keep_alive_seq: int | None = None
    integers: dict[int, int] = field(default_factory=dict)
    booleans: dict[int, bool] = field(default_factory=dict)
    temperature_unit: int | None = None
    temperature_filtered: bool | None = None  # User setting: show the smoothed temperature.
    current_temperature: int | None = None  # wire units
    state: int | None = None
    panel_time: int | None = None
    favorites: list[Favorite] = field(default_factory=list)
    calendar: list[CalendarProgram] = field(default_factory=list)
    errors: list[dict] = field(default_factory=list)


def parse_sauna_to_external(data: bytes) -> PanelUpdate:
    m = Message(data)
    u = PanelUpdate()
    cr = m.message(S2E_CONNECT_REPLY)
    if cr is not None:
        u.connect_reply = ConnectReply(
            status=cr.uint(1, 0),
            system_id=cr.string(2),
            keepalive_timeout_s=cr.uint(4),
            lost_timeout_s=cr.uint(5),
            board_type=cr.uint(6),
            name=cr.utf16(7),
            app_version=cr.utf16(10),
        )
    u.no_connection = m.has(S2E_NO_CONNECTION)
    ka = m.message(S2E_KEEP_ALIVE)
    if ka is not None:
        u.keep_alive_seq = ka.uint(1, 0)
    for iv in m.messages(S2E_INTEGER_VALUE):
        k, v = iv.uint(1), iv.uint(2)
        if k is not None and v is not None:
            u.integers[k] = v
    for bv in m.messages(S2E_BOOLEAN_VALUE):
        k, v = bv.uint(1), bv.uint(2)
        if k is not None and v is not None:
            u.booleans[k] = bool(v)
    us = m.message(S2E_USER_SETTINGS)
    if us is not None:
        u.temperature_unit = us.uint(1)
        if us.uint(2) is not None:
            u.temperature_filtered = us.uint(2) == TEMP_PRESENTATION_FILTERED
    pv = m.message(S2E_PRESENTED_VALUE)
    if pv is not None:
        u.current_temperature = pv.uint(1)
    st = m.message(S2E_SAUNA_STATE)
    if st is not None:
        u.state = st.uint(11)
        u.panel_time = st.uint(13)
    u.favorites = [Favorite.parse(f) for f in m.messages(S2E_FAVORITE)]
    u.calendar = [CalendarProgram.parse(c) for c in m.messages(S2E_CALENDAR)]
    for e in m.messages(S2E_ERROR):
        u.errors.append(
            {
                "index": e.uint(1, 0),
                "valid": bool(e.bool(2, False)),
                "raise_time": e.uint(3),
                "code": e.uint(4),
                "acknowledged": e.bool(5),
            }
        )
    return u


# ---------------------------------------------------------------------------------------------------
# Panel side (used by the emulator and tests).


@dataclass
class ClientMessage:
    connect: dict | None = None
    disconnect: bool = False
    keep_alive_seq: int | None = None
    general_commands: list[int] = field(default_factory=list)
    integers: list[tuple[int, int]] = field(default_factory=list)
    booleans: list[tuple[int, bool]] = field(default_factory=list)
    favorites: list[Favorite] = field(default_factory=list)
    state: int | None = None


def parse_external_to_sauna(data: bytes) -> ClientMessage:
    m = Message(data)
    c = ClientMessage()
    cr = m.message(E2S_CONNECT_REQUEST)
    if cr is not None:
        c.connect = {
            "profile": cr.uint(1),
            "pin": cr.string(2),
            "app": cr.utf16(5),
            "app_version": cr.utf16(6),
        }
    c.disconnect = m.has(E2S_DISCONNECT_REQUEST)
    ka = m.message(E2S_KEEP_ALIVE)
    if ka is not None:
        c.keep_alive_seq = ka.uint(1, 0)
    c.general_commands = [g.uint(1, 0) for g in m.messages(E2S_GENERAL_COMMAND)]
    c.integers = [(i.uint(1, 0), i.uint(2, 0)) for i in m.messages(E2S_INTEGER_VALUE)]
    c.booleans = [(b.uint(1, 0), bool(b.uint(2, 0))) for b in m.messages(E2S_BOOLEAN_VALUE)]
    c.favorites = [Favorite.parse(f) for f in m.messages(E2S_FAVORITE)]
    st = m.message(E2S_SAUNA_STATE)
    if st is not None:
        c.state = st.uint(10)
    return c


class PanelMessageBuilder:
    """Builds one SaunaToExternal message (panel side)."""

    def __init__(self) -> None:
        self._w = Writer()

    def connect_reply(
        self,
        status: int,
        system_id: str,
        keepalive_timeout_s: int = 10,
        lost_timeout_s: int = 30,
        board_type: int = 37,
        name: str = "",
        brand: int = 40,
    ) -> PanelMessageBuilder:
        inner = (
            Writer()
            .uint(1, status)
            .string(2, system_id)
            .uint(3, brand)
            .uint(4, keepalive_timeout_s)
            .uint(5, lost_timeout_s)
            .uint(6, board_type)
            .utf16(7, name)
            .utf16(9, "Control Panel")
            .utf16(10, "emulator")
        )
        self._w.message(S2E_CONNECT_REPLY, inner)
        return self

    def no_connection(self) -> PanelMessageBuilder:
        self._w.raw(S2E_NO_CONNECTION, b"")
        return self

    def keep_alive(self, seq: int) -> PanelMessageBuilder:
        self._w.message(S2E_KEEP_ALIVE, Writer().uint(1, seq))
        return self

    def integer(self, key: int, value: int) -> PanelMessageBuilder:
        self._w.message(S2E_INTEGER_VALUE, Writer().uint(1, key).uint(2, value))
        return self

    def boolean(self, key: int, value: bool) -> PanelMessageBuilder:
        self._w.message(S2E_BOOLEAN_VALUE, Writer().uint(1, key).uint(2, int(value)))
        return self

    def user_settings(self, temperature_unit: int, filtered: bool = False) -> PanelMessageBuilder:
        presentation = TEMP_PRESENTATION_FILTERED if filtered else TEMP_PRESENTATION_DIRECT
        self._w.message(S2E_USER_SETTINGS, Writer().uint(1, temperature_unit).uint(2, presentation))
        return self

    def presented_temperature(self, wire_value: int) -> PanelMessageBuilder:
        self._w.message(S2E_PRESENTED_VALUE, Writer().uint(1, wire_value))
        return self

    def favorite(self, fav: Favorite) -> PanelMessageBuilder:
        self._w.message(S2E_FAVORITE, fav.writer())
        return self

    def calendar(self, program: CalendarProgram) -> PanelMessageBuilder:
        self._w.message(S2E_CALENDAR, program.writer())
        return self

    def state(self, state: int, panel_time_ms: int | None = None) -> PanelMessageBuilder:
        self._w.message(S2E_SAUNA_STATE, Writer().uint(11, state).uint(13, panel_time_ms))
        return self

    def error(
        self, index: int, code: int, raise_time: int, acknowledged: bool = False, valid: bool = True
    ) -> PanelMessageBuilder:
        inner = Writer().uint(1, index).bool(2, valid).uint(3, raise_time).uint(4, code).bool(5, acknowledged)
        self._w.message(S2E_ERROR, inner)
        return self

    def to_bytes(self) -> bytes:
        return self._w.to_bytes()
