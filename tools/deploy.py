#!/usr/bin/env python3
"""Builds and (re)starts the server container on the host named in config.local.yaml.

Everything runs through `docker --host ssh://<server.ssh>`: the image is built on the server itself,
so nothing is pushed to a registry. The data directory (server.data_dir, default ~/tylo-remote-data
on the server) is created if needed and owned by the SSH user, who can edit state.yaml directly.

Usage: tools/deploy.py [--config config.local.yaml] [compose args...]   (default: up -d --build)
"""

import argparse
import os
import pathlib
import shlex
import subprocess
import sys

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "python"))

from tylo.config_tool import ConfigError, load_config, server_env  # noqa: E402


def ssh(target: str, command: str) -> str:
    return subprocess.run(["ssh", target, command], check=True, capture_output=True, text=True).stdout.strip()


def main() -> None:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--config", default=str(ROOT / "config.local.yaml"))
    args, compose_args = p.parse_known_args()
    try:
        cfg = load_config(args.config)
    except ConfigError as e:
        sys.exit(f"config problem: {e}")
    target = cfg["server"]["ssh"]
    data_dir = cfg["server"].get("data_dir") or "~/tylo-remote-data"
    print(f"preparing {data_dir} on the server...")
    info = ssh(target, f"mkdir -p {data_dir} && chmod 700 {data_dir} && cd {data_dir} && pwd && id -u && id -g")
    abs_dir, uid, gid = info.splitlines()[-3:]

    env_file = ROOT / ".deploy.env"
    env = server_env(cfg)
    env_file.write_text("".join(f"{k}={v}\n" for k, v in env.items() if k != "TYLO_PUBLISH"))
    env_file.chmod(0o600)
    try:
        compose_env = dict(
            os.environ,
            DOCKER_HOST=f"ssh://{target}",
            TYLO_PUBLISH=env["TYLO_PUBLISH"],
            TYLO_DATA_DIR=abs_dir,
            TYLO_UID=uid,
            TYLO_GID=gid,
        )
        cmd = ["docker", "compose", "--project-name", "tylo-remote", *(compose_args or ["up", "-d", "--build"])]
        print("+", shlex.join(cmd), f"(on {target})")
        subprocess.run(cmd, cwd=ROOT, env=compose_env, check=True)
    finally:
        env_file.unlink(missing_ok=True)


if __name__ == "__main__":
    main()
