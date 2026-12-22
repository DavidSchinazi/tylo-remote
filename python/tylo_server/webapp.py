"""Serving the web app so that every deploy reaches every open client.

- The app's version is a hash of the files in web/. The page (never cached) loads its script and
  stylesheet as /static/<file>?v=<version>, so browsers cache each version forever and fetch the
  new one as soon as the page names it.
- The server's WebSocket hello carries the version; an open app that sees a different one reloads
  itself when idle (see web/app.js). A deploy restarts the server, which drops every connection, so
  every open app reconnects and finds out within seconds.
"""

from __future__ import annotations

import hashlib
from pathlib import Path

from starlette.responses import Response
from starlette.staticfiles import StaticFiles
from starlette.types import Scope

# The /ws/client protocol. Bump PROTOCOL for any change an older app can't handle, and raise
# MIN_CLIENT_PROTOCOL to have older apps told to reload (see docs/messages.md).
PROTOCOL = 1
MIN_CLIENT_PROTOCOL = 0

_cache: dict[Path, tuple[tuple, str]] = {}


def web_version(web_dir: Path) -> str:
    """A short hash of every file in web_dir; recomputed only when a file changes."""
    files = sorted(p for p in web_dir.rglob("*") if p.is_file())
    stamp = tuple((str(p), p.stat().st_mtime_ns, p.stat().st_size) for p in files)
    cached = _cache.get(web_dir)
    if cached and cached[0] == stamp:
        return cached[1]
    h = hashlib.sha256()
    for p in files:
        h.update(str(p.relative_to(web_dir)).encode() + b"\0" + p.read_bytes() + b"\0")
    version = h.hexdigest()[:12]
    _cache[web_dir] = (stamp, version)
    return version


def render_page(web_dir: Path) -> str:
    """index.html with versioned asset URLs and the version in a meta tag for app.js."""
    version = web_version(web_dir)
    html = (web_dir / "index.html").read_text()
    for asset in ("/static/app.js", "/static/style.css"):
        if f'"{asset}"' not in html:
            raise RuntimeError(f"index.html no longer references {asset}")
        html = html.replace(f'"{asset}"', f'"{asset}?v={version}"')
    return html.replace("<head>", f'<head>\n  <meta name="tylo-app" content="{version}">', 1)


class VersionedStaticFiles(StaticFiles):
    """Static files that are cached forever when requested as the current ?v=, else revalidated."""

    def __init__(self, *, directory: Path):
        super().__init__(directory=directory)
        self.web_dir = directory

    async def get_response(self, path: str, scope: Scope) -> Response:
        response = await super().get_response(path, scope)
        query = scope.get("query_string", b"").decode()
        current = f"v={web_version(self.web_dir)}" in query.split("&")
        response.headers["Cache-Control"] = "public, max-age=31536000, immutable" if current else "no-cache"
        return response
