"""Runs the relay server: `tylo-server` (configured by TYLO_* environment variables)."""

from __future__ import annotations

import logging

import uvicorn

from .app import create_app
from .config import ServerConfig


class _QuietConnections(logging.Filter):
    """Drops uvicorn's per-connection lines ("WebSocket /ws/client [accepted]", "connection open"),
    which record client IP addresses. The audit log already records who connects, without IPs."""

    NOISE = ("connection open", "connection closed", '"WebSocket ')

    def filter(self, record: logging.LogRecord) -> bool:
        msg = record.getMessage()
        return not any(n in msg for n in self.NOISE)


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
    logging.getLogger("uvicorn.error").addFilter(_QuietConnections())
    config = ServerConfig.from_env()
    app = create_app(config)
    uvicorn.run(
        app,
        host=config.host,
        port=config.port,
        proxy_headers=True,
        forwarded_allow_ips=config.forwarded_allow_ips,
        # Access links carry their secret in the path; uvicorn's access log would record it.
        access_log=False,
        ws_ping_interval=30,
        ws_ping_timeout=30,
    )


if __name__ == "__main__":
    main()
