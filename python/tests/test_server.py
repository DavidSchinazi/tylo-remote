import base64
import datetime as dt
import json
import os
import re
import time

import pytest
import yaml
from starlette.testclient import TestClient
from starlette.websockets import WebSocketDisconnect
from tylo_server.app import create_app
from tylo_server.config import ServerConfig
from tylo_server.firmware import FirmwareError, inspect_image
from tylo_server.store import AuditLog, StateStore

DEVICE_TOKEN = "device-token-abcdefghijkl"
PASSWORD = "admin-password"


@pytest.fixture
def config(tmp_path):
    return ServerConfig(
        public_url="https://sauna.example.com",
        host="127.0.0.1",
        port=8780,
        admin_password=PASSWORD,
        device_tokens={"sauna1": DEVICE_TOKEN},
        data_dir=tmp_path,
        dev=True,
        forwarded_allow_ips="*",
    )


@pytest.fixture
def client(config):
    with TestClient(create_app(config)) as c:
        yield c


def basic() -> dict:
    return {"Authorization": "Basic " + base64.b64encode(f"admin:{PASSWORD}".encode()).decode(), "Accept": "application/json"}


def make_link(client, label="Alice") -> str:
    res = client.post("/admin/api/links", json={"label": label}, headers=basic())
    assert res.status_code == 200, res.text
    return res.json()["url"].split("/a/")[1].strip("/")


def opening(dev) -> tuple[dict, dict]:
    """What the server sends a bridge right after it connects: who's watching, then its settings."""
    return dev.receive_json(), dev.receive_json()


def test_store_hand_edit_and_invalid_edit(tmp_path):
    store = StateStore(tmp_path)
    doc = yaml.safe_load(store.path.read_text())
    doc["access_links"] = [{"label": "Bob", "token": "x" * 22}]
    store.path.write_text(yaml.safe_dump(doc))
    os.utime(store.path, (time.time() + 5, time.time() + 5))
    assert store.state.access_links[0].label == "Bob"
    assert store.error is None
    store.path.write_text("access_links: [this is: not valid")
    os.utime(store.path, (time.time() + 10, time.time() + 10))
    assert store.state.access_links[0].label == "Bob"  # Last good version kept.
    assert "invalid" in store.error


def test_access_link_page_and_revocation(client):
    token = make_link(client)
    assert client.get(f"/a/{token}/").status_code == 200
    assert client.get(f"/a/{token}/manifest.webmanifest").json()["start_url"] == f"/a/{token}/"
    assert client.get("/a/not-a-real-token-at-all/").status_code == 404
    status = client.get("/admin/api/status", headers=basic()).json()
    lid = status["links"][0]["id"]
    assert client.post(f"/admin/api/links/{lid}/revoke", headers=basic()).status_code == 200
    assert client.get(f"/a/{token}/").status_code == 404


def test_admin_requires_auth(client):
    assert client.get("/admin/api/status").status_code == 401
    assert (
        client.get(
            "/admin/api/status", headers={"Authorization": "Basic " + base64.b64encode(b"admin:nope").decode()}
        ).status_code
        == 401
    )


def test_device_rejects_bad_token(client):
    with (
        pytest.raises(WebSocketDisconnect),
        client.websocket_connect("/ws/device", headers={"Authorization": "Bearer wrong"}) as ws,
    ):
        ws.receive_json()


