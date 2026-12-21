import asyncio
import json
from pathlib import Path

import pytest
from tylo import messages as m
from tylo import pb
from tylo.client import TyloClient
from tylo.emulator import PanelEmulator
from tylo.state import SaunaState

VECTORS = Path(__file__).parent / "vectors" / "protocol.json"


def test_varint_roundtrip():
    for v in (0, 1, 127, 128, 300, 2**32 - 1, 2**63):
        enc = pb.encode_varint(v)
        assert pb.decode_varint(enc, 0) == (v, len(enc))


def test_utf16_strings_packed_and_unpacked():
    unpacked = pb.Writer().utf16(5, "Bastu ö").to_bytes()
    assert pb.Message(unpacked).utf16(5) == "Bastu ö"
    packed_units = b"".join(pb.encode_varint(u) for u in pb.encode_utf16_units("Hi"))
    packed = pb.Writer().raw(5, packed_units).to_bytes()
    assert pb.Message(packed).utf16(5) == "Hi"


def test_truncated_input_raises():
    with pytest.raises(pb.DecodeError):
        pb.Message(b"\x0a\x05ab")


def test_announcement_roundtrip():
    ann = m.Announcement(system_id="0b9f3f0e-1111-2222-3333-444455556666", port=42156, brand=40, board_type=37, name="Sauna")
    parsed = m.Announcement.parse(ann.encode())
    assert parsed == m.Announcement(**{**ann.__dict__})


def test_session_messages_are_not_announcements():
    data = m.PanelMessageBuilder().keep_alive(3).integer(m.VAL_TARGET_TEMPERATURE, 675).to_bytes()
    assert m.Announcement.parse(data) is None


def test_temperature_units():
    assert m.c_to_wire(75) == 675
    assert m.wire_to_c(675) == 75.0


def test_known_vectors():
    """Byte-exact encodings shared with the firmware's host tests (firmware/test)."""
    vectors = json.loads(VECTORS.read_text())
    builders = {
        "connect_no_pin": lambda: m.connect_request(None, app_version="1.0"),
        "connect_pin": lambda: m.connect_request("1234", app_version="1.0"),
        "keep_alive_7": lambda: m.keep_alive(7),
        "send_state": m.send_state_request,
        "state_on": lambda: m.set_state("on"),
        "state_off": lambda: m.set_state("off"),
        "target_80": lambda: m.set_target_temperature(80),
        "bath_time_90": lambda: m.set_bath_time(90),
        "light_on": lambda: m.set_light(True),
        "start_favorite_2": lambda: m.start_favorite(2),
        "announcement_request": m.announcement_request,
        "save_favorite": lambda: m.save_favorite(m.Favorite(index=3, name="Eve", t_set=85, bath_time_min=120, light=True)),
    }
    for name, build in builders.items():
        assert build().hex() == vectors["client"][name], name


def test_state_from_panel_messages():
    b = m.PanelMessageBuilder()
    b.connect_reply(m.CONNECT_ACCEPTED, "id-1", name="Home sauna")
    b.integer(m.VAL_TARGET_TEMPERATURE, m.c_to_wire(85)).integer(m.VAL_BATH_TIME, 120).integer(m.VAL_RUN_TIME_LEFT, 99)
    b.boolean(m.BOOL_LIGHT, True).user_settings(m.UNIT_FAHRENHEIT).presented_temperature(m.c_to_wire(62.3)).state(m.STATE_ON)
    b.favorite(m.Favorite(index=1, name="Hot", t_set=90, bath_time_min=60, light=False))
    s = SaunaState()
    assert s.apply(m.parse_sauna_to_external(b.to_bytes()))
    j = s.to_json()
    assert j["name"] == "Home sauna"
    assert j["mode"] == "on"
    assert j["unit"] == "F"
    assert j["t_set"] == 85.0 and j["t_cur"] == 62.3
    assert j["light"] is True and j["run_time_left_min"] == 99
    assert j["favorites"][0]["name"] == "Hot"
    # Deleting a favorite.
    s.apply(m.parse_sauna_to_external(m.PanelMessageBuilder().favorite(m.Favorite(index=1, valid=False)).to_bytes()))
    assert s.to_json()["favorites"] == []


