"""Starlette application: static UI, access links, WebSockets for browsers and devices, admin pages."""

from __future__ import annotations

import asyncio
import base64
import contextlib
import hashlib
import json
import logging
import os
import secrets
import time
from pathlib import Path

import segno
from starlette.applications import Starlette
from starlette.middleware import Middleware
from starlette.middleware.base import BaseHTTPMiddleware
from starlette.requests import Request
from starlette.responses import FileResponse, HTMLResponse, JSONResponse, PlainTextResponse, RedirectResponse, Response
from starlette.routing import Mount, Route, WebSocketRoute
from starlette.websockets import WebSocket, WebSocketDisconnect

from . import admin_page
from .auth import COOKIE_NAME, SESSION_DAYS, RateLimiter, new_admin_session, verify_session
from .config import ServerConfig
from .firmware import FirmwareError, inspect_image
from .hub import Client, Hub
from .store import AccessLink, AuditLog, FirmwareImage, StateStore, new_token
from .webapp import MIN_CLIENT_PROTOCOL, VersionedStaticFiles, render_page, web_version

log = logging.getLogger("tylo.server")

WEB_DIR = Path(os.environ.get("TYLO_WEB") or Path(__file__).resolve().parent.parent.parent / "web")
MAX_FIRMWARE_BYTES = 4 * 1024 * 1024


def link_id(link: AccessLink) -> str:
    return hashlib.sha256(link.token.encode()).hexdigest()[:10]


class SecurityHeaders(BaseHTTPMiddleware):
    async def dispatch(self, request, call_next):
        response = await call_next(request)
        response.headers.setdefault("Referrer-Policy", "no-referrer")
        response.headers.setdefault("X-Content-Type-Options", "nosniff")
        response.headers.setdefault("X-Frame-Options", "DENY")
        response.headers.setdefault(
            "Content-Security-Policy",
            "default-src 'self'; img-src 'self' data:; style-src 'self' 'unsafe-inline'; connect-src 'self'; frame-ancestors 'none'",
        )
        return response


