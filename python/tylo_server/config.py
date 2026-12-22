"""Server configuration, from environment variables (rendered from config.local.yaml at deploy time)."""

from __future__ import annotations

import json
import os
from dataclasses import dataclass
from pathlib import Path


@dataclass
class ServerConfig:
    public_url: str  # e.g. https://sauna.example.com, used to build access links.
    host: str
    port: int
    admin_password: str
    device_tokens: dict[str, str]  # device name -> token
    data_dir: Path
    dev: bool  # Allows cookies over plain HTTP (local development only).
    forwarded_allow_ips: str
    audit_days: int = 90  # Audit entries older than this are deleted; 0 keeps them forever.

    @classmethod
    def from_env(cls, env: dict[str, str] | None = None) -> ServerConfig:
        env = dict(os.environ if env is None else env)
        listen = env.get("TYLO_LISTEN", "127.0.0.1:8780")
        host, _, port = listen.rpartition(":")
        devices_raw = env.get("TYLO_DEVICES", "{}")
        try:
            devices = json.loads(devices_raw)
        except json.JSONDecodeError as e:
            raise SystemExit(f"TYLO_DEVICES is not valid JSON: {e}") from None
        if not isinstance(devices, dict) or not all(isinstance(v, str) and len(v) >= 16 for v in devices.values()):
            raise SystemExit("TYLO_DEVICES must map device names to tokens of at least 16 characters")
        domain = env.get("TYLO_DOMAIN", "")
        public_url = env.get("TYLO_PUBLIC_URL") or (f"https://{domain}" if domain else f"http://{listen}")
        admin_password = env.get("TYLO_ADMIN_PASSWORD", "")
        dev = env.get("TYLO_DEV", "").lower() in ("1", "true", "yes")
        if len(admin_password) < 8 and not dev:
            raise SystemExit("TYLO_ADMIN_PASSWORD must be at least 8 characters")
        return cls(
            public_url=public_url.rstrip("/"),
            host=host or "127.0.0.1",
            port=int(port or 8780),
            admin_password=admin_password,
            device_tokens=devices,
            data_dir=Path(env.get("TYLO_DATA", "/data")),
            dev=dev,
            forwarded_allow_ips=env.get("TYLO_FORWARDED_ALLOW_IPS", "*"),
            audit_days=int(env.get("TYLO_AUDIT_DAYS", "90")),
        )
