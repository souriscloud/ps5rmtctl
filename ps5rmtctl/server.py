"""HTTP + WebSocket API server exposing a warm PS5 session over the network.

Designed to run on an always-on machine on the PS5's LAN (e.g. a desktop) and be
reached from any device, ideally over a private overlay network like Tailscale.

Endpoints (JSON):
    GET  /                 -> touch web UI (no auth; contains no secrets)
    GET  /api/buttons      -> valid button names (no auth)
    GET  /api/status       -> console + session status            (auth)
    POST /api/wake         -> wake console from rest               (auth)
    POST /api/tap          {buttons:[...], delay?, gap?}           (auth)
    POST /api/press        {button}                                (auth)
    POST /api/release      {button}                                (auth)
    POST /api/hold         {button, duration?}                     (auth)
    POST /api/stick        {stick:'left'|'right', x, y}            (auth)
    GET  /ws               -> WebSocket; low-latency input stream  (auth)

Auth: a bearer token, supplied as ``Authorization: Bearer <token>`` or a
``?token=`` query parameter (the latter so browsers/WebSockets/PWAs can connect).
Bind to your Tailscale IP to keep it off the open LAN.
"""
from __future__ import annotations

import asyncio
import hmac
import json
import logging
import math
from typing import List

from aiohttp import WSMsgType, web

from .buttons import CANONICAL, UnknownButton
from .core import PS5Error
from .service import PS5Service
from .webui import INDEX_HTML

_LOGGER = logging.getLogger(__name__)

_PROTECTED_PREFIXES = ("/api/", "/ws")
_UNPROTECTED = ("/api/buttons",)

# Input limits, so one request can't tie up the console session indefinitely.
MAX_HOLD_SECONDS = 30.0
MAX_TAP_SECONDS = 2.0
MAX_TAP_BUTTONS = 32


class BadRequest(ValueError):
    """Client sent a malformed or out-of-range request."""


def _parse_object(text: str) -> dict:
    try:
        data = json.loads(text)
    except ValueError:
        raise BadRequest("invalid JSON") from None
    if not isinstance(data, dict):
        raise BadRequest("expected a JSON object")
    return data


async def _json_body(request: web.Request) -> dict:
    return _parse_object(await request.text())


def _number(data: dict, key: str, default: float, maximum: float) -> float:
    value = data.get(key, default)
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise BadRequest(f"{key} must be a number")
    value = float(value)
    if not math.isfinite(value) or not 0 <= value <= maximum:
        raise BadRequest(f"{key} must be between 0 and {maximum:g}")
    return value


def _button(data: dict):
    if "button" not in data:
        raise BadRequest("missing button")
    return data["button"]


def _buttons(data: dict) -> List:
    buttons = data.get("buttons") or [_button(data)]
    if not isinstance(buttons, list):
        raise BadRequest("buttons must be a list")
    if len(buttons) > MAX_TAP_BUTTONS:
        raise BadRequest(f"at most {MAX_TAP_BUTTONS} buttons")
    return buttons


def _stick_args(data: dict):
    side = data.get("stick", "left")
    side = side.strip().lower() if isinstance(side, str) else side
    if side not in ("left", "right"):
        raise BadRequest("stick must be 'left' or 'right'")
    return side, data.get("x", 0.0), data.get("y", 0.0)


def _check_token(request: web.Request, token: str) -> bool:
    supplied = request.headers.get("Authorization", "")
    if supplied.startswith("Bearer "):
        supplied = supplied[len("Bearer "):]
    if not supplied:
        supplied = request.query.get("token", "")
    # Compare bytes: compare_digest raises TypeError on non-ASCII str input.
    return hmac.compare_digest(
        supplied.encode("utf-8", "surrogateescape"), token.encode("utf-8", "surrogateescape")
    )


@web.middleware
async def _auth_middleware(request: web.Request, handler):
    token = request.app["token"]
    path = request.path
    needs_auth = path in _PROTECTED_PREFIXES or path.startswith("/api/")
    if path in _UNPROTECTED:
        needs_auth = False
    if needs_auth and not _check_token(request, token):
        return web.json_response({"error": "unauthorized"}, status=401)
    try:
        return await handler(request)
    except BadRequest as exc:
        return web.json_response({"error": str(exc)}, status=400)


