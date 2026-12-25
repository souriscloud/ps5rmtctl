"""HTTP + WebSocket API server exposing a warm PS5 session over the network.

Designed to run on an always-on machine on the PS5's LAN (e.g. a desktop) and be
reached from any device, ideally over a private overlay network like Tailscale.

Endpoints (JSON):
    GET  /                 -> touch web UI (no auth; contains no secrets)
    GET  /api/buttons      -> valid button names (no auth)
    POST /api/login        {token} -> sets the session cookie
    POST /api/logout       -> ends this browser's session
    GET  /api/status       -> console + session status            (auth)
    POST /api/wake         -> wake console from rest               (auth)
    POST /api/standby      -> put the console in rest mode         (auth)
    POST /api/reset        -> clear a stuck link: rest, wake, link (auth)
    POST /api/tap          {buttons:[...], delay?, gap?}           (auth)
    POST /api/press        {button}                                (auth)
    POST /api/release      {button}                                (auth)
    POST /api/hold         {button, duration?}                     (auth)
    POST /api/stick        {stick:'left'|'right', x, y}            (auth)
    POST /api/text         {text, submit?, wait?} -> type into the
                           console's open on-screen keyboard       (auth)
    POST /api/keyboard     {accept?} -> close that keyboard        (auth)
    GET  /ws               -> WebSocket; low-latency input stream  (auth)

Auth: API clients send ``Authorization: Bearer <token>``. Browsers sign in once
and then hold an HttpOnly session cookie derived from the token, which is
Origin-checked on state-changing requests and the WebSocket. Opening
``/?token=<token>`` exchanges it for the cookie and redirects to a clean URL;
that link has its own failure limit, so a third-party page that loads it cannot
lock anyone out of sign-in or the API.
Bind to your Tailscale IP to keep it off the open LAN.
"""
from __future__ import annotations

import asyncio
import json
import logging
import math
import os
import pathlib
import weakref
from typing import Dict, List, Optional, Set, Tuple, Union

from aiohttp import WSMsgType, web

from .auth import (
    SESSION_COOKIE,
    SESSION_MAX_AGE,
    LoginLimiter,
    SessionManager,
    TrustedProxies,
    client_ip,
    rate_limit_keys,
    same_origin,
    tokens_equal,
)
from .buttons import CANONICAL, UnknownButton, resolve
from .core import PS5Error
from .service import MAX_KEYBOARD_WAIT, ConsoleBusy, PS5Service, clamp_unit
from .webui import INDEX_HTML

_LOGGER = logging.getLogger(__name__)
ASSETS = pathlib.Path(__file__).parent / "assets"

_PROTECTED_PREFIXES = ("/api/", "/ws")
# Login and logout authenticate themselves; /api/buttons is the healthcheck.
_UNPROTECTED = ("/api/buttons", "/api/login", "/api/logout")
_SAFE_METHODS = ("GET", "HEAD", "OPTIONS")
_NO_STORE = {"Cache-Control": "no-store", "Referrer-Policy": "no-referrer"}
_PAGE_HEADERS = {
    "Referrer-Policy": "no-referrer",
    "X-Frame-Options": "DENY",
    "Content-Security-Policy": "frame-ancestors 'none'",
}
# Failures one connecting address may add across forwarded clients. Reaching it
# takes many distinct clients, since each stops counting at its own limit.
MAX_PEER_FAILURES = 100

# Input limits, so one request can't tie up the console session indefinitely.
MAX_HOLD_SECONDS = 30.0
MAX_TAP_SECONDS = 2.0
MAX_TAP_BUTTONS = 32
MAX_TEXT_CHARS = 256
MAX_WS_REF = 2**53 - 1  # the largest integer a browser can round-trip exactly


class BadRequest(ValueError):
    """Client sent a malformed or out-of-range request."""


def _parse_object(text: str) -> dict:
    try:
        data = json.loads(text)
    except (ValueError, RecursionError):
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
    try:
        value = float(value)
    except OverflowError:  # an integer too large for a float
        value = math.inf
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


def _flag(data: dict, key: str) -> bool:
    value = data.get(key, False)
    if not isinstance(value, bool):
        raise BadRequest(f"{key} must be true or false")
    return value


