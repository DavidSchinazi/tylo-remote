"""Sauna state as seen by a client, and its JSON form (see docs/messages.md)."""

from __future__ import annotations

from dataclasses import dataclass, field

from . import messages as m


@dataclass
class SaunaState:
    system_id: str | None = None
    name: str | None = None
    board_type: int | None = None
    mode: str | None = None
    unit: str = "C"
    t_cur: float | None = None  # What the official app would show; see _update_t_cur().
    t_room: float | None = None  # Unfiltered room temperature (integer value 12).
    t_smoothed: float | None = None  # Filtered temperature (presented_value).
    temperature_filtered: bool | None = None
    t_set: float | None = None
    t_min: float | None = None
    t_max: float | None = None
    light: bool | None = None
    bath_time_min: int | None = None
    max_bath_time_min: int | None = None
    run_time_left_min: int | None = None
    time_to_allowed_start_min: int | None = None
    door_switch: bool | None = None
    favorites: dict[int, m.Favorite] = field(default_factory=dict)
    calendar: dict[int, m.CalendarProgram] = field(default_factory=dict)
    panel_time: int | None = None
    errors: dict[int, dict] = field(default_factory=dict)

    def apply(self, u: m.PanelUpdate) -> bool:
        """Applies a panel update. Returns True if anything visible changed."""
        before = self.to_json()
        if u.connect_reply is not None:
            cr = u.connect_reply
            self.system_id = cr.system_id or self.system_id
            self.name = cr.name or self.name
            self.board_type = cr.board_type or self.board_type
        ints = u.integers
        if m.VAL_TARGET_TEMPERATURE in ints:
            self.t_set = m.wire_to_c(ints[m.VAL_TARGET_TEMPERATURE])
        if m.VAL_LOWER_LIMIT_TEMPERATURE in ints:
            self.t_min = m.wire_to_c(ints[m.VAL_LOWER_LIMIT_TEMPERATURE])
        if m.VAL_UPPER_LIMIT_TEMPERATURE in ints:
            self.t_max = m.wire_to_c(ints[m.VAL_UPPER_LIMIT_TEMPERATURE])
        if m.VAL_BATH_TIME in ints:
            self.bath_time_min = ints[m.VAL_BATH_TIME]
        if m.VAL_MAX_BATH_TIME in ints:
            self.max_bath_time_min = ints[m.VAL_MAX_BATH_TIME]
        if m.VAL_RUN_TIME_LEFT in ints:
            self.run_time_left_min = ints[m.VAL_RUN_TIME_LEFT]
        if m.VAL_TIME_TO_ALLOWED_START in ints:
            self.time_to_allowed_start_min = ints[m.VAL_TIME_TO_ALLOWED_START]
        if m.BOOL_LIGHT in u.booleans:
            self.light = u.booleans[m.BOOL_LIGHT]
        if m.BOOL_DOOR_SWITCH_CONNECTED in u.booleans:
            self.door_switch = u.booleans[m.BOOL_DOOR_SWITCH_CONNECTED]
        if u.temperature_unit is not None:
            self.unit = "F" if u.temperature_unit == m.UNIT_FAHRENHEIT else "C"
        if m.VAL_EXTERNAL_TEMPERATURE in ints:
            self.t_room = m.wire_to_c(ints[m.VAL_EXTERNAL_TEMPERATURE])
        if u.current_temperature is not None:
            self.t_smoothed = m.wire_to_c(u.current_temperature)
        if u.temperature_filtered is not None:
            self.temperature_filtered = u.temperature_filtered
        # Like the official app: the smoothed value when the panel's "filtered" setting is on,
        # otherwise the raw room temperature. Fall back to whichever one we have.
        if self.temperature_filtered and self.t_smoothed is not None or self.t_room is None:
            self.t_cur = self.t_smoothed
        else:
            self.t_cur = self.t_room
        if u.state is not None:
            self.mode = m.STATE_NAMES.get(u.state, f"state_{u.state}")
        for fav in u.favorites:
            if fav.valid:
                self.favorites[fav.index] = fav
            else:
                self.favorites.pop(fav.index, None)
        for prog in u.calendar:
            if prog.valid:
                self.calendar[prog.index] = prog
            else:
                self.calendar.pop(prog.index, None)
        if u.panel_time is not None:
            self.panel_time = u.panel_time
        for err in u.errors:
            if err["valid"]:
                self.errors[err["index"]] = err
            else:
                self.errors.pop(err["index"], None)
        return self.to_json() != before

    def to_json(self) -> dict:
        return {
            "system_id": self.system_id,
            "name": self.name,
            "mode": self.mode,
            "unit": self.unit,
            "t_cur": self.t_cur,
            "t_set": self.t_set,
            "t_min": self.t_min,
            "t_max": self.t_max,
            "light": self.light,
            "bath_time_min": self.bath_time_min,
            "max_bath_time_min": self.max_bath_time_min,
            "run_time_left_min": self.run_time_left_min,
            "time_to_allowed_start_min": self.time_to_allowed_start_min,
            "door_switch": self.door_switch,
            "favorites": [self.favorites[i].to_json() for i in sorted(self.favorites)],
            "calendar": sorted((p.to_json() for p in self.calendar.values()), key=lambda p: p["time"] or 0),
            "errors": [
                {"index": e["index"], "code": e["code"], "acknowledged": e["acknowledged"], "raise_time": e["raise_time"]}
                for _, e in sorted(self.errors.items())
                if not e.get("acknowledged")
            ],
        }