def create_app(config: ServerConfig, web_dir: Path = WEB_DIR) -> Starlette:
    store = StateStore(config.data_dir)
    audit = AuditLog(config.data_dir, config.audit_days)
    hub = Hub(audit=audit, app_version=lambda: web_version(web_dir))
    for name in config.device_tokens:
        hub.device(name)
    limiter = RateLimiter()

    # -- helpers --------------------------------------------------------------------------------

    def is_secure(request: Request | WebSocket) -> bool:
        return config.dev or request.url.scheme in ("https", "wss")

    def is_admin(request: Request | WebSocket) -> bool:
        if verify_session(store.state.cookie_secret, request.cookies.get(COOKIE_NAME)) is not None:
            return True
        auth = request.headers.get("authorization", "")
        if auth.lower().startswith("basic "):
            try:
                user, _, password = base64.b64decode(auth[6:]).decode().partition(":")
            except ValueError:
                return False
            return user == "admin" and bool(config.admin_password) and secrets.compare_digest(password, config.admin_password)
        return False

    def device_for_bearer(request: Request | WebSocket) -> str | None:
        auth = request.headers.get("authorization", "")
        if not auth.lower().startswith("bearer "):
            return None
        token = auth[7:].strip()
        for name, expected in config.device_tokens.items():
            if secrets.compare_digest(token, expected):
                return name
        return None

    def client_ip(request: Request) -> str:
        return request.client.host if request.client else "?"

    def wants_json(request: Request) -> bool:
        return "application/json" in request.headers.get("accept", "") or request.url.path.startswith("/admin/api/")

    def app_page() -> HTMLResponse:
        return HTMLResponse(render_page(web_dir), headers={"Cache-Control": "no-store"})

    # -- public pages ---------------------------------------------------------------------------

    async def home(request: Request) -> Response:
        if is_admin(request):
            return app_page()
        return HTMLResponse(admin_page.landing(), status_code=200)

    async def access_link_redirect(request: Request) -> Response:
        return RedirectResponse(f"/a/{request.path_params['token']}/", status_code=307)

    async def access_link_page(request: Request) -> Response:
        if store.link_for_token(request.path_params["token"]) is None:
            return HTMLResponse(admin_page.invalid_link(), status_code=404)
        return app_page()

    def manifest(start_url: str) -> JSONResponse:
        return JSONResponse(
            {
                "name": "Sauna",
                "short_name": "Sauna",
                "start_url": start_url,
                "scope": start_url,
                "display": "standalone",
                "background_color": "#2b2c2f",
                "theme_color": "#000000",
                "icons": [
                    {"src": "/static/icons/icon-192.png", "sizes": "192x192", "type": "image/png"},
                    {"src": "/static/icons/icon-512.png", "sizes": "512x512", "type": "image/png"},
                ],
            },
            media_type="application/manifest+json",
            headers={"Cache-Control": "no-store"},
        )

    async def link_manifest(request: Request) -> Response:
        token = request.path_params["token"]
        if store.link_for_token(token) is None:
            return PlainTextResponse("not found", status_code=404)
        return manifest(f"/a/{token}/")

    async def root_manifest(request: Request) -> Response:
        return manifest("/")

    async def healthz(request: Request) -> Response:
        return JSONResponse({"ok": True, "devices": {n: d.online for n, d in hub.devices.items()}})

    # -- websockets -----------------------------------------------------------------------------

    async def check_protocol(ws: WebSocket, auth: dict) -> bool:
        """Tells an app too old to talk to this server to reload; apps before versioning send none."""
        protocol = auth.get("protocol", 0)
        if isinstance(protocol, int) and protocol >= MIN_CLIENT_PROTOCOL:
            return True
        await ws.send_json({"type": "reload", "reason": "protocol"})
        await ws.close(code=4004)
        return False

    async def ws_client(ws: WebSocket) -> None:
        await ws.accept()
        client: Client | None = None
        try:
            if is_admin(ws):
                client = Client(ws=ws, who="admin", role="admin")
            else:
                try:
                    first = await asyncio.wait_for(ws.receive_json(), 10)
                except (TimeoutError, json.JSONDecodeError, KeyError):
                    await ws.close(code=4001)
                    return
                link = store.link_for_token(str(first.get("token", ""))) if first.get("type") == "auth" else None
                if link is None:
                    await ws.send_json({"type": "error", "error": "invalid_link"})
                    await ws.close(code=4003)
                    return
                client = Client(ws=ws, who=link.label, role="regular", token=link.token)
                if not await check_protocol(ws, first):
                    return
            await hub.client_connected(client)
            while True:
                msg = await ws.receive_json()
                if msg.get("type") == "cmd":
                    if client.role == "regular" and store.link_for_token(client.token or "") is None:
                        await ws.send_json({"type": "error", "error": "invalid_link"})
                        await ws.close(code=4003)
                        return
                    await hub.client_command(client, msg)
                elif msg.get("type") == "auth":  # Admins send one too, though the cookie suffices.
                    if not await check_protocol(ws, msg):
                        return
                elif msg.get("type") == "ping":
                    await ws.send_json({"type": "pong"})
        except (WebSocketDisconnect, RuntimeError):
            pass
        except json.JSONDecodeError:
            with contextlib.suppress(Exception):
                await ws.close(code=4002)
        finally:
            if client:
                await hub.client_disconnected(client)

    async def ws_device(ws: WebSocket) -> None:
        name = device_for_bearer(ws)
        if name is None:
            log.warning("device websocket with bad token from %s", ws.client.host if ws.client else "?")
            await ws.close(code=4003)
            return
        await ws.accept()
        await hub.device_connected(name, ws)
        settings_sent.pop(name, None)
        await sync_device_settings()
        try:
            while True:
                try:
                    msg = await ws.receive_json()
                except json.JSONDecodeError:
                    continue
                if isinstance(msg, dict):
                    await hub.device_message(name, msg)
        except (WebSocketDisconnect, RuntimeError):
            pass
        finally:
            await hub.device_disconnected(name, ws)

    # -- firmware download (devices) ------------------------------------------------------------

    async def firmware_download(request: Request) -> Response:
        if device_for_bearer(request) is None and not is_admin(request):
            return PlainTextResponse("forbidden", status_code=403)
        name = request.path_params["file"]
        if not any(img.file == name for img in store.state.firmware):
            return PlainTextResponse("not found", status_code=404)
        return FileResponse(store.firmware_dir / name, media_type="application/octet-stream")

    # -- admin ----------------------------------------------------------------------------------

    def admin_context() -> dict:
        st = store.state
        links = []
        for link in st.access_links:
            links.append(
                {
                    "id": link_id(link),
                    "label": link.label,
                    "url": f"{config.public_url}/a/{link.token}/",
                    "created": link.created,
                    "revoked": link.revoked,
                    "last_used": audit.last_seen.get(link.label),
                    "last_control": audit.last_control.get(link.label),
                }
            )
        return {
            "error": store.error,
            "links": links,
            "firmware": [f.to_yaml() for f in st.firmware],
            "devices": [{**d.to_json(), "leds": st.device(d.name).leds} for d in hub.devices.values()],
            "audit": list(reversed(audit.tail(200))),
            "public_url": config.public_url,
        }

    def done(request: Request, payload: dict | None = None, status: int = 200) -> Response:
        if wants_json(request):
            return JSONResponse(payload or {"ok": True}, status_code=status)
        if status >= 400:
            return HTMLResponse(admin_page.message((payload or {}).get("error", "error")), status_code=status)
        return RedirectResponse("/admin", status_code=303)

    async def admin(request: Request) -> Response:
        if not is_admin(request):
            return HTMLResponse(admin_page.login(secure=is_secure(request)))
        return HTMLResponse(admin_page.dashboard(admin_context()), headers={"Cache-Control": "no-store"})

    async def admin_login(request: Request) -> Response:
        ip = client_ip(request)
        if not is_secure(request):
            return HTMLResponse(admin_page.login(secure=False, error="Refusing to log in over plain HTTP."), status_code=400)
        if limiter.blocked(ip):
            return HTMLResponse(
                admin_page.login(secure=True, error="Too many attempts; try again in a few minutes."), status_code=429
            )
        form = await request.form()
        password = str(form.get("password", ""))
        if not config.admin_password or not secrets.compare_digest(password, config.admin_password):
            limiter.fail(ip)
            audit.write("admin_login", ok=False, ip=ip)
            return HTMLResponse(admin_page.login(secure=True, error="Wrong password."), status_code=403)
        audit.write("admin_login", ok=True, ip=ip)
        resp = RedirectResponse("/admin", status_code=303)
        resp.set_cookie(
            COOKIE_NAME,
            new_admin_session(store.state.cookie_secret),
            max_age=SESSION_DAYS * 86400,
            httponly=True,
            secure=not config.dev,
            samesite="strict",
        )
        return resp

    async def admin_logout(request: Request) -> Response:
        resp = RedirectResponse("/admin", status_code=303)
        resp.delete_cookie(COOKIE_NAME)
        return resp

    def require_admin(handler):
        async def wrapped(request: Request) -> Response:
            if not is_admin(request):
                return done(request, {"ok": False, "error": "admin login required"}, 401)
            return await handler(request)

        return wrapped

    async def _body(request: Request) -> dict:
        if request.headers.get("content-type", "").startswith("application/json"):
            body = await request.json()
            return body if isinstance(body, dict) else {}
        return {k: v for k, v in (await request.form()).items() if isinstance(v, str)}

    def find_link(lid: str) -> AccessLink | None:
        return next((link for link in store.state.access_links if link_id(link) == lid or link.label == lid), None)

    @require_admin
    async def admin_status(request: Request) -> Response:
        return JSONResponse(admin_context())

    @require_admin
    async def link_create(request: Request) -> Response:
        label = (await _body(request)).get("label", "").strip()[:60]
        if not label:
            return done(request, {"ok": False, "error": "a label is required"}, 400)
        link = AccessLink(label=label, token=new_token())
        store.update(lambda st: st.access_links.append(link))
        audit.write("link_created", label=label)
        return done(request, {"ok": True, "id": link_id(link), "label": label, "url": f"{config.public_url}/a/{link.token}/"})

    async def _link_action(request: Request, action: str) -> Response:
        lid = request.path_params["lid"]
        link = find_link(lid)
        if link is None:
            return done(request, {"ok": False, "error": "no such link"}, 404)
        label = link.label

        def mutate(st):
            for item in st.access_links:
                if item.token == link.token:
                    if action == "revoke":
                        item.revoked = True
                    elif action == "restore":
                        item.revoked = False
                    elif action == "rotate":
                        item.token = new_token()
                        item.revoked = False
            if action == "delete":
                st.access_links[:] = [i for i in st.access_links if i.token != link.token]

        store.update(mutate)
        audit.write(f"link_{action}", label=label)
        await hub.kick_tokens({x.token for x in store.state.access_links if not x.revoked})
        return done(request)

    def link_action(action: str):
        @require_admin
        async def handler(request: Request) -> Response:
            return await _link_action(request, action)

        return handler

    @require_admin
    async def link_qr(request: Request) -> Response:
        link = find_link(request.path_params["lid"])
        if link is None:
            return PlainTextResponse("not found", status_code=404)
        qr = segno.make(f"{config.public_url}/a/{link.token}/", error="m")
        return Response(
            qr.svg_inline(scale=6, dark="#000", light="#fff"), media_type="image/svg+xml", headers={"Cache-Control": "no-store"}
        )

    @require_admin
    async def firmware_upload(request: Request) -> Response:
        if request.headers.get("content-type", "").startswith("multipart/"):
            form = await request.form(max_part_size=MAX_FIRMWARE_BYTES)
            upload = form.get("file")
            if upload is None or isinstance(upload, str):
                return done(request, {"ok": False, "error": "no file"}, 400)
            data = await upload.read()
        else:
            data = await request.body()
        if len(data) > MAX_FIRMWARE_BYTES:
            return done(request, {"ok": False, "error": "file too large"}, 400)
        try:
            info = inspect_image(data)
        except FirmwareError as e:
            return done(request, {"ok": False, "error": str(e)}, 400)
        fname = f"{info['version']}.bin"
        (store.firmware_dir / fname).write_bytes(data)
        image = FirmwareImage(version=info["version"], file=fname, sha256=info["sha256"], size=info["size"])

        def mutate(st):
            st.firmware[:] = [f for f in st.firmware if f.version != image.version] + [image]

        store.update(mutate)
        audit.write("firmware_uploaded", version=info["version"], sha256=info["sha256"], size=info["size"])
        return done(request, {"ok": True, **info})

    # -- device settings (LEDs) -----------------------------------------------------------------

    settings_sent: dict[str, bool] = {}  # device -> the LED setting last sent on its current connection

    async def sync_device_settings() -> None:
        """Sends each online bridge its settings when they differ from what it was last sent (also
        picks up hand edits of state.yaml)."""
        st = store.state
        for name, dev in hub.devices.items():
            if not dev.online:
                settings_sent.pop(name, None)
                continue
            want = st.device(name).leds
            if settings_sent.get(name) != want and await hub.send_to_device(name, {"type": "leds", "on": want}):
                settings_sent[name] = want

    @require_admin
    async def leds_set(request: Request) -> Response:
        body = await _body(request)
        device = str(body.get("device", ""))
        on = body.get("on")
        on = on if isinstance(on, bool) else str(on).lower() in ("1", "true", "on", "yes")
        if device not in hub.devices:
            return done(request, {"ok": False, "error": f"no device {device!r}"}, 404)

        def mutate(st):
            st.devices[device] = st.device(device)
            st.devices[device].leds = on

        store.update(mutate)
        audit.write("leds", device=device, on=on)
        await sync_device_settings()
        return done(request)

    @require_admin
    async def ota_push(request: Request) -> Response:
        body = await _body(request)
        device, version = str(body.get("device", "")), str(body.get("version", ""))
        image = next((f for f in store.state.firmware if f.version == version), None)
        if image is None:
            return done(request, {"ok": False, "error": f"no firmware {version!r}"}, 404)
        msg = {"type": "ota", "version": image.version, "url": f"/fw/{image.file}", "sha256": image.sha256, "size": image.size}
        if not await hub.send_to_device(device, msg):
            return done(request, {"ok": False, "error": f"device {device!r} is offline"}, 409)
        hub.device(device).ota = {"status": "requested", "version": version, "detail": None, "progress": None}
        audit.write("ota_push", device=device, version=version)
        return done(request)

    async def watch_revocations() -> None:
        next_prune = time.monotonic() + 3600
        while True:
            await asyncio.sleep(5)
            try:
                await sync_device_settings()
            except Exception as e:  # noqa: BLE001
                log.warning("device settings sync failed: %s", e)
            if time.monotonic() > next_prune:
                next_prune = time.monotonic() + 3600
                try:
                    audit.prune()
                except Exception as e:  # noqa: BLE001
                    log.warning("audit pruning failed: %s", e)
            try:
                valid = {x.token for x in store.state.access_links if not x.revoked}
                await hub.kick_tokens(valid)
            except Exception as e:  # noqa: BLE001
                log.warning("revocation check failed: %s", e)

    @contextlib.asynccontextmanager
    async def lifespan(app):
        task = asyncio.create_task(watch_revocations())
        yield
        task.cancel()

    routes = [
        Route("/", home),
        Route("/manifest.webmanifest", root_manifest),
        Route("/healthz", healthz),
        Route("/a/{token}", access_link_redirect),
        Route("/a/{token}/", access_link_page),
        Route("/a/{token}/manifest.webmanifest", link_manifest),
        WebSocketRoute("/ws/client", ws_client),
        WebSocketRoute("/ws/device", ws_device),
        Route("/fw/{file}", firmware_download),
        Route("/admin", admin),
        Route("/admin/login", admin_login, methods=["POST"]),
        Route("/admin/logout", admin_logout, methods=["POST"]),
        Route("/admin/links", link_create, methods=["POST"]),
        Route("/admin/links/{lid}/revoke", link_action("revoke"), methods=["POST"]),
        Route("/admin/links/{lid}/restore", link_action("restore"), methods=["POST"]),
        Route("/admin/links/{lid}/rotate", link_action("rotate"), methods=["POST"]),
        Route("/admin/links/{lid}/delete", link_action("delete"), methods=["POST"]),
        Route("/admin/links/{lid}/qr.svg", link_qr),
        Route("/admin/firmware", firmware_upload, methods=["POST"]),
        Route("/admin/ota", ota_push, methods=["POST"]),
        Route("/admin/leds", leds_set, methods=["POST"]),
        Route("/admin/api/status", admin_status),
        Route("/admin/api/links", link_create, methods=["POST"]),
        Route("/admin/api/links/{lid}/revoke", link_action("revoke"), methods=["POST"]),
        Route("/admin/api/links/{lid}/rotate", link_action("rotate"), methods=["POST"]),
        Route("/admin/api/firmware", firmware_upload, methods=["POST"]),
        Route("/admin/api/ota", ota_push, methods=["POST"]),
        Route("/admin/api/leds", leds_set, methods=["POST"]),
        Mount("/static", VersionedStaticFiles(directory=web_dir), name="static"),
    ]
    app = Starlette(routes=routes, middleware=[Middleware(SecurityHeaders)], lifespan=lifespan)
    app.state.hub = hub
    app.state.store = store
    app.state.audit = audit
    return app