def _text_args(data: dict) -> tuple[str, bool, float]:
    text = data.get("text")
    if not isinstance(text, str):
        raise BadRequest("text must be a string")
    if len(text) > MAX_TEXT_CHARS:
        raise BadRequest(f"text is limited to {MAX_TEXT_CHARS} characters")
    if any(ord(c) < 32 for c in text):
        raise BadRequest("text must be a single line")
    return text, _flag(data, "submit"), _number(data, "wait", 0.0, MAX_KEYBOARD_WAIT)


def _bearer_token(request: web.Request) -> Optional[str]:
    """The Bearer credential, if any. Other schemes (e.g. a proxy's Basic auth) are ignored."""
    scheme, _, value = request.headers.get("Authorization", "").partition(" ")
    return value.strip() if scheme.lower() == "bearer" else None


def _peer_is_trusted(request: web.Request) -> bool:
    return request.remote in request.app["trusted_proxies"]


def _client_ip(request: web.Request) -> str:
    return client_ip(
        request.remote,
        request.headers.getall("X-Forwarded-For", []),
        request.app["trusted_proxies"],
    )


def _first_forwarded(request: web.Request, name: str) -> Optional[str]:
    """First value of an ``X-Forwarded-*`` header, only from a trusted proxy."""
    if not _peer_is_trusted(request):
        return None
    value = request.headers.get(name, "").split(",")[0].strip()
    return value or None


def _request_scheme(request: web.Request) -> Optional[str]:
    """The scheme the client used, or None if a proxy may be hiding it."""
    if request.secure:
        return "https"
    forwarded = _first_forwarded(request, "X-Forwarded-Proto")
    return forwarded.lower() if forwarded else None


def _origin_allowed(request: web.Request) -> bool:
    host = _first_forwarded(request, "X-Forwarded-Host") or request.headers.get("Host")
    return same_origin(request.headers.get("Origin"), host, _request_scheme(request))


def _limit_keys(request: web.Request) -> tuple[str, str | None]:
    return rate_limit_keys(
        request.remote,
        request.headers.getall("X-Forwarded-For", []),
        request.app["trusted_proxies"],
    )


def _retry_after(request: web.Request, client: str, peer: str | None) -> int:
    wait = request.app["limiter"].retry_after(client)
    if peer is not None:
        wait = max(wait, request.app["peer_limiter"].retry_after(peer))
    return wait


def _record_failure(request: web.Request, client: str, peer: str | None) -> None:
    request.app["limiter"].record_failure(client)
    if peer is not None:
        request.app["peer_limiter"].record_failure(peer)


def _too_many_attempts(retry_after: int) -> web.Response:
    return web.json_response(
        {"error": "too many attempts; try again later"},
        status=429,
        headers={"Retry-After": str(retry_after), **_NO_STORE},
    )


def _check_bearer(request: web.Request, supplied: str) -> Optional[web.Response]:
    """Validate a Bearer token. Failures share the login rate limit."""
    ip, peer = _limit_keys(request)
    retry_after = _retry_after(request, ip, peer)
    if retry_after:
        return _too_many_attempts(retry_after)
    if tokens_equal(supplied, request.app["token"]):
        return None
    _record_failure(request, ip, peer)
    _LOGGER.warning("Rejected API token from %s", ip)
    return web.json_response({"error": "unauthorized"}, status=401)


def _authenticate(request: web.Request) -> Optional[web.Response]:
    """Return an error response, or None if the request may proceed."""
    supplied = _bearer_token(request)
    if supplied is not None:
        return _check_bearer(request, supplied)
    session_id = request.app["sessions"].verify(request.cookies.get(SESSION_COOKIE))
    if session_id is None:
        return web.json_response({"error": "unauthorized"}, status=401)
    # Browsers attach cookies to cross-site requests, so anything that changes
    # state (including the WebSocket upgrade, a GET) must prove its origin.
    if (request.method not in _SAFE_METHODS or request.path == "/ws") and not _origin_allowed(request):
        _LOGGER.warning("Blocked cross-origin %s %s from %s", request.method, request.path, _client_ip(request))
        return web.json_response({"error": "cross-origin request blocked"}, status=403)
    request["session_id"] = session_id
    return None