def _service(request: web.Request) -> PS5Service:
    return request.app["service"]


async def _run_action(coro):
    """Await a service action and map errors to JSON responses."""
    try:
        result = await coro
        return web.json_response({"ok": True, "result": result})
    except UnknownButton as exc:
        return web.json_response({"error": str(exc)}, status=400)
    except PS5Error as exc:
        return web.json_response({"error": str(exc)}, status=502)


# ----------------------------------------------------------------- HTTP routes
async def handle_index(request: web.Request) -> web.Response:
    return web.Response(text=INDEX_HTML, content_type="text/html")


async def handle_buttons(request: web.Request) -> web.Response:
    return web.json_response({"buttons": CANONICAL})


async def handle_status(request: web.Request) -> web.Response:
    try:
        return web.json_response(await _service(request).status())
    except PS5Error as exc:
        return web.json_response({"error": str(exc)}, status=502)


async def handle_wake(request: web.Request) -> web.Response:
    return await _run_action(_service(request).wake())


async def handle_connect(request: web.Request) -> web.Response:
    return await _run_action(_service(request).connect())


async def handle_disconnect(request: web.Request) -> web.Response:
    return await _run_action(_service(request).disconnect())


async def handle_tap(request: web.Request) -> web.Response:
    data = await _json_body(request)
    buttons = _buttons(data)
    delay = _number(data, "delay", 0.1, MAX_TAP_SECONDS)
    gap = _number(data, "gap", 0.08, MAX_TAP_SECONDS)
    return await _run_action(_service(request).tap(buttons, delay=delay, gap=gap))


async def handle_press(request: web.Request) -> web.Response:
    data = await _json_body(request)
    return await _run_action(_service(request).press(_button(data)))


async def handle_release(request: web.Request) -> web.Response:
    data = await _json_body(request)
    return await _run_action(_service(request).release(_button(data)))


async def handle_hold(request: web.Request) -> web.Response:
    data = await _json_body(request)
    button = _button(data)
    duration = _number(data, "duration", 1.0, MAX_HOLD_SECONDS)
    return await _run_action(_service(request).hold(button, duration=duration))


async def handle_stick(request: web.Request) -> web.Response:
    data = await _json_body(request)
    return await _run_action(_service(request).stick(*_stick_args(data)))


# ---------------------------------------------------------------- PWA assets
_MANIFEST = {
    "name": "PS5 Remote",
    "short_name": "PS5",
    "start_url": "/",
    "scope": "/",
    "display": "standalone",
    "orientation": "portrait",
    "background_color": "#07070c",
    "theme_color": "#07070c",
    "icons": [
        {"src": "/icon.svg", "sizes": "any", "type": "image/svg+xml", "purpose": "any maskable"},
    ],
}

_ICON_SVG = (
    '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 512 512">'
    '<defs><linearGradient id="g" x1="0" y1="0" x2="1" y2="1">'
    '<stop offset="0" stop-color="#3b82f6"/><stop offset="1" stop-color="#7c5cff"/>'
    "</linearGradient></defs>"
    '<rect width="512" height="512" rx="116" fill="#0d0d16"/>'
    '<rect x="48" y="48" width="416" height="416" rx="92" fill="url(#g)"/>'
    '<text x="256" y="338" font-family="Arial,Helvetica,sans-serif" font-size="232" '
    'font-weight="bold" text-anchor="middle" fill="#fff">PS</text>'
    "</svg>"
)