def test_relay_state_and_commands(client):
    token = make_link(client, "Alice")
    with client.websocket_connect("/ws/device", headers={"Authorization": f"Bearer {DEVICE_TOKEN}"}) as dev:
        # Nobody is watching: the bridge is told so, and state it sends anyway is dropped.
        assert opening(dev) == ({"type": "watch", "on": False}, {"type": "leds", "on": True})
        dev.send_json({"type": "state", "state": {"mode": "off", "t_cur": 21.0}, "panel": {"phase": "connected"}, "fw": "1.0"})
        with client.websocket_connect("/ws/client") as ui:
            ui.send_json({"type": "auth", "token": token})
            hello = ui.receive_json()
            assert hello["type"] == "hello" and hello["role"] == "regular" and hello["devices"] == ["sauna1"]
            state = ui.receive_json()
            assert state["online"] is True and state["state"] is None and state["panel"] is None
            # A phone is watching now: the bridge is asked for its state, which reaches the phone.
            assert dev.receive_json() == {"type": "watch", "on": True}
            dev.send_json({"type": "state", "state": {"mode": "off", "t_cur": 21.0}, "panel": {"phase": "connected"}})
            assert ui.receive_json()["state"]["mode"] == "off"

            # Invalid command is refused by the server without reaching the device.
            ui.send_json({"type": "cmd", "id": 1, "op": "set_temp", "value": 500})
            ack = ui.receive_json()
            assert ack == {"type": "ack", "id": 1, "ok": False, "error": "set_temp needs a number between 30 and 130"}

            ui.send_json({"type": "cmd", "id": 2, "op": "set_mode", "value": "on"})
            cmd = dev.receive_json()
            assert cmd["op"] == "set_mode" and cmd["value"] == "on"
            dev.send_json({"type": "ack", "id": cmd["id"], "ok": True})
            ack = ui.receive_json()
            assert ack["id"] == 2 and ack["ok"] is True

            dev.send_json({"type": "state", "state": {"mode": "on", "t_cur": 22.0}, "panel": {"phase": "connected"}})
            assert ui.receive_json()["state"]["mode"] == "on"

        # The phone left: the bridge is told to stop, and the server forgets the sauna's state.
        assert dev.receive_json() == {"type": "watch", "on": False}
        device = client.get("/admin/api/status", headers=basic()).json()["devices"][0]
        assert device["online"] is True and device["state"] is None and device["panel"] is None

    audit = client.get("/admin/api/status", headers=basic()).json()["audit"]
    commands = [e for e in audit if e["event"] == "command"]
    assert commands[0]["who"] == "Alice" and commands[0]["op"] == "set_mode" and commands[0]["ok"] is True
    left = [e for e in audit if e["event"] == "client_disconnected"]
    assert left[0]["who"] == "Alice" and left[0]["duration_s"] >= 0


def test_audit_keeps_90_days(tmp_path):
    audit = AuditLog(tmp_path)
    now = dt.datetime(2026, 12, 21, 12, tzinfo=dt.UTC)
    entries = {
        "2026-08.jsonl": ["2026-08-30T10:00:00Z"],
        "2026-09.jsonl": ["2026-09-20T10:00:00Z", "2026-09-22T13:00:00Z"],
        "2026-12.jsonl": ["2026-12-20T10:00:00Z"],
    }
    for name, stamps in entries.items():
        (tmp_path / "audit" / name).write_text("".join(json.dumps({"ts": t, "event": "x"}) + "\n" for t in stamps))
    assert audit.prune(now) == 2  # 90 days before is 2026-09-22T12:00Z.
    assert sorted(p.name for p in (tmp_path / "audit").iterdir()) == ["2026-09.jsonl", "2026-12.jsonl"]
    assert "2026-09-22T13" in (tmp_path / "audit" / "2026-09.jsonl").read_text()
    assert AuditLog(tmp_path, retention_days=0).prune(now + dt.timedelta(days=999)) == 0


def test_client_with_bad_token_is_closed(client):
    with client.websocket_connect("/ws/client") as ui:
        ui.send_json({"type": "auth", "token": "nope-nope-nope-nope"})
        assert ui.receive_json() == {"type": "error", "error": "invalid_link"}


def fake_image(version: str) -> bytes:
    img = bytearray(0x200)
    img[0] = 0xE9
    desc = 0x20
    img[desc : desc + 4] = (0xABCD5432).to_bytes(4, "little")
    img[desc + 16 : desc + 16 + len(version)] = version.encode()
    img[desc + 48 : desc + 48 + 11] = b"tylo-remote"
    return bytes(img)


def test_firmware_inspect():
    assert inspect_image(fake_image("0.2.0"))["version"] == "0.2.0"
    with pytest.raises(FirmwareError):
        inspect_image(b"\0" * 512)


def test_firmware_upload_download_and_ota(client):
    res = client.post(
        "/admin/api/firmware", content=fake_image("0.2.0"), headers={**basic(), "Content-Type": "application/octet-stream"}
    )
    assert res.status_code == 200 and res.json()["version"] == "0.2.0"
    # Devices can download it with their token; nobody else can.
    assert client.get("/fw/0.2.0.bin").status_code == 403
    assert client.get("/fw/0.2.0.bin", headers={"Authorization": f"Bearer {DEVICE_TOKEN}"}).content == fake_image("0.2.0")
    # OTA to an offline device fails cleanly; to an online one it sends the message.
    assert client.post("/admin/api/ota", json={"device": "sauna1", "version": "0.2.0"}, headers=basic()).status_code == 409
    with client.websocket_connect("/ws/device", headers={"Authorization": f"Bearer {DEVICE_TOKEN}"}) as dev:
        opening(dev)
        assert client.post("/admin/api/ota", json={"device": "sauna1", "version": "0.2.0"}, headers=basic()).status_code == 200
        msg = dev.receive_json()
        assert msg["type"] == "ota" and msg["url"] == "/fw/0.2.0.bin" and len(msg["sha256"]) == 64
    state = yaml.safe_load((client.app.state.store.path).read_text())
    assert state["firmware"][0]["version"] == "0.2.0"
    assert json.dumps(state)  # Plain data only.