@web.middleware
async def _auth_middleware(request: web.Request, handler):
    path = request.path
    needs_auth = path in _PROTECTED_PREFIXES or path.startswith("/api/")
    if path in _UNPROTECTED:
        needs_auth = False
    if needs_auth:
        denied = _authenticate(request)
        if denied is not None:
            return denied
    try:
        return await handler(request)
    except BadRequest as exc:
        return web.json_response({"error": str(exc)}, status=400)


def _cookie_secure(request: web.Request) -> bool:
    """Whether the session cookie must be HTTPS-only.

    An untrusted ``X-Forwarded-Proto`` is safe to honor here: it can only make
    the cookie stricter, and it keeps the cookie Secure if the proxy setting is
    missing or stale.
    """
    if _request_scheme(request) == "https":
        return True
    values = ",".join(request.headers.getall("X-Forwarded-Proto", []))
    if "https" not in (v.strip().lower() for v in values.split(",")):
        return False
    if not request.app["warnings"].get("untrusted_proxy"):
        request.app["warnings"]["untrusted_proxy"] = True
        _LOGGER.warning(
            "Request forwarded as HTTPS by a peer not in PS5RMTCTL_TRUSTED_PROXIES; "
            "add the proxy's address so client IPs and origins are read correctly."
        )
    return True


def _set_session_cookie(request: web.Request, response: web.StreamResponse) -> None:
    response.set_cookie(
        SESSION_COOKIE,
        request.app["sessions"].issue(),
        max_age=SESSION_MAX_AGE,
        path="/",
        httponly=True,
        samesite="Strict",
        secure=_cookie_secure(request),
    )


def _try_link_token(request: web.Request, supplied: str) -> bool:
    """Check a ``/?token=`` link. Failures only ever limit this link.

    Any website can make a visitor's browser request this URL, so it must not
    feed the limiter that guards sign-in and the API. Subresource loads (images,
    scripts) are not sign-in attempts at all.
    """
    if request.headers.get("Sec-Fetch-Mode", "navigate") != "navigate":
        return False
    limiter: LoginLimiter = request.app["link_limiter"]
    ip = _client_ip(request)
    if limiter.retry_after(ip):
        return False
    if tokens_equal(supplied, request.app["token"]):
        limiter.reset(ip)
        _LOGGER.info("Signed in by link: %s", ip)
        return True
    limiter.record_failure(ip)
    _LOGGER.warning("Failed sign-in link from %s", ip)
    return False


def _try_token(request: web.Request, supplied: str) -> Union[bool, int]:
    """Check a sign-in token: True, False, or seconds to wait if rate limited."""
    limiter: LoginLimiter = request.app["limiter"]
    ip, peer = _limit_keys(request)
    retry_after = _retry_after(request, ip, peer)
    if retry_after:
        _LOGGER.warning("Rate-limited sign-in from %s", ip)
        return retry_after
    if tokens_equal(supplied, request.app["token"]):
        limiter.reset(ip)
        _LOGGER.info("Signed in: %s", ip)
        return True
    _record_failure(request, ip, peer)
    _LOGGER.warning("Failed sign-in from %s", ip)
    return False


def _service(request: web.Request) -> PS5Service:
    return request.app["service"]


async def _run_action(coro):
    """Await a service action and map errors to JSON responses."""
    try:
        result = await coro
        return web.json_response({"ok": True, "result": result})
    except UnknownButton as exc:
        return web.json_response({"error": str(exc)}, status=400)
    except ConsoleBusy as exc:
        return web.json_response({"error": str(exc)}, status=409)
    except PS5Error as exc:
        return web.json_response({"error": str(exc)}, status=502)


# ----------------------------------------------------------------- HTTP routes
async def handle_index(request: web.Request) -> web.Response:
    supplied = request.query.get("token")
    if supplied is None:
        return web.Response(
            text=INDEX_HTML,
            content_type="text/html",
            headers=_PAGE_HEADERS,
        )
    # Old bookmark or shared link: swap the token for a cookie and get it out of
    # the address bar and history. A bad token just lands on the sign-in form.
    remaining = [(k, v) for k, v in request.query.items() if k != "token"]
    location = str(request.rel_url.with_query(remaining))
    response = web.Response(status=303, headers={"Location": location, **_NO_STORE})
    if _try_link_token(request, supplied):
        _set_session_cookie(request, response)
    return response