# Minimal service worker. The client only registers it in a secure context
# (HTTPS / localhost) — e.g. behind Tailscale Serve — so over a bare HTTP LAN
# it never runs. Present so the app is a real installable PWA when fronted by TLS.
_SW_JS = """\
const CACHE = 'ps5rmtctl-v1';
self.addEventListener('install', (e) => self.skipWaiting());
self.addEventListener('activate', (e) => e.waitUntil(self.clients.claim()));
self.addEventListener('fetch', (e) => {
  const url = new URL(e.request.url);
  if (url.pathname === '/icon.svg' || url.pathname === '/manifest.webmanifest') {
    e.respondWith(caches.open(CACHE).then((c) =>
      c.match(e.request).then((hit) => hit || fetch(e.request).then((res) => {
        c.put(e.request, res.clone()); return res;
      }))));
  }
});
"""


async def handle_manifest(request: web.Request) -> web.Response:
    return web.json_response(_MANIFEST, content_type="application/manifest+json")


async def handle_icon(request: web.Request) -> web.Response:
    return web.Response(text=_ICON_SVG, content_type="image/svg+xml")


async def handle_sw(request: web.Request) -> web.Response:
    return web.Response(text=_SW_JS, content_type="application/javascript")


# ------------------------------------------------------------------- WebSocket
async def handle_ws(request: web.Request) -> web.WebSocketResponse:
    ws = web.WebSocketResponse(heartbeat=30)
    await ws.prepare(request)
    service = _service(request)
    _LOGGER.info("WebSocket client connected: %s", request.remote)
    try:
        async for msg in ws:
            if msg.type != WSMsgType.TEXT:
                continue
            try:
                data = _parse_object(msg.data)
                action = data.get("action")
                if action == "tap":
                    await service.tap(
                        _buttons(data), delay=_number(data, "delay", 0.1, MAX_TAP_SECONDS)
                    )
                elif action == "press":
                    await service.press(_button(data))
                elif action == "release":
                    await service.release(_button(data))
                elif action == "stick":
                    await service.stick(*_stick_args(data))
                elif action == "hold":
                    await service.hold(
                        _button(data), duration=_number(data, "duration", 1.0, MAX_HOLD_SECONDS)
                    )
                elif action == "wake":
                    await service.wake()
                elif action == "connect":
                    await service.connect()
                elif action == "disconnect":
                    await service.disconnect()
                else:
                    await ws.send_json({"error": f"unknown action: {action!r}"})
                    continue
                await ws.send_json({"ok": True, "action": action})
            except (UnknownButton, BadRequest) as exc:
                await ws.send_json({"error": f"bad request: {exc}"})
            except PS5Error as exc:
                await ws.send_json({"error": str(exc)})
    finally:
        # Client vanished (lock screen, network drop, tab close): make sure
        # nothing it was holding stays stuck down on the console.
        try:
            await service.release_all()
        except PS5Error:
            pass
        _LOGGER.info("WebSocket client disconnected: %s", request.remote)
    return ws


def build_app(service: PS5Service, token: str) -> web.Application:
    app = web.Application(middlewares=[_auth_middleware])
    app["service"] = service
    app["token"] = token
    app.add_routes([
        web.get("/", handle_index),
        web.get("/api/buttons", handle_buttons),
        web.get("/api/status", handle_status),
        web.post("/api/wake", handle_wake),
        web.post("/api/connect", handle_connect),
        web.post("/api/disconnect", handle_disconnect),
        web.post("/api/tap", handle_tap),
        web.post("/api/press", handle_press),
        web.post("/api/release", handle_release),
        web.post("/api/hold", handle_hold),
        web.post("/api/stick", handle_stick),
        web.get("/ws", handle_ws),
        web.get("/manifest.webmanifest", handle_manifest),
        web.get("/icon.svg", handle_icon),
        web.get("/sw.js", handle_sw),
    ])

    async def _on_startup(app: web.Application):
        app["idle_task"] = asyncio.ensure_future(service.run_idle_watcher())

    async def _on_cleanup(app: web.Application):
        task = app.get("idle_task")
        if task:
            task.cancel()
        await service.close()

    app.on_startup.append(_on_startup)
    app.on_cleanup.append(_on_cleanup)
    return app


def serve(service: PS5Service, token: str, host: str = "127.0.0.1", port: int = 8645) -> None:
    """Blocking: run the API server until interrupted."""
    app = build_app(service, token)
    web.run_app(app, host=host, port=port, print=None)
