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
class State:
    cookie_secret: str
    access_links: list[AccessLink] = field(default_factory=list)
    firmware: list[FirmwareImage] = field(default_factory=list)

    def to_yaml(self) -> dict:
        return {
            "cookie_secret": self.cookie_secret,
            "access_links": [a.to_yaml() for a in self.access_links],
            "firmware": [f.to_yaml() for f in self.firmware],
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
    return State(cookie_secret=secret, access_links=links, firmware=images)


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
    """Append-only JSON lines, one file per month: audit/YYYY-MM.jsonl."""

    def __init__(self, data_dir: Path):
        self.dir = data_dir / "audit"
        self.dir.mkdir(parents=True, exist_ok=True)
        self.last_seen: dict[str, str] = {}
        self._lock = threading.Lock()
        self._load_last_seen()

    def _files(self) -> list[Path]:
        return sorted(self.dir.glob("*.jsonl"))

    def _load_last_seen(self) -> None:
        for path in self._files()[-3:]:
            for entry in self._read(path):
                if entry.get("who"):
                    self.last_seen[entry["who"]] = entry.get("ts", "")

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
        if entry.get("who"):
            self.last_seen[entry["who"]] = entry["ts"]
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