async def handle_login(request: web.Request) -> web.Response:
    if "Origin" in request.headers and not _origin_allowed(request):
        return web.json_response({"error": "cross-origin request blocked"}, status=403)
    data = await _json_body(request)
    supplied = data.get("token")
    if not isinstance(supplied, str) or not supplied:
        raise BadRequest("missing token")
    result = _try_token(request, supplied)
    if result is True:
        response = web.json_response({"ok": True}, headers=_NO_STORE)
        _set_session_cookie(request, response)
        return response
    if result is False:
        return web.json_response({"error": "invalid token"}, status=401, headers=_NO_STORE)
    return _too_many_attempts(result)


async def handle_logout(request: web.Request) -> web.Response:
    if "Origin" in request.headers and not _origin_allowed(request):
        return web.json_response({"error": "cross-origin request blocked"}, status=403)
    session_id = request.app["sessions"].revoke(request.cookies.get(SESSION_COOKIE))
    if session_id is not None:
        sockets = request.app["websockets"]
        matching = [ws for ws, sid in sockets.items() if sid == session_id]
        await asyncio.gather(*(ws.close(code=4401, message=b"signed out") for ws in matching))
    response = web.json_response({"ok": True}, headers=_NO_STORE)
    response.del_cookie(
        SESSION_COOKIE,
        path="/",
        httponly=True,
        samesite="Strict",
        secure=_cookie_secure(request),
    )
    return response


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


async def handle_standby(request: web.Request) -> web.Response:
    return await _run_action(_service(request).standby())


async def handle_reset(request: web.Request) -> web.Response:
    return await _run_action(_service(request).reset())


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


async def handle_text(request: web.Request) -> web.Response:
    text, submit, wait = _text_args(await _json_body(request))
    return await _run_action(_service(request).send_text(text, submit=submit, wait=wait))


async def handle_keyboard(request: web.Request) -> web.Response:
    accept = _flag(await _json_body(request), "accept")
    return await _run_action(_service(request).close_keyboard(accept=accept))