def test_login_refused_over_http_in_production(tmp_path):
    cfg = ServerConfig("https://x", "127.0.0.1", 8780, PASSWORD, {}, tmp_path, dev=False, forwarded_allow_ips="*")
    with TestClient(create_app(cfg), base_url="http://testserver") as c:
        res = c.post("/admin/login", data={"password": PASSWORD})
        assert res.status_code == 400
        assert "tylo_admin" not in res.cookies


def test_ota_finishes_when_the_bridge_returns_with_the_new_version(client):
    client.post(
        "/admin/api/firmware", content=fake_image("0.3.0"), headers={**basic(), "Content-Type": "application/octet-stream"}
    )
    bearer = {"Authorization": f"Bearer {DEVICE_TOKEN}"}
    with client.websocket_connect("/ws/device", headers=bearer) as dev:
        opening(dev)
        dev.send_json({"type": "hello", "fw": "0.2.0"})
        assert client.post("/admin/api/ota", json={"device": "sauna1", "version": "0.3.0"}, headers=basic()).status_code == 200
        dev.receive_json()
        dev.send_json({"type": "ota_status", "status": "rebooting", "version": "0.3.0"})
    with client.websocket_connect("/ws/device", headers=bearer) as dev:
        dev.send_json({"type": "hello", "fw": "0.3.0"})
        dev.send_json({"type": "state", "state": {}, "panel": {}})  # Round trip so the hello is processed.
        status = client.get("/admin/api/status", headers=basic()).json()
    assert status["devices"][0]["ota"]["status"] == "done"


def test_ota_lost_on_a_dead_connection_is_reported(client):
    client.post(
        "/admin/api/firmware", content=fake_image("0.3.0"), headers={**basic(), "Content-Type": "application/octet-stream"}
    )
    bearer = {"Authorization": f"Bearer {DEVICE_TOKEN}"}
    with client.websocket_connect("/ws/device", headers=bearer) as old:
        old.send_json({"type": "hello", "fw": "0.2.0"})
        assert client.post("/admin/api/ota", json={"device": "sauna1", "version": "0.3.0"}, headers=basic()).status_code == 200
        # The bridge rebooted without the server noticing; it comes back on a new connection.
        with client.websocket_connect("/ws/device", headers=bearer) as new:
            new.send_json({"type": "hello", "fw": "0.2.0"})
            new.send_json({"type": "state", "state": {}, "panel": {}})
            ota = client.get("/admin/api/status", headers=basic()).json()["devices"][0]["ota"]
    assert ota["status"] == "failed" and "reconnected" in ota["detail"]


def test_ota_rollback_is_reported(client):
    client.post(
        "/admin/api/firmware", content=fake_image("0.3.0"), headers={**basic(), "Content-Type": "application/octet-stream"}
    )
    bearer = {"Authorization": f"Bearer {DEVICE_TOKEN}"}
    with client.websocket_connect("/ws/device", headers=bearer) as dev:
        opening(dev)
        dev.send_json({"type": "hello", "fw": "0.2.0"})
        client.post("/admin/api/ota", json={"device": "sauna1", "version": "0.3.0"}, headers=basic())
        dev.receive_json()
        dev.send_json({"type": "ota_status", "status": "rebooting", "version": "0.3.0"})
    with client.websocket_connect("/ws/device", headers=bearer) as dev:
        dev.send_json({"type": "hello", "fw": "0.2.0"})  # Back on the old version.
        dev.send_json({"type": "state", "state": {}, "panel": {}})
        ota = client.get("/admin/api/status", headers=basic()).json()["devices"][0]["ota"]
    assert ota["status"] == "failed" and "rolled back to 0.2.0" in ota["detail"]


def test_app_is_versioned_and_cached_per_version(client):
    token = make_link(client, "Alice")
    page = client.get(f"/a/{token}/")
    assert page.headers["cache-control"] == "no-store"
    version = re.search(r'<meta name="tylo-app" content="([0-9a-f]{12})">', page.text).group(1)
    assert f'src="/static/app.js?v={version}"' in page.text and f'href="/static/style.css?v={version}"' in page.text
    assert client.get(f"/static/app.js?v={version}").headers["cache-control"] == "public, max-age=31536000, immutable"
    assert client.get("/static/app.js?v=000000000000").headers["cache-control"] == "no-cache"
    assert client.get("/static/app.js").headers["cache-control"] == "no-cache"
    with client.websocket_connect("/ws/client") as ui:
        ui.send_json({"type": "auth", "token": token, "protocol": 1, "app": version})
        hello = ui.receive_json()
        assert hello["type"] == "hello" and hello["protocol"] == 1 and hello["app"] == version