async def _wait_for(pred, timeout=5.0):
    deadline = asyncio.get_running_loop().time() + timeout
    while not pred():
        if asyncio.get_running_loop().time() > deadline:
            raise AssertionError("timed out")
        await asyncio.sleep(0.05)


@pytest.fixture
def ports(unused_udp_port_factory):
    return unused_udp_port_factory(), unused_udp_port_factory()


async def _emulator_and_client(ports, **emu_kwargs):
    disc, areq = ports
    emu = PanelEmulator(
        discovery_port=disc, announce_request_port=areq, broadcast=False, announce_interval=0.5, speed=60, **emu_kwargs
    )
    await emu.start()
    client = TyloClient(host="127.0.0.1", pin=emu_kwargs.get("pin"), discovery_port=disc, announce_request_port=areq)
    return emu, client


async def test_client_controls_emulator(ports):
    emu, client = await _emulator_and_client(ports)
    await client.start()
    try:
        await _wait_for(lambda: client.connected and client.state.t_set is not None)
        assert client.state.name == "Emulated Sauna"
        assert client.set_temperature(90)
        assert client.set_light(True)
        assert client.set_mode("on")
        await _wait_for(lambda: client.state.mode == "on" and client.state.light and client.state.t_set == 90)
        assert emu.sauna.t_set == 90
        assert client.start_favorite(1)
        await _wait_for(lambda: client.state.t_set == 70)
    finally:
        await client.stop()
        await emu.stop()


async def test_wrong_pin_is_rejected(ports):
    emu, client = await _emulator_and_client(ports, pin="1234")
    client.pin = "9999"
    await client.start()
    try:
        await _wait_for(lambda: client.status.phase == "rejected")
        assert client.status.last_reject == "wrong_pin"
    finally:
        await client.stop()
        await emu.stop()


async def test_correct_pin_and_reconnect_after_session_loss(ports):
    emu, client = await _emulator_and_client(ports, pin="1234")
    await client.start()
    try:
        await _wait_for(lambda: client.connected)
        phases = []
        client.on_status = lambda s: phases.append(s["phase"])
        emu.sessions.clear()  # Panel forgets us, e.g. after a reboot.
        client.request_state()  # Next message gets a no_connection reply...
        await _wait_for(lambda: phases[-2:] == ["connecting", "connected"], 10)  # ...and we log in again.
        assert emu.sessions
    finally:
        await client.stop()
        await emu.stop()


async def test_no_door_switch(ports):
    emu, client = await _emulator_and_client(ports, door_switch=False)
    await client.start()
    try:
        await _wait_for(lambda: client.status.phase == "rejected")
        assert client.status.last_reject == "no_door_switch"
    finally:
        await client.stop()
        await emu.stop()


def test_panel_vectors():
    """Panel datagrams shared with the firmware's host tests, and the state they should produce."""
    for name, vec in json.loads(VECTORS.read_text())["panel"].items():
        if name in ("announcement", "connect_reply_accepted"):
            continue  # Covered by their own tests.
        s = SaunaState()
        s.apply(m.parse_sauna_to_external(bytes.fromhex(vec["hex"])))
        j = s.to_json()
        for key, want in vec["expect"].items():
            got = j["favorites"][0]["name"] if key == "favorite0_name" else j[key]
            assert got == want, (name, key)


def test_temperature_follows_the_panels_filter_setting():
    s = SaunaState()
    b = m.PanelMessageBuilder().integer(m.VAL_EXTERNAL_TEMPERATURE, m.c_to_wire(40))
    s.apply(m.parse_sauna_to_external(b.to_bytes()))
    assert s.t_cur == 40.0  # Only the room temperature so far.
    s.apply(m.parse_sauna_to_external(m.PanelMessageBuilder().presented_temperature(m.c_to_wire(38)).to_bytes()))
    assert s.t_cur == 40.0  # Unfiltered by default, like the official app.
    s.apply(m.parse_sauna_to_external(m.PanelMessageBuilder().user_settings(m.UNIT_CELSIUS, filtered=True).to_bytes()))
    assert s.t_cur == 38.0