# ---------------------------------------------------------------- PWA assets
_MANIFEST = {
    "name": "PS5 Remote",
    "short_name": "PS5",
    "start_url": "/",
    "scope": "/",
    "display": "standalone",
    "orientation": "any",
    "background_color": "#07070c",
    "theme_color": "#07070c",
    "icons": [
        {"src": "/icon-180.png", "sizes": "180x180", "type": "image/png"},
        {"src": "/icon-512.png", "sizes": "512x512", "type": "image/png", "purpose": "any maskable"},
        {"src": "/icon.svg", "sizes": "any", "type": "image/svg+xml"},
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
const CACHE = 'ps5rmtctl-v2';
self.addEventListener('install', (e) => self.skipWaiting());
self.addEventListener('activate', (e) => e.waitUntil(caches.keys()
  .then((keys) => Promise.all(keys.filter((k) => k !== CACHE).map((k) => caches.delete(k))))
  .then(() => self.clients.claim())));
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


async def handle_png_icon(request: web.Request) -> web.Response:
    # iOS ignores SVG home-screen icons and falls back to a page screenshot.
    data = (ASSETS / f"icon-{request.match_info['size']}.png").read_bytes()
    return web.Response(body=data, content_type="image/png", headers={"Cache-Control": "max-age=86400"})


async def handle_sw(request: web.Request) -> web.Response:
    return web.Response(text=_SW_JS, content_type="application/javascript")


# ------------------------------------------------------------------- WebSocket
class _LinkGate:
    """Handles one client's input while the session is not ready.

    The input that triggers a link is remembered and applied once the link is
    up. Later input is collapsed rather than queued: a release cancels the held
    press, sticks keep only their latest position, and other buttons are refused
    so nothing replays in a burst the user never saw.
    """

    def __init__(self, service: PS5Service, ws: web.WebSocketResponse, owner: object):
        self.service = service
        self.ws = ws
        self.owner = owner
        self.task: Optional[asyncio.Future] = None
        self.pending: Optional[dict] = None
        self.applied = False  # the pending input is on the console; the rest is live
        self.sticks: Dict[str, Tuple[float, float]] = {}
        self.background: Set[asyncio.Future] = set()

    def intercept(self, action: str, data: dict) -> Optional[dict]:
        """Return the reply if the gate consumed this input, else None."""
        if self.task is None and self.service.session_ready:
            return None
        if self.applied and action != "stick":
            return None  # the link is up, so this goes straight to the service
        deferred = {"ok": True, "action": action, "linking": True}
        if action == "release":
            button = resolve(_button(data))
            if self.pending and self.pending["button"] == button:
                self.pending["released"] = True
            return deferred if self.task else None
        if action == "stick":
            side, x, y = _stick_args(data)
            x, y = clamp_unit(x), clamp_unit(y)
            if self.task is None and x == 0.0 and y == 0.0:
                return None  # centering never needs a link
            self.sticks[side] = (x, y)
            self._start()
            return deferred

        button = resolve(_button(data)) if action != "tap" else None
        if action == "press" and self.pending and self.pending["button"] == button:
            self.pending["released"] = False  # d-pad auto-repeat while linking
            return deferred
        if self.pending is not None:
            return {"error": "Still linking to the console; input ignored.", "linking": True}
        pending = {"action": action, "button": button, "released": False}
        if action == "tap":
            pending["buttons"] = [resolve(b) for b in _buttons(data)]
            pending["delay"] = _number(data, "delay", 0.1, MAX_TAP_SECONDS)
        elif action == "hold":
            pending["duration"] = _number(data, "duration", 1.0, MAX_HOLD_SECONDS)
        self.pending = pending  # only once it has validated
        self._start()
        return deferred

    def _start(self) -> None:
        if self.task is None:
            self.task = asyncio.ensure_future(self._finish_link())

    def spawn_hold(self, button: str, duration: float) -> None:
        """Run a timed hold without stalling this client's input loop."""
        self.spawn(self._run_hold(button, duration))

    def spawn(self, coro) -> None:
        task = asyncio.ensure_future(coro)
        self.background.add(task)
        task.add_done_callback(self.background.discard)

    async def _run_hold(self, button: str, duration: float) -> None:
        try:
            await self.service.hold(button, duration=duration, owner=self.owner)
        except (PS5Error, UnknownButton) as exc:
            await self._send({"error": str(exc)})

    async def _send(self, message: dict) -> None:
        if not self.ws.closed:
            try:
                await self.ws.send_json(message)
            except (ConnectionError, RuntimeError):
                pass

    async def _replay(self, pending: dict) -> None:
        action = pending["action"]
        if action == "tap":
            await self.service.tap(pending["buttons"], delay=pending["delay"])
        elif action == "hold":
            self.spawn_hold(pending["button"], pending["duration"])
        elif pending["released"]:  # let go while linking: still counts as one tap
            await self.service.tap([pending["button"]])
        else:
            await self.service.press(pending["button"], owner=self.owner)
            # From here a release must reach the service; the flag is not read again.
            self.pending, self.applied = None, True
            if pending["released"]:
                await self.service.release(pending["button"], owner=self.owner)

    async def _finish_link(self) -> None:
        try:
            await self._send({"linking": True})
            await self.service.ensure_connected()
            await self._send({"linked": True})
            if self.pending is not None:
                await self._replay(self.pending)
            self.pending, self.applied = None, True
            while self.sticks:
                side, (x, y) = self.sticks.popitem()
                await self.service.stick(side, x, y, owner=self.owner)
        except PS5Error as exc:
            await self._send({"error": str(exc), "link_failed": True})
        except Exception:
            _LOGGER.exception("Unexpected error while linking")
            await self._send({"error": "internal error", "link_failed": True})
        finally:
            self.pending = None
            self.applied = False
            self.sticks.clear()
            self.task = None

    async def close(self) -> None:
        tasks = list(self.background)
        if self.task is not None:
            tasks.append(self.task)
        for task in tasks:
            task.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)


def _message_ref(data: dict) -> int | None:
    """The client's correlation id, echoed on the direct reply to this message."""
    ref = data.get("ref")
    if isinstance(ref, int) and not isinstance(ref, bool) and 0 <= ref <= MAX_WS_REF:
        return ref
    return None


async def _handle_ws_message(gate: _LinkGate, data: dict) -> dict | None:
    """Apply one client message and return its direct reply, if it has one."""
    service, owner = gate.service, gate.owner
    action = data.get("action")
    if action in ("tap", "press", "release", "stick", "hold"):
        reply = gate.intercept(action, data)
        if reply is not None:
            return reply
    if action == "tap":
        await service.tap(_buttons(data), delay=_number(data, "delay", 0.1, MAX_TAP_SECONDS))
    elif action == "press":
        await service.press(_button(data), owner=owner)
    elif action == "release":
        await service.release(_button(data), owner=owner)
    elif action == "stick":
        await service.stick(*_stick_args(data), owner=owner)
    elif action == "hold":
        duration = _number(data, "duration", 1.0, MAX_HOLD_SECONDS)
        gate.spawn_hold(resolve(_button(data)), duration)
    elif action in ("wake", "connect"):
        # These can take a minute; run them through the gate's task so this
        # loop keeps reading (and Unlink keeps working) in the meantime.
        gate.spawn(_run_slow_action(gate, action))
        return None
    elif action == "text":
        text, submit, wait = _text_args(data)
        if wait > 0:
            # Waiting for the keyboard to open must not stall this client's input.
            gate.spawn(_run_text(gate, text, submit, wait, _message_ref(data)))
            return None
        await service.send_text(text, submit=submit)
    elif action == "keyboard":
        await service.close_keyboard(accept=_flag(data, "accept"))
    elif action == "disconnect":
        await service.disconnect()
    else:
        return {"error": f"unknown action: {action!r}"}
    return {"ok": True, "action": action}


async def _run_text(gate: _LinkGate, text: str, submit: bool, wait: float, ref: int | None) -> None:
    try:
        await gate.service.send_text(text, submit=submit, wait=wait)
        reply = {"ok": True, "action": "text"}
    except PS5Error as exc:
        reply = {"error": str(exc)}
    if ref is not None:
        reply["ref"] = ref
    await gate._send(reply)


async def _run_slow_action(gate: _LinkGate, action: str) -> None:
    try:
        await (gate.service.wake() if action == "wake" else gate.service.connect())
        await gate._send({"ok": True, "action": action})
    except PS5Error as exc:
        await gate._send({"error": str(exc)})


async def handle_ws(request: web.Request) -> web.WebSocketResponse:
    # A 10 s heartbeat notices a vanished phone within about 15 s, so a held
    # input doesn't stay down on the console for long.
    # The short close timeout keeps shutdown quick when a peer has vanished.
    ws = web.WebSocketResponse(heartbeat=10, timeout=2)
    await ws.prepare(request)
    service = _service(request)
    client = _client_ip(request)
    owner = object()
    gate = _LinkGate(service, ws, owner)
    sockets = request.app["websockets"]
    sockets[ws] = request.get("session_id")
    service.client_opened()
    _LOGGER.info("WebSocket client connected: %s", client)
    try:
        async for msg in ws:
            if msg.type != WSMsgType.TEXT:
                continue
            ref = None
            try:
                data = _parse_object(msg.data)
                ref = _message_ref(data)
                reply = await _handle_ws_message(gate, data)
            except (UnknownButton, BadRequest) as exc:
                reply = {"error": f"bad request: {exc}"}
            except PS5Error as exc:
                reply = {"error": str(exc)}
            except ConnectionError:
                raise
            except Exception:  # one bad message must not kill the client's socket
                _LOGGER.exception("Unexpected error handling a WebSocket message")
                reply = {"error": "internal error"}
            if reply is not None:
                if ref is not None:
                    reply["ref"] = ref
                await ws.send_json(reply)
    finally:
        sockets.pop(ws, None)
        await gate.close()
        # Client vanished (lock screen, network drop, tab close): make sure
        # nothing it was holding stays stuck down on the console.
        try:
            await service.release_owner(owner)
        except PS5Error:
            pass
        finally:
            service.client_closed()
        _LOGGER.info("WebSocket client disconnected: %s", client)
    return ws


async def _send_quietly(ws: web.WebSocketResponse, message: dict) -> None:
    try:
        await ws.send_json(message)
    except (ConnectionError, RuntimeError):
        pass


def build_app(
    service: PS5Service,
    token: str,
    trusted_proxies: Union[TrustedProxies, str, None] = None,
    revocations_path: str | os.PathLike | None = None,
) -> web.Application:
    app = web.Application(middlewares=[_auth_middleware])
    app["service"] = service
    app["token"] = token
    app["sessions"] = SessionManager(token, revocations_path=revocations_path)
    app["limiter"] = LoginLimiter()
    app["peer_limiter"] = LoginLimiter(max_failures=MAX_PEER_FAILURES)
    app["link_limiter"] = LoginLimiter()
    app["warnings"] = {}
    app["trusted_proxies"] = (
        trusted_proxies
        if isinstance(trusted_proxies, TrustedProxies)
        else TrustedProxies(trusted_proxies)
    )
    app["websockets"] = weakref.WeakKeyDictionary()
    app.add_routes([
        web.get("/", handle_index),
        web.get("/api/buttons", handle_buttons),
        web.post("/api/login", handle_login),
        web.post("/api/logout", handle_logout),
        web.get("/api/status", handle_status),
        web.post("/api/wake", handle_wake),
        web.post("/api/connect", handle_connect),
        web.post("/api/disconnect", handle_disconnect),
        web.post("/api/standby", handle_standby),
        web.post("/api/reset", handle_reset),
        web.post("/api/tap", handle_tap),
        web.post("/api/press", handle_press),
        web.post("/api/release", handle_release),
        web.post("/api/hold", handle_hold),
        web.post("/api/stick", handle_stick),
        web.post("/api/text", handle_text),
        web.post("/api/keyboard", handle_keyboard),
        web.get("/ws", handle_ws),
        web.get("/manifest.webmanifest", handle_manifest),
        web.get("/icon.svg", handle_icon),
        web.get("/icon-{size:180|512}.png", handle_png_icon),
        web.get("/sw.js", handle_sw),
    ])

    def _push_keyboard(state: dict) -> None:
        _push({"keyboard": state})

    def _push_changed() -> None:
        _push({"changed": True})

    def _push(message: dict) -> None:
        # Called from the session's network callback: send without blocking it.
        for ws in list(app["websockets"]):
            if not ws.closed:
                task = asyncio.ensure_future(_send_quietly(ws, message))
                app["push_tasks"].add(task)
                task.add_done_callback(app["push_tasks"].discard)

    app["push_tasks"] = set()

    async def _on_startup(app: web.Application):
        app["idle_task"] = asyncio.ensure_future(service.run_idle_watcher())
        service.keyboard_listeners.append(_push_keyboard)
        service.state_listeners.append(_push_changed)

    async def _on_shutdown(app: web.Application):
        # Without this, open sockets hold the process up past Docker's stop
        # grace period and cleanup never runs.
        await service.abort_link()
        sockets = list(app["websockets"])
        await asyncio.gather(*(ws.close(code=1001, message=b"server shutting down") for ws in sockets))

    async def _on_cleanup(app: web.Application):
        if _push_keyboard in service.keyboard_listeners:
            service.keyboard_listeners.remove(_push_keyboard)
        if _push_changed in service.state_listeners:
            service.state_listeners.remove(_push_changed)
        task = app.get("idle_task")
        if task:
            task.cancel()
        await service.close()

    app.on_startup.append(_on_startup)
    app.on_shutdown.append(_on_shutdown)
    app.on_cleanup.append(_on_cleanup)
    return app


def serve(
    service: PS5Service,
    token: str,
    host: str = "127.0.0.1",
    port: int = 8645,
    trusted_proxies: Union[TrustedProxies, str, None] = None,
    revocations_path: str | os.PathLike | None = None,
) -> None:
    """Blocking: run the API server until interrupted."""
    app = build_app(service, token, trusted_proxies, revocations_path)
    # No access log: a migration visit carries the token in its query string.
    web.run_app(app, host=host, port=port, print=None, access_log=None, shutdown_timeout=5)