def test_too_old_app_is_told_to_reload(client, monkeypatch):
    import tylo_server.app as app_module

    token = make_link(client, "Alice")
    monkeypatch.setattr(app_module, "MIN_CLIENT_PROTOCOL", 2)
    with client.websocket_connect("/ws/client") as ui:
        ui.send_json({"type": "auth", "token": token, "protocol": 1})
        assert ui.receive_json() == {"type": "reload", "reason": "protocol"}
        with pytest.raises(WebSocketDisconnect) as closed:
            ui.receive_json()
        assert closed.value.code == 4004


def test_leds_setting_is_stored_and_sent(client):
    bearer = {"Authorization": f"Bearer {DEVICE_TOKEN}"}
    with client.websocket_connect("/ws/device", headers=bearer) as dev:
        assert opening(dev)[1] == {"type": "leds", "on": True}
        assert client.post("/admin/api/leds", json={"device": "sauna1", "on": False}, headers=basic()).status_code == 200
        assert dev.receive_json() == {"type": "leds", "on": False}
        assert client.post("/admin/api/leds", json={"device": "nope", "on": False}, headers=basic()).status_code == 404
    state = yaml.safe_load(client.app.state.store.path.read_text())
    assert state["devices"] == {"sauna1": {"leds": False}}
    # A bridge that reconnects (or reboots) gets the stored setting again.
    with client.websocket_connect("/ws/device", headers=bearer) as dev:
        assert opening(dev)[1] == {"type": "leds", "on": False}
    status = client.get("/admin/api/status", headers=basic()).json()
    assert status["devices"][0]["leds"] is False
    assert any(e["event"] == "leds" and e["on"] is False for e in status["audit"])


def test_leds_setting_must_be_a_boolean(tmp_path):
    from tylo_server.store import parse_state

    assert parse_state({"cookie_secret": "x" * 16}).device("sauna1").leds is True
    with pytest.raises(ValueError, match="leds must be true or false"):
        parse_state({"cookie_secret": "x" * 16, "devices": {"sauna1": {"leds": "off"}}})


def test_last_control_counts_only_changes_that_went_through(tmp_path):
    audit = AuditLog(tmp_path)
    audit.write("client_connected", who="Alice", role="regular")
    audit.write("command", who="Alice", device="sauna1", op="refresh", value=None, ok=True)
    audit.write("command", who="Alice", device="sauna1", op="set_mode", value="on", ok=False, error="timed out")
    assert "Alice" in audit.last_seen and "Alice" not in audit.last_control
    audit.write("command", who="Alice", device="sauna1", op="set_temp", value=80, ok=True)
    assert audit.last_control["Alice"]
    # It is rebuilt from the files after a restart.
    assert AuditLog(tmp_path).last_control == audit.last_control


def test_admin_page_shows_last_control(client):
    token = make_link(client, "Alice")
    with client.websocket_connect("/ws/device", headers={"Authorization": f"Bearer {DEVICE_TOKEN}"}) as dev:
        opening(dev)
        with client.websocket_connect("/ws/client") as ui:
            ui.send_json({"type": "auth", "token": token})
            ui.receive_json(), ui.receive_json(), dev.receive_json()  # hello, state; watch on
            ui.send_json({"type": "cmd", "id": 1, "op": "set_light", "value": True})
            cmd = dev.receive_json()
            dev.send_json({"type": "ack", "id": cmd["id"], "ok": True})
            assert ui.receive_json()["ok"] is True
    links = client.get("/admin/api/status", headers=basic()).json()["links"]
    assert links[0]["label"] == "Alice" and links[0]["last_control"]
    assert "<th>Last control</th>" in client.get("/admin", headers=basic()).text


def test_admin_page_times_can_be_shown_in_local_time(client):
    make_link(client, "Alice")
    page = client.get("/admin", headers=basic()).text
    ts = client.get("/admin/api/status", headers=basic()).json()["audit"][0]["ts"]
    assert f'<time datetime="{ts}">{ts}</time>' in page  # UTC until the script converts it.
    assert '<script src="/static/localtime.js"></script>' in page
    assert client.get("/static/localtime.js").status_code == 200
