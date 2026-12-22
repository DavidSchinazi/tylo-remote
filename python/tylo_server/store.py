"""Plain-text persistence: /data/state.yaml (hand-editable) and the JSON-lines audit log.

state.yaml is written atomically (temp file + fsync + rename) and reloaded whenever its mtime
changes, so you can edit it with a text editor while the server runs. If an edit doesn't parse or
validate, the last good version stays in use and the error is reported on the admin page.
"""

from __future__ import annotations

import datetime as dt
import json
import logging
import os
import secrets
import tempfile
import threading
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml

log = logging.getLogger("tylo.store")

HEADER = """\
# tylo-remote server state. Safe to edit by hand while the server runs: changes are picked up
# automatically. If an edit is invalid, the server keeps the previous version and shows the error
# on the admin page.
"""


def now_iso() -> str:
    return dt.datetime.now(dt.UTC).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def new_token() -> str:
    return secrets.token_urlsafe(16)  # 128 bits.


@dataclass
class AccessLink:
    label: str
    token: str
    created: str = field(default_factory=now_iso)
    revoked: bool = False

    def to_yaml(self) -> dict:
        return {"label": self.label, "token": self.token, "created": self.created, "revoked": self.revoked}


@dataclass
class FirmwareImage:
    version: str
    file: str
    sha256: str
    size: int
    uploaded: str = field(default_factory=now_iso)

    def to_yaml(self) -> dict:
        return {"version": self.version, "file": self.file, "sha256": self.sha256, "size": self.size, "uploaded": self.uploaded}


@dataclass
class DeviceSettings:
    leds: bool = True  # The bridge's LED matrix.

    def to_yaml(self) -> dict:
        return {"leds": self.leds}


@dataclass
class State:
    cookie_secret: str
    access_links: list[AccessLink] = field(default_factory=list)
    firmware: list[FirmwareImage] = field(default_factory=list)
    devices: dict[str, DeviceSettings] = field(default_factory=dict)

    def device(self, name: str) -> DeviceSettings:
        """Settings for a device; the defaults if it has none."""
        return self.devices.get(name) or DeviceSettings()

    def to_yaml(self) -> dict:
        return {
            "cookie_secret": self.cookie_secret,
            "access_links": [a.to_yaml() for a in self.access_links],
            "firmware": [f.to_yaml() for f in self.firmware],
            "devices": {name: s.to_yaml() for name, s in self.devices.items()},
        }


def _as_str(v: Any, what: str) -> str:
    if isinstance(v, (dt.datetime, dt.date)):
        return v.isoformat()
    if not isinstance(v, (str, int, float)):
        raise ValueError(f"{what} must be a string")
    return str(v)


def parse_state(doc: Any) -> State:
    if not isinstance(doc, dict):
        raise ValueError("top level must be a mapping")
    secret = doc.get("cookie_secret")
    if not isinstance(secret, str) or len(secret) < 16:
        raise ValueError("cookie_secret must be a string of at least 16 characters")
    links = []
    tokens = set()
    for i, raw in enumerate(doc.get("access_links") or []):
        if not isinstance(raw, dict):
            raise ValueError(f"access_links[{i}] must be a mapping")
        token = _as_str(raw.get("token", ""), f"access_links[{i}].token")
        if len(token) < 16:
            raise ValueError(f"access_links[{i}].token is too short (need at least 16 characters)")
        if token in tokens:
            raise ValueError(f"access_links[{i}].token is a duplicate")
        tokens.add(token)
        links.append(
            AccessLink(
                label=_as_str(raw.get("label", f"link {i}"), f"access_links[{i}].label"),
                token=token,
                created=_as_str(raw.get("created", now_iso()), f"access_links[{i}].created"),
                revoked=bool(raw.get("revoked", False)),
            )
        )
    images = []
    for i, raw in enumerate(doc.get("firmware") or []):
        if not isinstance(raw, dict):
            raise ValueError(f"firmware[{i}] must be a mapping")
        try:
            images.append(
                FirmwareImage(
                    version=_as_str(raw["version"], f"firmware[{i}].version"),
                    file=_as_str(raw["file"], f"firmware[{i}].file"),
                    sha256=_as_str(raw["sha256"], f"firmware[{i}].sha256"),
                    size=int(raw["size"]),
                    uploaded=_as_str(raw.get("uploaded", now_iso()), f"firmware[{i}].uploaded"),
                )
            )
        except KeyError as e:
            raise ValueError(f"firmware[{i}] is missing {e}") from None
    devices = {}
    raw_devices = doc.get("devices") or {}
    if not isinstance(raw_devices, dict):
        raise ValueError("devices must be a mapping of device name to settings")
    for name, raw in raw_devices.items():
        raw = raw or {}
        if not isinstance(raw, dict):
            raise ValueError(f"devices.{name} must be a mapping")
        leds = raw.get("leds", True)
        if not isinstance(leds, bool):
            raise ValueError(f"devices.{name}.leds must be true or false")
        devices[str(name)] = DeviceSettings(leds=leds)
    return State(cookie_secret=secret, access_links=links, firmware=images, devices=devices)


