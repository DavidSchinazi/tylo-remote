"""`tylo-config`: helpers around config.local.yaml, the single private config file.

tylo-config gen-token            # print a new random device token
tylo-config check                # validate config.local.yaml
tylo-config server-env           # print the server's environment (used by `make deploy`)
"""

from __future__ import annotations

import argparse
import json
import re
import secrets
import sys
from pathlib import Path

import yaml

DEFAULT_PATH = Path(__file__).resolve().parents[2] / "config.local.yaml"


class ConfigError(ValueError):
    pass


def load_config(path: str | Path = DEFAULT_PATH) -> dict:
    path = Path(path)
    if not path.exists():
        raise ConfigError(f"{path} not found: copy config.example.yaml to config.local.yaml and fill it in")
    cfg = yaml.safe_load(path.read_text()) or {}
    validate(cfg)
    return cfg


def validate(cfg: dict) -> None:
    server = cfg.get("server")
    if not isinstance(server, dict):
        raise ConfigError("missing 'server' section")
    if not server.get("domain"):
        raise ConfigError("server.domain is required")
    if len(str(server.get("admin_password", ""))) < 8:
        raise ConfigError("server.admin_password must be at least 8 characters")
    devices = cfg.get("devices")
    if not isinstance(devices, dict) or not devices:
        raise ConfigError("need at least one entry under 'devices'")
    for name, dev in devices.items():
        if not re.fullmatch(r"[a-z0-9_-]{1,31}", str(name)):
            raise ConfigError(f"device name {name!r} must be lowercase letters, digits, - or _")
        if not isinstance(dev, dict) or len(str(dev.get("token", ""))) < 16:
            raise ConfigError(f"devices.{name}.token must be at least 16 characters (use `tylo-config gen-token`)")
        pin = str(dev.get("pin") or "")
        if pin and not re.fullmatch(r"\d{4}", pin):
            raise ConfigError(f"devices.{name}.pin must be 4 digits or empty")
        wifi = dev.get("wifi") or []
        if not wifi:
            raise ConfigError(f"devices.{name}.wifi needs at least one network")
        for i, net in enumerate(wifi):
            if not isinstance(net, dict) or not net.get("ssid"):
                raise ConfigError(f"devices.{name}.wifi[{i}] needs an ssid")


def server_env(cfg: dict) -> dict[str, str]:
    server = cfg["server"]
    return {
        "TYLO_DOMAIN": str(server["domain"]),
        # Inside the container the server always listens on 0.0.0.0:8780; compose publishes that port on the
        # host at server.listen (default 127.0.0.1:8780) for the front door to proxy to.
        "TYLO_LISTEN": "0.0.0.0:8780",
        "TYLO_PUBLISH": str(server.get("listen", "127.0.0.1:8780")),
        "TYLO_ADMIN_PASSWORD": str(server["admin_password"]),
        "TYLO_DEVICES": json.dumps({name: str(dev["token"]) for name, dev in cfg["devices"].items()}),
    }


def main() -> None:
    p = argparse.ArgumentParser(prog="tylo-config", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--config", default=str(DEFAULT_PATH))
    sub = p.add_subparsers(dest="cmd", required=True)
    sub.add_parser("gen-token")
    sub.add_parser("check")
    sp = sub.add_parser("server-env")
    sp.add_argument("--format", choices=["dotenv", "json"], default="dotenv")
    sp = sub.add_parser("get")
    sp.add_argument("key", help="dotted path, e.g. server.ssh")
    args = p.parse_args()

    if args.cmd == "gen-token":
        print(secrets.token_urlsafe(24))
        return
    try:
        cfg = load_config(args.config)
    except ConfigError as e:
        sys.exit(f"config error: {e}")
    if args.cmd == "check":
        print(f"ok: {len(cfg['devices'])} device(s), domain configured")
    elif args.cmd == "server-env":
        env = server_env(cfg)
        if args.format == "json":
            print(json.dumps(env))
        else:
            for k, v in env.items():
                # docker compose env_file format: no quoting, one per line.
                print(f"{k}={v}")
    elif args.cmd == "get":
        node = cfg
        for part in args.key.split("."):
            if not isinstance(node, dict) or part not in node:
                sys.exit(f"{args.key} not set")
            node = node[part]
        print(node)


if __name__ == "__main__":
    main()