class StateStore:
    def __init__(self, data_dir: Path):
        self.data_dir = data_dir
        self.path = data_dir / "state.yaml"
        self.firmware_dir = data_dir / "firmware"
        self.error: str | None = None
        self._mtime: float | None = None
        self._lock = threading.Lock()
        data_dir.mkdir(parents=True, exist_ok=True)
        self.firmware_dir.mkdir(exist_ok=True)
        if self.path.exists():
            self._state = self._load_or_raise()
        else:
            self._state = State(cookie_secret=secrets.token_urlsafe(32))
            self._write(self._state)

    def _load_or_raise(self) -> State:
        text = self.path.read_text()
        st = parse_state(yaml.safe_load(text))
        self._mtime = self.path.stat().st_mtime
        return st

    @property
    def state(self) -> State:
        """Current state, reloading the file first if it changed on disk."""
        with self._lock:
            try:
                mtime = self.path.stat().st_mtime
            except FileNotFoundError:
                self.error = "state.yaml was deleted; recreating it from memory"
                self._write(self._state)
                return self._state
            if mtime != self._mtime:
                try:
                    self._state = self._load_or_raise()
                    if self.error:
                        log.info("state.yaml is valid again")
                    self.error = None
                    log.info("reloaded state.yaml")
                except (ValueError, yaml.YAMLError) as e:
                    self._mtime = mtime  # Don't re-parse the same broken file on every access.
                    self.error = f"state.yaml is invalid, using the previous version: {e}"
                    log.error("%s", self.error)
            return self._state

    def update(self, fn) -> State:
        """Applies fn(state) to the freshest state and writes it back atomically."""
        st = self.state  # Picks up any hand edit first.
        with self._lock:
            fn(st)
            self._write(st)
            return st

    def _write(self, st: State) -> None:
        text = HEADER + yaml.safe_dump(st.to_yaml(), sort_keys=False, allow_unicode=True)
        fd, tmp = tempfile.mkstemp(dir=self.data_dir, prefix=".state.", suffix=".yaml")
        try:
            with os.fdopen(fd, "w") as f:
                f.write(text)
                f.flush()
                os.fsync(f.fileno())
            os.chmod(tmp, 0o600)
            os.replace(tmp, self.path)
        except BaseException:
            Path(tmp).unlink(missing_ok=True)
            raise
        self._mtime = self.path.stat().st_mtime

    # -- helpers --------------------------------------------------------------------------------

    def link_for_token(self, token: str) -> AccessLink | None:
        for link in self.state.access_links:
            if not link.revoked and secrets.compare_digest(link.token, token):
                return link
        return None


class AuditLog:
    """Append-only JSON lines, one file per month: audit/YYYY-MM.jsonl.

    Entries older than retention_days are deleted by prune() (0 keeps everything).
    """

    def __init__(self, data_dir: Path, retention_days: int = 90):
        self.dir = data_dir / "audit"
        self.dir.mkdir(parents=True, exist_ok=True)
        self.retention_days = retention_days
        self.last_seen: dict[str, str] = {}  # who -> time of their latest entry of any kind
        self.last_control: dict[str, str] = {}  # who -> time of their latest command that went through
        self._lock = threading.Lock()
        self.prune()
        self._load_last_seen()

    def prune(self, now: dt.datetime | None = None) -> int:
        """Deletes entries older than the retention period. Returns how many were removed."""
        if self.retention_days <= 0:
            return 0
        now = now or dt.datetime.now(dt.UTC)
        cutoff = (now - dt.timedelta(days=self.retention_days)).replace(microsecond=0).isoformat().replace("+00:00", "Z")
        removed = 0
        with self._lock:
            for path in self._files():
                if path.stem >= cutoff[:7]:
                    # This month or later: only the cutoff month can hold expired entries.
                    if path.stem > cutoff[:7]:
                        continue
                    lines = path.read_text().splitlines(keepends=True)
                    keep = [ln for ln in lines if self._ts(ln) >= cutoff]
                    if len(keep) != len(lines):
                        removed += len(lines) - len(keep)
                        tmp = path.with_suffix(".tmp")
                        tmp.write_text("".join(keep))
                        os.replace(tmp, path)
                else:
                    removed += sum(1 for _ in path.open())
                    path.unlink()
        if removed:
            log.info("audit: deleted %d entries older than %d days", removed, self.retention_days)
        return removed

    @staticmethod
    def _ts(line: str) -> str:
        try:
            return str(json.loads(line).get("ts", ""))
        except json.JSONDecodeError:
            return ""

    def _files(self) -> list[Path]:
        return sorted(self.dir.glob("*.jsonl"))

    def _load_last_seen(self) -> None:
        for path in self._files()[-4:]:
            for entry in self._read(path):
                self._note(entry)

    def _note(self, entry: dict) -> None:
        who = entry.get("who")
        if not who:
            return
        self.last_seen[who] = entry.get("ts", "")
        # A change to the sauna: a command the bridge passed on ("refresh" only re-reads the state).
        if entry.get("event") == "command" and entry.get("ok") and entry.get("op") != "refresh":
            self.last_control[who] = entry.get("ts", "")

    @staticmethod
    def _read(path: Path) -> list[dict]:
        out = []
        with path.open() as f:
            for line in f:
                try:
                    out.append(json.loads(line))
                except json.JSONDecodeError:
                    continue
        return out

    def write(self, event: str, **fields: Any) -> None:
        entry = {"ts": now_iso(), "event": event, **fields}
        self._note(entry)
        path = self.dir / f"{entry['ts'][:7]}.jsonl"
        with self._lock, path.open("a") as f:
            f.write(json.dumps(entry, ensure_ascii=False) + "\n")

    def tail(self, n: int = 200) -> list[dict]:
        out: list[dict] = []
        for path in reversed(self._files()):
            out = self._read(path) + out
            if len(out) >= n:
                break
        return out[-n:]
