"""Hardware-free tests: button mapping + interactive-remote key parser.

Run with:  .venv/bin/python tests/test_offline.py
(or under pytest if installed). No PS5 or network required.
"""
import sys

from pyremoteplay.controller import Controller

from ps5rmtctl.buttons import ALIASES, CANONICAL, UnknownButton, resolve
from ps5rmtctl.cli import _REMOTE_KEYS, _parse_remote


def test_canonical_matches_library():
    assert set(CANONICAL) == set(Controller.buttons())


def test_aliases_and_keys_are_valid_buttons():
    real = set(Controller.buttons())
    for alias, canonical in ALIASES.items():
        assert canonical in real, f"alias {alias}->{canonical}"
    for seq, canonical in _REMOTE_KEYS.items():
        assert canonical in real, f"key {seq!r}->{canonical}"


def test_resolve():
    assert resolve("home") == "PS"
    assert resolve("PAUSE") == "OPTIONS"
    assert resolve("option") == "OPTIONS"
    assert resolve("x") == "CROSS"
    assert resolve("CROSS") == "CROSS"
    for bad in ("", "  ", "wobble", None):
        try:
            resolve(bad)  # type: ignore[arg-type]
        except UnknownButton:
            continue
        raise AssertionError(f"expected UnknownButton for {bad!r}")


def test_remote_parser():
    assert list(_parse_remote(b"\x1b[A\x1b[B")) == ["UP", "DOWN"]
    assert list(_parse_remote(b"\x1b[C\x1b[D")) == ["RIGHT", "LEFT"]
    assert list(_parse_remote(b"\r")) == ["CROSS"]
    assert list(_parse_remote(b" ")) == ["CROSS"]
    assert list(_parse_remote(b"\x7f")) == ["CIRCLE"]
    # quit short-circuits the rest of the chunk
    assert list(_parse_remote(b"xqz")) == ["CIRCLE", "QUIT"]
    # unknown bytes are ignored, known ones still parsed
    assert list(_parse_remote(b"AzB")) == ["CROSS"]  # 'z'->CROSS; 'A'/'B' ignored


def test_server_auth_and_routes():
    from aiohttp.test_utils import make_mocked_request

    from ps5rmtctl.server import _bearer_token, build_app
    from ps5rmtctl.service import PS5Service

    req = make_mocked_request("GET", "/api/status", headers={"Authorization": "Bearer abc"})
    assert _bearer_token(req) == "abc"
    # A proxy's Basic auth is not a token attempt.
    basic = make_mocked_request("GET", "/api/status", headers={"Authorization": "Basic abc"})
    assert _bearer_token(basic) is None

    app = build_app(PS5Service("1.2.3.4", "u"), "tok")
    paths = {r.resource.canonical for r in app.router.routes()}
    expected = {"/", "/ws", "/api/status", "/api/connect", "/api/disconnect",
                "/api/tap", "/api/press", "/api/release", "/api/hold", "/api/wake"}
    assert expected <= paths, expected - paths


def test_stick_clamp():
    from ps5rmtctl.service import clamp_unit

    assert clamp_unit(2.0) == 1.0
    assert clamp_unit(-2.0) == -1.0
    assert clamp_unit(0.5) == 0.5
    assert clamp_unit("nope") == 0.0
    assert clamp_unit(None) == 0.0
    assert clamp_unit(float("nan")) == 0.0


def test_routes_include_stick_and_pwa():
    from ps5rmtctl.server import build_app
    from ps5rmtctl.service import PS5Service

    app = build_app(PS5Service("1.2.3.4", "u"), "tok")
    paths = {r.resource.canonical for r in app.router.routes()}
    for p in ("/api/stick", "/manifest.webmanifest", "/icon.svg", "/sw.js"):
        assert p in paths, p


def test_webui_has_sticks_and_pwa():
    from ps5rmtctl.webui import INDEX_HTML as html

    assert 'data-stick="left"' in html and 'data-stick="right"' in html
    assert "manifest.webmanifest" in html
    assert "serviceWorker" in html
    assert "STICK_KEYS" in html


class _FakeController:
    def __init__(self):
        self.calls = []

    async def async_button(self, button, action, delay=0):
        self.calls.append((button, action))

    def stick(self, side, point):
        self.calls.append(("stick", side, point))

    def update_sticks(self):
        pass


class _FakeSession:
    is_ready = True
    error = ""
    stopped = False

    def stop(self):
        self.stopped = True


class _FakeDevice:
    """A console in rest mode that records wakeups and sessions."""

    status_name = "standby"
    app_name = None

    def __init__(self, on=False):
        self.is_on = on
        self.session = None
        self.controller = _FakeController()
        self.wakeups = 0
        self.online = True
        self.connects = 0

    def disconnect(self):
        self.session = None

    @property
    def status(self):
        return {"status-code": 200 if self.is_on else 620}

    async def async_get_status(self):
        return self.status if self.online else {}

    def wakeup(self, user=None):
        self.wakeups += 1
        self.is_on = True

    async def async_wait_for_wakeup(self, timeout):
        return True

    def create_session(self, user, loop=None, receiver=None):
        self.session = _FakeSession()
        return self.session

    async def connect(self):
        self.connects += 1
        return True

    async def async_wait_for_session(self, timeout):
        return True


BEARER = {"Authorization": "Bearer tok"}
GOOD_TOKEN = "a-sufficiently-long-token"


def _fake_service(on=False):
    from ps5rmtctl.service import PS5Service

    service = PS5Service("192.0.2.1", "u", idle_timeout=0, cooldown=0)
    service.ps5.device = _FakeDevice(on=on)
    return service, service.ps5.device


def test_idle_inputs_never_wake_or_link():
    import asyncio

    service, device = _fake_service()

    async def scenario():
        await service.stick("left", 0, 0)
        await service.release("CROSS")

    asyncio.run(scenario())
    assert device.wakeups == 0 and device.session is None


def test_hold_does_not_block_disconnect():
    import asyncio

    service, device = _fake_service(on=True)

    async def scenario():
        hold = asyncio.ensure_future(service.hold("R2", duration=5))
        await asyncio.sleep(0.01)
        await asyncio.wait_for(service.disconnect(), 0.5)
        hold.cancel()
        await asyncio.gather(hold, return_exceptions=True)

    asyncio.run(scenario())
    assert device.session is None


def test_bad_input_gets_clean_errors():
    import asyncio

    from aiohttp.test_utils import TestClient, TestServer

    from ps5rmtctl.server import build_app

    service, _ = _fake_service(on=True)

    async def scenario():
        async with TestClient(TestServer(build_app(service, "tok"))) as client:
            for path, body in (
                ("/api/tap", "not json"),
                ("/api/press", "{}"),
                ("/api/hold", '{"button":"r2","duration":3600}'),
                ("/api/stick", '{"stick":5}'),
            ):
                response = await client.post(path, data=body, headers=BEARER)
                assert response.status == 400, (path, response.status)
            bad = {"Authorization": "Bearer \u00e9"}
            assert (await client.get("/api/status", headers=bad)).status == 401

            ws = await client.ws_connect("/ws", headers=BEARER)
            for bad in ("not json", "[]", '{"action":"hold","button":"r2","duration":"x"}'):
                await ws.send_str(bad)
                assert "error" in await asyncio.wait_for(ws.receive_json(), 1), bad
            await ws.close()

    asyncio.run(scenario())


def test_credentials_are_private():
    import os
    import stat
    import tempfile

    from ps5rmtctl import config

    saved = config.CONFIG_DIR, config.CONFIG_PATH
    with tempfile.TemporaryDirectory() as tmp:
        config.CONFIG_DIR = config.pathlib.Path(tmp) / "cfg"
        config.CONFIG_PATH = config.CONFIG_DIR / "config.json"
        try:
            config.save_config({"token": "x"})
            if os.name == "posix":
                assert stat.S_IMODE(config.CONFIG_PATH.stat().st_mode) == 0o600
                assert stat.S_IMODE(config.CONFIG_DIR.stat().st_mode) == 0o700
        finally:
            config.CONFIG_DIR, config.CONFIG_PATH = saved


def test_webui_releases_stick_keys_and_stays_quiet_when_idle():
    from ps5rmtctl.webui import INDEX_HTML as html

    assert "stickHeld.delete(stickKey)" in html
    assert "if (stickDeflected[side]) sendStick(side, 0, 0)" in html


# ------------------------------------------------------------ sign-in + origin
def _client(service=None, token=GOOD_TOKEN, trusted=None):
    from aiohttp import CookieJar
    from aiohttp.test_utils import TestClient, TestServer

    from ps5rmtctl.server import build_app

    if service is None:
        service, _ = _fake_service(on=True)
    app = build_app(service, token, trusted)
    return TestClient(TestServer(app), cookie_jar=CookieJar(unsafe=True))


def _origin(client):
    return f"http://{client.host}:{client.port}"


def test_token_strength_and_error_hint():
    from ps5rmtctl.auth import MIN_TOKEN_LENGTH, token_problem

    assert token_problem("x" * MIN_TOKEN_LENGTH) is None
    problem = token_problem("x" * (MIN_TOKEN_LENGTH - 1))
    assert "16" in problem and "token_urlsafe" in problem


def test_serve_refuses_short_token():
    import argparse

    from ps5rmtctl.cli import _resolve_token
    from ps5rmtctl.core import PS5Error

    try:
        _resolve_token(argparse.Namespace(token="short"))
    except PS5Error as exc:
        assert "token_urlsafe" in str(exc)
    else:
        raise AssertionError("short token accepted")


def test_session_values():
    from ps5rmtctl.auth import SESSION_MAX_AGE, SessionManager

    clock = [1000.0]
    sessions = SessionManager(GOOD_TOKEN, now=lambda: clock[0])
    value = sessions.issue()
    assert GOOD_TOKEN not in value and sessions.verify(value)
    # Tampering, and a token change, invalidate it.
    assert not sessions.verify(value[:-1] + ("0" if value[-1] != "0" else "1"))
    assert not sessions.verify("v1.x.y.z") and not sessions.verify("\u00e9")
    assert not SessionManager("another-long-api-token").verify(value)
    other = sessions.issue()
    assert sessions.revoke(value) and not sessions.verify(value) and sessions.verify(other)
    clock[0] += SESSION_MAX_AGE + 1
    assert not sessions.verify(other)


def test_login_cookie_flow():
    import asyncio

    async def scenario():
        async with _client() as client:
            assert (await client.get("/api/status")).status == 401
            assert (await client.get("/api/buttons")).status == 200
            bad = await client.post("/api/login", json={"token": "wrong"})
            assert bad.status == 401
            surrogate = await client.post("/api/login", data='{"token":"\\ud800"}')
            assert surrogate.status == 401
            assert (await client.post("/api/login", json={"token": 5})).status == 400

            good = await client.post("/api/login", json={"token": GOOD_TOKEN})
            assert good.status == 200
            header = good.headers["Set-Cookie"]
            assert "HttpOnly" in header and "SameSite=Strict" in header
            assert "Max-Age=31536000" in header and "Secure" not in header
            assert GOOD_TOKEN not in header
            assert (await client.get("/api/status")).status == 200

            out = await client.post("/api/logout", headers={"Origin": _origin(client)})
            assert out.status == 200
            assert (await client.get("/api/status")).status == 401

    asyncio.run(scenario())


def test_logout_revokes_a_copied_cookie_and_closes_its_socket():
    import asyncio

    from ps5rmtctl.auth import SESSION_COOKIE

    async def scenario():
        async with _client() as client:
            login = await client.post("/api/login", json={"token": GOOD_TOKEN})
            value = login.cookies[SESSION_COOKIE].value
            headers = {"Origin": _origin(client)}
            ws = await client.ws_connect("/ws", headers=headers)
            await client.post("/api/logout", headers=headers)
            closed = await asyncio.wait_for(ws.receive(), 1)
            assert closed.type.name in ("CLOSE", "CLOSING", "CLOSED")
            client.session.cookie_jar.clear()
            stale = {"Cookie": f"{SESSION_COOKIE}={value}"}
            assert (await client.get("/api/status", headers=stale)).status == 401

    asyncio.run(scenario())


def test_query_token_migrates_to_cookie():
    import asyncio

    async def scenario():
        async with _client() as client:
            r = await client.get(f"/?token={GOOD_TOKEN}&x=1", allow_redirects=False)
            assert r.status == 303 and r.headers["Location"] == "/?x=1"
            assert "Set-Cookie" in r.headers and r.headers["Referrer-Policy"] == "no-referrer"
            assert (await client.get("/api/status")).status == 200

        async with _client() as client:
            r = await client.get("/?token=wrong", allow_redirects=False)
            assert r.status == 303 and r.headers["Location"] == "/"
            assert "Set-Cookie" not in r.headers
            # The API no longer takes a token in the URL.
            assert (await client.get(f"/api/status?token={GOOD_TOKEN}")).status == 401

    asyncio.run(scenario())


def test_origin_checks_on_cookie_requests():
    import asyncio

    import aiohttp

    async def scenario():
        async with _client() as client:
            await client.post("/api/login", json={"token": GOOD_TOKEN})
            body = '{"button":"x"}'
            for headers in ({}, {"Origin": "https://evil.example"}, {"Origin": "null"}):
                r = await client.post("/api/press", data=body, headers=headers)
                assert r.status == 403, headers
            ok = await client.post("/api/press", data=body, headers={"Origin": _origin(client)})
            assert ok.status == 200

            for headers in ({}, {"Origin": "https://evil.example"}):
                try:
                    await client.ws_connect("/ws", headers=headers)
                except aiohttp.WSServerHandshakeError as exc:
                    assert exc.status == 403
                else:
                    raise AssertionError("cross-site WebSocket accepted")
            ws = await client.ws_connect("/ws", headers={"Origin": _origin(client)})
            await ws.close()

        # Bearer clients are not subject to Origin checks.
        async with _client() as client:
            auth = {"Authorization": f"Bearer {GOOD_TOKEN}", "Origin": "https://evil.example"}
            r = await client.post("/api/press", data='{"button":"x"}', headers=auth)
            assert r.status == 200

    asyncio.run(scenario())


def test_origin_and_secure_cookie_behind_trusted_proxy():
    import asyncio

    forwarded = {
        "X-Forwarded-Proto": "https",
        "X-Forwarded-Host": "remote.example",
        "X-Forwarded-For": "203.0.113.9",
    }

    async def scenario():
        async with _client(trusted="127.0.0.1") as client:
            login = await client.post("/api/login", json={"token": GOOD_TOKEN}, headers=forwarded)
            assert "Secure" in login.headers["Set-Cookie"]
            cookie = login.headers["Set-Cookie"].split(";")[0]
            headers = {**forwarded, "Cookie": cookie}
            body = '{"button":"x"}'
            good = {**headers, "Origin": "https://remote.example"}
            assert (await client.post("/api/press", data=body, headers=good)).status == 200
            downgraded = {**headers, "Origin": "http://remote.example"}
            assert (await client.post("/api/press", data=body, headers=downgraded)).status == 403

        # From an untrusted peer the same headers are ignored.
        async with _client() as client:
            login = await client.post("/api/login", json={"token": GOOD_TOKEN}, headers=forwarded)
            # The forwarded scheme can only make the cookie stricter.
            assert "Secure" in login.headers["Set-Cookie"]
            cookie = login.headers["Set-Cookie"].split(";")[0]
            spoofed = {**forwarded, "Origin": "https://remote.example", "Cookie": cookie}
            assert (await client.post("/api/press", data="{}", headers=spoofed)).status == 403

    asyncio.run(scenario())


def test_same_origin_helper():
    from ps5rmtctl.auth import same_origin as so

    assert so("https://remote.example", "remote.example")
    assert so("https://remote.example:443", "remote.example")
    assert so("http://127.0.0.1:8645", "127.0.0.1:8645")
    assert so("http://[::1]:8645", "[::1]:8645")
    assert not so("https://remote.example:8443", "remote.example")
    assert not so("https://remote.example.evil.test", "remote.example")
    assert not so("null", "remote.example") and not so(None, "remote.example")
    assert not so("https://remote.example", "remote.example", "http")
    assert not so("https://remote.example:bad", "remote.example")


def test_client_ip_only_trusts_configured_proxies():
    from ps5rmtctl.auth import TrustedProxies, client_ip

    none = TrustedProxies("")
    assert not none and client_ip("198.51.100.7", ["203.0.113.9"], none) == "198.51.100.7"
    trusted = TrustedProxies("198.18.0.0/15, 192.0.2.1")
    assert client_ip("192.0.2.1", ["203.0.113.9"], trusted) == "203.0.113.9"
    # A client-supplied prefix is ignored: walk from the right.
    assert client_ip("192.0.2.1", ["198.51.100.66, 203.0.113.9, 198.18.1.1"], trusted) == "203.0.113.9"
    assert client_ip("198.51.100.7", ["203.0.113.9"], trusted) == "198.51.100.7"
    assert client_ip("192.0.2.1", [], trusted) == "192.0.2.1"
    assert client_ip("192.0.2.1", ["garbage"], trusted) == "192.0.2.1"
    assert client_ip("::ffff:192.0.2.1", ["203.0.113.9"], trusted) == "203.0.113.9"
    try:
        TrustedProxies("not-an-ip")
    except ValueError as exc:
        assert "not-an-ip" in str(exc)
    else:
        raise AssertionError("bad proxy accepted")


def test_login_limiter_window():
    from ps5rmtctl.auth import LoginLimiter

    clock = [0.0]
    limiter = LoginLimiter(max_failures=3, window=60, max_tracked=2, now=lambda: clock[0])
    for _ in range(3):
        assert limiter.retry_after("203.0.113.1") == 0
        limiter.record_failure("203.0.113.1")
    assert limiter.retry_after("203.0.113.1") > 0
    assert limiter.retry_after("203.0.113.2") == 0
    clock[0] = 61
    assert limiter.retry_after("203.0.113.1") == 0
    # IPv6 clients share a bucket per /64, and tracking is bounded.
    for _ in range(3):
        limiter.record_failure("2001:db8::1")
    assert limiter.retry_after("2001:db8::2") > 0
    limiter.record_failure("203.0.113.3")
    limiter.record_failure("203.0.113.4")
    assert len(limiter._failures) == 2


def test_login_and_bearer_are_rate_limited():
    import asyncio

    async def scenario():
        async with _client() as client:
            for _ in range(10):
                r = await client.post("/api/login", json={"token": "wrong"})
                assert r.status == 401
            r = await client.post("/api/login", json={"token": GOOD_TOKEN})
            assert r.status == 429 and int(r.headers["Retry-After"]) > 0
            bearer = {"Authorization": f"Bearer {GOOD_TOKEN}"}
            assert (await client.get("/api/status", headers=bearer)).status == 429
            assert (await client.get("/api/buttons")).status == 200

        async with _client() as client:
            bad = {"Authorization": "Bearer wrong"}
            for _ in range(10):
                assert (await client.get("/api/status", headers=bad)).status == 401
            assert (await client.get("/api/status", headers=bad)).status == 429

    asyncio.run(scenario())


def test_webui_uses_cookie_session():
    from ps5rmtctl.webui import INDEX_HTML as html

    assert "localStorage.removeItem('ps5token')" in html
    # Storage is written in one place, for layout and shortcuts only.
    assert html.count("localStorage.setItem") == 1
    assert "localStorage.setItem(PREFS + key, value)" in html
    assert "prefSet('mode'" in html and "prefSet('shortcuts'" in html
    assert html.count("prefSet('shortcuts'") == 2  # saving, and seeding the app shortcuts
    assert "prefSet('apps-seeded', APPS_SEEDED)" in html
    assert html.count("prefSet(") == 7  # the definition, those four and two settings
    assert "Bearer" not in html and "/ws?token" not in html
    assert 'id="signin-form"' in html and "/api/login" in html and "/api/logout" in html


def test_webui_has_tv_remote_and_safe_shortcuts():
    from ps5rmtctl.buttons import resolve
    from ps5rmtctl.webui import INDEX_HTML as html

    for control in ('class="tv"', 'id="mode-remote"', 'id="mode-pad"', 'id="home-btn"', 'id="run-cancel"'):
        assert control in html, control
    for button in ("UP", "DOWN", "LEFT", "RIGHT", "CROSS", "CIRCLE", "OPTIONS", "L1", "R1", "L2", "R2"):
        assert f'data-btn="{button}"' in html and resolve(button) == button
    assert "MAX_STEPS = 24" in html and "MAX_SHORTCUTS = 12" in html
    assert "env(safe-area-inset-bottom)" in html and "gesturestart" in html
    # Saved names are user text and must never be parsed as HTML.
    assert "innerHTML" not in html
    # Browser shortcuts are left alone.
    assert "e.ctrlKey || e.metaKey || e.altKey" in html


def test_status_reports_the_wake_and_link_phases():
    import asyncio

    service, device = _fake_service(on=False)
    gates = {"wake": None, "link": None}

    async def slow_wake(timeout):
        await gates["wake"].wait()
        device.is_on = True
        return True

    async def slow_connect():
        await gates["link"].wait()
        return True

    device.wakeup = lambda user=None: None
    device.async_wait_for_wakeup = slow_wake
    device.connect = slow_connect

    async def scenario():
        gates["wake"], gates["link"] = asyncio.Event(), asyncio.Event()
        assert (await service.status())["phase"] is None
        link = asyncio.ensure_future(service.connect())
        await asyncio.sleep(0.01)
        assert (await service.status())["phase"] == "waking"
        gates["wake"].set()
        await asyncio.sleep(0.01)
        assert (await service.status())["phase"] == "linking"
        gates["link"].set()
        await link
        status = await service.status()
        assert status["phase"] is None and status["session_ready"] is True

    asyncio.run(scenario())


def test_ws_replies_echo_the_client_ref():
    import asyncio

    service, _ = _fake_service(on=True)

    async def scenario():
        await service.connect()
        async with _client(service) as client:
            ws = await client.ws_connect("/ws", headers={"Authorization": f"Bearer {GOOD_TOKEN}"})
            await ws.send_json({"action": "press", "button": "x", "ref": 7})
            assert (await asyncio.wait_for(ws.receive_json(), 1))["ref"] == 7
            await ws.send_json({"action": "press", "button": "nope", "ref": 8})
            reply = await asyncio.wait_for(ws.receive_json(), 1)
            assert reply["ref"] == 8 and "error" in reply
            for bad in ("7", True, -1, 2**53, 1.5):
                await ws.send_json({"action": "release", "button": "x", "ref": bad})
                assert "ref" not in await asyncio.wait_for(ws.receive_json(), 1), bad
            await ws.close()

    asyncio.run(scenario())


# --------------------------------------------------------------- session health
def test_unreachable_console_fails_fast_and_status_stays_live():
    import asyncio

    from ps5rmtctl.core import PS5Error

    service, device = _fake_service(on=False)
    device.online = False
    service.wake_timeout = 30

    async def scenario():
        for _ in range(4):
            try:
                await asyncio.wait_for(service.press("x"), 0.5)
            except PS5Error as exc:
                assert "not responding" in str(exc)
            else:
                raise AssertionError("press succeeded")
        status = await asyncio.wait_for(service.status(), 0.5)
        assert status["reachable"] is False and status["on"] is False
        assert status["status"] == "unreachable"

    asyncio.run(scenario())
    assert device.wakeups == 0


def test_stale_status_is_cleared_and_dead_session_dropped():
    import asyncio

    from ps5rmtctl.service import MAX_STATUS_MISSES

    service, device = _fake_service(on=True)

    async def scenario():
        await service.connect()
        assert (await service.status())["on"] is True
        device.online = False
        for _ in range(MAX_STATUS_MISSES - 1):
            assert (await service.status())["session_ready"] is True  # one lost packet is fine
        status = await service.status()
        assert status["on"] is False and status["session_ready"] is False
        device.online = True
        assert (await service.status())["reachable"] is True

    asyncio.run(scenario())


def test_hung_connect_times_out_and_frees_the_service():
    import asyncio

    from ps5rmtctl.core import PS5Error

    service, device = _fake_service(on=True)
    service.connect_timeout = 0.05

    async def hang():
        await asyncio.Event().wait()

    device.connect = hang

    async def scenario():
        try:
            await asyncio.wait_for(service.connect(), 1)
        except PS5Error as exc:
            assert "Timed out" in str(exc)
        else:
            raise AssertionError("connect succeeded")
        assert not service.linking and device.session is None
        await asyncio.wait_for(service.status(), 0.5)

    asyncio.run(scenario())


def test_hung_wake_times_out_and_frees_the_service():
    import asyncio

    from ps5rmtctl.core import PS5Error

    service, device = _fake_service(on=False)
    service.wake_timeout = 0.01
    service.status_timeout = 0.05

    async def hang(timeout):
        await asyncio.Event().wait()

    device.async_wait_for_wakeup = hang

    async def scenario():
        try:
            await asyncio.wait_for(service.wake(), 1)
        except PS5Error as exc:
            assert "Timed out" in str(exc)
        else:
            raise AssertionError("wake succeeded")
        assert not service.linking

    asyncio.run(scenario())


def _locked_packages(path):
    """Map package name -> hash count for a pip-compile style lock file."""
    packages, current = {}, None
    for raw in path.read_text().splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        if raw[0].isspace():
            if line.startswith("--hash=sha256:"):
                packages[current] += 1
            continue
        name, sep, version = line.rstrip(" \\").partition("==")
        assert sep and version, f"not pinned: {line}"
        current = name.lower().replace("_", "-")
        packages[current] = 0
    return packages


def test_lock_files_are_pinned_hashed_and_complete():
    import tomllib
    from pathlib import Path

    from packaging.requirements import Requirement

    root = Path(__file__).resolve().parent.parent
    runtime = _locked_packages(root / "requirements.lock")
    build = _locked_packages(root / "requirements-build.lock")
    for name, hashes in {**runtime, **build}.items():
        assert hashes, f"{name} has no hashes"
    project = tomllib.loads((root / "pyproject.toml").read_text())["project"]
    for spec in project["dependencies"]:
        requirement = Requirement(spec)
        assert requirement.name.lower().replace("_", "-") in runtime, spec
    assert "netifaces" in runtime and "setuptools" in build


def test_dockerfile_installs_from_the_lock():
    from pathlib import Path

    text = (Path(__file__).resolve().parent.parent / "Dockerfile").read_text()
    assert "--require-hashes -r requirements-build.lock" in text
    assert "--require-hashes --no-build-isolation -r requirements.lock" in text
    assert 'CFLAGS="-Wno-int-conversion"' in text
    assert "--no-deps" in text
    assert "/api/buttons" in text  # the unauthenticated healthcheck


def test_library_errors_become_clean_api_errors():
    import asyncio

    service, device = _fake_service(on=True)

    async def boom():
        raise ConnectionError("refused by 192.0.2.1")

    device.connect = boom

    async def scenario():
        async with _client(service) as client:
            auth = {"Authorization": f"Bearer {GOOD_TOKEN}"}
            r = await client.post("/api/connect", headers=auth)
            assert r.status == 502
            body = await r.json()
            assert "ConnectionError" in body["error"] and "192.0.2.1" not in body["error"]

            ws = await client.ws_connect("/ws", headers=auth)
            await ws.send_json({"action": "press", "button": "x"})
            seen = []
            while not any("error" in m for m in seen):
                seen.append(await asyncio.wait_for(ws.receive_json(), 1))
            await ws.send_json({"action": "nope"})  # socket survived
            assert "error" in await asyncio.wait_for(ws.receive_json(), 1)
            await ws.close()

    asyncio.run(scenario())


def test_status_and_unlink_work_during_a_slow_wake():
    import asyncio

    from ps5rmtctl.core import PS5Error

    service, device = _fake_service(on=False)

    async def slow_wait(timeout):
        await asyncio.sleep(30)
        return False

    device.wakeup = lambda user=None: None
    device.async_wait_for_wakeup = slow_wait

    async def scenario():
        link = asyncio.ensure_future(service.connect())
        await asyncio.sleep(0.01)
        status = await asyncio.wait_for(service.status(), 0.2)
        assert status["linking"] is True
        try:
            await asyncio.wait_for(service.press("x"), 0.2)
        except PS5Error as exc:
            assert "linking" in str(exc).lower()
        else:
            raise AssertionError("input accepted during link")
        await asyncio.wait_for(service.disconnect(), 0.2)
        results = await asyncio.gather(link, return_exceptions=True)
        assert isinstance(results[0], PS5Error)
        assert not service.linking

    asyncio.run(scenario())


async def _next_with(ws, key):
    while True:
        message = await asyncio_wait(ws.receive_json())
        if key in message:
            return message


def asyncio_wait(awaitable):
    import asyncio

    return asyncio.wait_for(awaitable, 1)


async def _settle(device, count):
    import asyncio

    for _ in range(200):
        if len(device.controller.calls) >= count:
            return
        await asyncio.sleep(0.005)


def test_ws_input_during_link_is_not_replayed_in_a_burst():
    import asyncio

    service, device = _fake_service(on=True)
    gate = asyncio.Event
    opened = {}

    async def slow_connect():
        await opened["event"].wait()
        return True

    device.connect = slow_connect

    async def scenario():
        opened["event"] = gate()
        async with _client(service) as client:
            ws = await client.ws_connect("/ws", headers={"Authorization": f"Bearer {GOOD_TOKEN}"})
            await ws.send_json({"action": "press", "button": "down"})
            await _next_with(ws, "linking")
            # d-pad auto-repeat plus another button while the link is pending
            for _ in range(10):
                await ws.send_json({"action": "release", "button": "down"})
                await ws.send_json({"action": "press", "button": "down"})
            await ws.send_json({"action": "press", "button": "x"})
            await _next_with(ws, "error")
            await ws.send_json({"action": "release", "button": "down"})
            await asyncio.sleep(0.02)
            opened["event"].set()
            await _next_with(ws, "linked")
            await _settle(device, 1)
            await asyncio.sleep(0.02)
            await ws.close()

    asyncio.run(scenario())
    # Exactly one tap of the first button; nothing else reached the console.
    assert device.controller.calls[0] == ("DOWN", "tap")
    assert not [c for c in device.controller.calls[1:] if c[1] in ("press", "tap")]


def test_ws_invalid_input_while_unlinked_does_not_jam_the_gate():
    import asyncio

    service, device = _fake_service(on=True)

    async def scenario():
        async with _client(service) as client:
            ws = await client.ws_connect("/ws", headers={"Authorization": f"Bearer {GOOD_TOKEN}"})
            await ws.send_json({"action": "tap", "buttons": ["nope"]})
            assert "error" in await _next_with(ws, "error")
            await ws.send_json({"action": "press", "button": "x"})
            await _next_with(ws, "linked")
            await _settle(device, 1)
            assert device.controller.calls == [("CROSS", "press")]
            await ws.close()

    asyncio.run(scenario())


def test_ws_held_press_survives_link():
    import asyncio

    service, device = _fake_service(on=True)
    opened = {}

    async def slow_connect():
        await opened["event"].wait()
        return True

    device.connect = slow_connect

    async def scenario():
        opened["event"] = asyncio.Event()
        async with _client(service) as client:
            ws = await client.ws_connect("/ws", headers={"Authorization": f"Bearer {GOOD_TOKEN}"})
            await ws.send_json({"action": "press", "button": "r2"})
            await _next_with(ws, "linking")
            opened["event"].set()
            await _next_with(ws, "linked")
            await _settle(device, 1)
            assert device.controller.calls == [("R2", "press")]
            await ws.send_json({"action": "release", "button": "r2"})
            await _settle(device, 2)
            assert device.controller.calls[-1] == ("R2", "release")
            await ws.close()

    asyncio.run(scenario())


def test_disconnect_releases_only_that_clients_input():
    import asyncio

    service, device = _fake_service(on=True)

    async def scenario():
        await service.connect()
        phone, desktop = object(), object()
        await service.press("r2", owner=desktop)
        await service.press("l2", owner=phone)
        await service.press("r1", owner=phone)
        await service.press("r1", owner=desktop)
        await service.stick("left", 1, 0, owner=desktop)
        await service.stick("right", 0, 1, owner=phone)
        device.controller.calls.clear()
        last_activity = service._last_activity
        await service.release_owner(phone)
        calls = device.controller.calls
        assert ("L2", "release") in calls and ("stick", "right", (0.0, 0.0)) in calls
        assert ("R2", "release") not in calls and ("R1", "release") not in calls
        assert ("stick", "left", (0.0, 0.0)) not in calls
        calls.clear()
        service._last_activity = last_activity
        await service.release_owner(object())  # holds nothing: no-op, no idle reset
        assert not calls and service._last_activity == last_activity

    asyncio.run(scenario())


def test_idle_watcher_spares_held_input():
    import asyncio

    service, _ = _fake_service(on=True)
    service.idle_timeout = 0.01

    async def scenario():
        await service.connect()
        owner = object()
        await service.press("r2", owner=owner)
        await asyncio.sleep(0.02)
        await service._release_if_idle()
        assert service.session_ready
        await service.release("r2", owner=owner)
        await asyncio.sleep(0.02)
        await service._release_if_idle()
        assert not service.session_ready

    asyncio.run(scenario())


def test_shutdown_closes_open_websockets_promptly():
    import asyncio

    from aiohttp.test_utils import TestServer

    from ps5rmtctl.server import build_app

    service, _ = _fake_service(on=True)

    async def scenario():
        import aiohttp

        server = TestServer(build_app(service, GOOD_TOKEN))
        await server.start_server()
        async with aiohttp.ClientSession() as http:
            ws = await http.ws_connect(
                server.make_url("/ws"), headers={"Authorization": f"Bearer {GOOD_TOKEN}"}
            )
            await asyncio.wait_for(server.close(), 3)
            message = await asyncio.wait_for(ws.receive(), 1)
            assert message.type.name in ("CLOSE", "CLOSING", "CLOSED")

    asyncio.run(scenario())


def test_huge_numbers_are_bad_requests():
    import asyncio

    huge = "1" + "0" * 400

    async def scenario():
        async with _client() as client:
            auth = {"Authorization": f"Bearer {GOOD_TOKEN}"}
            for path, body in (
                ("/api/hold", f'{{"button":"x","duration":{huge}}}'),
                ("/api/tap", f'{{"button":"x","delay":{huge}}}'),
                ("/api/tap", "[" * 200000),
            ):
                r = await client.post(path, data=body, headers=auth)
                assert r.status == 400, path
            ok = await client.post(
                "/api/stick", data=f'{{"stick":"left","x":{huge},"y":0}}', headers=auth
            )
            assert ok.status == 200
            ws = await client.ws_connect("/ws", headers=auth)
            await ws.send_str(f'{{"action":"hold","button":"x","duration":{huge}}}')
            assert "error" in await asyncio.wait_for(ws.receive_json(), 1)
            await ws.close()

    asyncio.run(scenario())


def test_sync_status_with_running_app_outside_a_loop():
    import asyncio

    from ps5rmtctl.core import PS5

    class Device:
        def get_status(self):
            async def lookup():
                await asyncio.sleep(30)

            # What the library does when an app is running.
            asyncio.ensure_future(lookup(), loop=asyncio.get_event_loop())
            return {"status-code": 200}

    ps5 = PS5.__new__(PS5)
    ps5.device = Device()
    assert ps5.refresh() == {"status-code": 200}
    asyncio.run(asyncio.sleep(0))  # the loop state is left usable


def test_remote_parser_escape_sequences():
    from ps5rmtctl.cli import _parse_remote, _split_remote

    # Unmapped keys no longer quit.
    for key in (b"\x1b[3~", b"\x1b[H", b"\x1b[F", b"\x1b[5~", b"\x1bOP", b"\x1b[15~"):
        assert list(_parse_remote(key)) == [], key
    assert list(_parse_remote(b"\x1b[3~\x1b[A")) == ["UP"]
    assert list(_parse_remote(b"\x1b")) == ["QUIT"]  # a real Esc press
    # An arrow key split across two reads is held back, then completed.
    actions, leftover = _split_remote(b"z\x1b")
    assert actions == ["CROSS"] and leftover == b"\x1b"
    assert _split_remote(leftover + b"[A") == (["UP"], b"")
    actions, leftover = _split_remote(b"\x1b[")
    assert actions == [] and _split_remote(leftover + b"B") == (["DOWN"], b"")


# ------------------------------------------------------------ review regressions
def test_token_link_cannot_lock_out_sign_in():
    import asyncio

    async def scenario():
        async with _client() as client:
            for _ in range(12):
                r = await client.get("/?token=wrong", allow_redirects=False)
                assert r.status == 303 and "Set-Cookie" not in r.headers
            bearer = {"Authorization": f"Bearer {GOOD_TOKEN}"}
            assert (await client.get("/api/status", headers=bearer)).status == 200
            assert (await client.post("/api/login", json={"token": GOOD_TOKEN})).status == 200

        # The link is still limited against guessing, and images never count.
        async with _client() as client:
            image = {"Sec-Fetch-Mode": "no-cors"}
            r = await client.get(f"/?token={GOOD_TOKEN}", headers=image, allow_redirects=False)
            assert "Set-Cookie" not in r.headers
            for _ in range(10):
                await client.get("/?token=wrong", allow_redirects=False)
            r = await client.get(f"/?token={GOOD_TOKEN}", allow_redirects=False)
            assert r.status == 303 and "Set-Cookie" not in r.headers

    asyncio.run(scenario())


def test_one_forwarded_client_cannot_lock_out_others():
    import asyncio

    from ps5rmtctl.server import MAX_PEER_FAILURES

    attacker = {"X-Forwarded-For": "203.0.113.9"}
    other = {"X-Forwarded-For": "198.51.100.7", "Authorization": f"Bearer {GOOD_TOKEN}"}

    async def scenario():
        async with _client() as client:  # the proxy is not configured as trusted
            for _ in range(30):
                await client.post("/api/login", json={"token": "wrong"}, headers=attacker)
            r = await client.post("/api/login", json={"token": GOOD_TOKEN}, headers=attacker)
            assert r.status == 429
            assert (await client.get("/api/status", headers=other)).status == 200

        # Forging a new address per guess still hits the connection's ceiling.
        async with _client() as client:
            for i in range(MAX_PEER_FAILURES):
                forged = {"X-Forwarded-For": f"203.0.{i // 250}.{i % 250 + 1}"}
                r = await client.post("/api/login", json={"token": "wrong"}, headers=forged)
                assert r.status == 401
            forged = {"X-Forwarded-For": "198.51.100.200"}
            r = await client.post("/api/login", json={"token": GOOD_TOKEN}, headers=forged)
            assert r.status == 429

    asyncio.run(scenario())


def test_signouts_survive_a_restart():
    import json
    import os
    import stat
    import tempfile
    from pathlib import Path

    from ps5rmtctl.auth import SessionManager

    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp) / "state" / "revoked_sessions.json"
        first = SessionManager(GOOD_TOKEN, revocations_path=path)
        signed_out, still_in = first.issue(), first.issue()
        assert first.revoke(signed_out)
        assert GOOD_TOKEN not in path.read_text() and signed_out not in path.read_text()
        if os.name == "posix":
            assert stat.S_IMODE(path.stat().st_mode) == 0o600
        restarted = SessionManager(GOOD_TOKEN, revocations_path=path)
        assert restarted.verify(signed_out) is None and restarted.verify(still_in)

        # Expired entries are dropped, and a damaged file must not stop the server.
        path.write_text(json.dumps({"old": 1, "bad": "x"}))
        assert SessionManager(GOOD_TOKEN, revocations_path=path)._revoked == {}
        path.write_text("not json")
        assert SessionManager(GOOD_TOKEN, revocations_path=path).verify(still_in)


def test_page_refuses_to_be_framed():
    import asyncio

    async def scenario():
        async with _client() as client:
            r = await client.get("/")
            assert r.headers["X-Frame-Options"] == "DENY"
            assert "frame-ancestors 'none'" in r.headers["Content-Security-Policy"]

    asyncio.run(scenario())


class _TapController(_FakeController):
    """Behaves like the library: a tap presses, sleeps, then releases."""

    async def async_button(self, button, action, delay=0):
        import asyncio

        self.calls.append((button, "press" if action == "tap" else action))
        if action == "tap":
            await asyncio.sleep(delay)
            self.calls.append((button, "release"))


def test_cancelled_tap_lets_go_of_the_button():
    import asyncio

    service, device = _fake_service(on=True)
    device.controller = _TapController()

    async def scenario():
        await service.connect()
        tap = asyncio.ensure_future(service.tap(["x"], delay=5))
        await asyncio.sleep(0.01)
        tap.cancel()
        await asyncio.gather(tap, return_exceptions=True)

    asyncio.run(scenario())
    assert device.controller.calls == [("CROSS", "press"), ("CROSS", "release")]


def test_cancelled_tap_spares_a_button_someone_holds():
    import asyncio

    service, device = _fake_service(on=True)
    device.controller = _TapController()

    async def scenario():
        await service.connect()
        await service.press("x", owner=object())
        tap = asyncio.ensure_future(service.tap(["x"], delay=5))
        await asyncio.sleep(0.01)
        tap.cancel()
        await asyncio.gather(tap, return_exceptions=True)

    asyncio.run(scenario())
    assert ("CROSS", "release") not in device.controller.calls


def test_release_during_stick_replay_reaches_the_console():
    import asyncio

    from ps5rmtctl.server import _handle_ws_message, _LinkGate

    service, device = _fake_service(on=True)

    class Socket:
        closed = True

    async def scenario():
        owner = object()
        gate = _LinkGate(service, Socket(), owner)
        real_stick, entered, proceed = service.stick, asyncio.Event(), asyncio.Event()

        async def slow_stick(*args, **kwargs):
            entered.set()
            await proceed.wait()
            return await real_stick(*args, **kwargs)

        service.stick = slow_stick
        await _handle_ws_message(gate, {"action": "press", "button": "x"})
        await _handle_ws_message(gate, {"action": "stick", "stick": "left", "x": 1, "y": 0})
        await asyncio.wait_for(entered.wait(), 1)
        reply = await _handle_ws_message(gate, {"action": "release", "button": "x"})
        assert "linking" not in reply
        assert ("CROSS", "release") in device.controller.calls
        proceed.set()
        await asyncio.wait_for(gate.task, 1)
        assert "CROSS" not in service._held
        await gate.close()

    asyncio.run(scenario())


def test_link_failure_is_flagged_for_the_page():
    import asyncio

    service, device = _fake_service(on=True)
    device.online = False

    async def scenario():
        async with _client(service) as client:
            ws = await client.ws_connect("/ws", headers={"Authorization": f"Bearer {GOOD_TOKEN}"})
            await ws.send_json({"action": "tap", "buttons": ["x"]})
            assert (await _next_with(ws, "link_failed"))["error"]
            await ws.close()

    asyncio.run(scenario())


def test_timed_hold_only_ends_itself():
    import asyncio

    service, device = _fake_service(on=True)
    calls = device.controller.calls

    async def scenario():
        await service.connect()
        owner = object()
        # Cancelled by the user's release, then pressed and held again.
        hold = asyncio.ensure_future(service.hold("PS", duration=0.03, owner=owner))
        await asyncio.sleep(0.005)
        await service.release("PS", owner=owner)
        await service.press("PS", owner=owner)
        await hold
        assert calls[-1] == ("PS", "press") and owner in service._held["PS"]
        await service.release("PS", owner=owner)

        # A REST hold ending leaves a WebSocket client's hold alone.
        calls.clear()
        await service.press("x", owner=owner)
        await service.hold("x", duration=0)
        assert ("CROSS", "release") not in calls and service._held["CROSS"] == {owner}

    asyncio.run(scenario())


def test_timed_hold_ends_on_its_own_and_counts_for_its_owner():
    import asyncio

    service, device = _fake_service(on=True)

    async def scenario():
        await service.connect()
        owner = object()
        hold = asyncio.ensure_future(service.hold("r2", duration=0.02, owner=owner))
        await asyncio.sleep(0.005)
        assert service._client_is_holding()
        await hold
        assert device.controller.calls[-1] == ("R2", "release") and not service._held

    asyncio.run(scenario())


def test_failed_release_continues_and_is_retried():
    import asyncio

    from ps5rmtctl.core import PS5Error

    service, device = _fake_service(on=True)
    controller = device.controller
    real_button = controller.async_button
    failing = {"on": False}

    async def flaky(button, action, delay=0):
        if failing["on"] and button == "CROSS" and action == "release":
            raise OSError("network down")
        await real_button(button, action, delay=delay)

    controller.async_button = flaky

    async def scenario():
        await service.connect()
        owner = object()
        await service.press("x", owner=owner)
        await service.press("up", owner=owner)
        await service.stick("left", 1, 0, owner=owner)
        controller.calls.clear()
        failing["on"] = True
        try:
            await service.release_owner(owner)
        except PS5Error:
            pass
        else:
            raise AssertionError("send failure was hidden")
        assert ("UP", "release") in controller.calls
        assert ("stick", "left", (0.0, 0.0)) in controller.calls
        assert service._unreleased_buttons == {"CROSS"}
        assert not service._client_is_holding()  # a dead client must not pin the session

        failing["on"] = False
        controller.calls.clear()
        await service._release_if_idle()
        assert ("CROSS", "release") in controller.calls and not service._unreleased_buttons

        # A button pressed again before the retry is not released by it.
        failing["on"] = True
        await service.press("x", owner=owner)
        try:
            await service.release_owner(owner)
        except PS5Error:
            pass
        failing["on"] = False
        await service.press("x", owner=owner)
        controller.calls.clear()
        await service._release_if_idle()
        assert ("CROSS", "release") not in controller.calls

    asyncio.run(scenario())


def test_idle_watcher_spares_a_session_that_just_linked():
    import asyncio

    service, device = _fake_service(on=True)
    service.idle_timeout = 0.01

    async def watcher_ticks_mid_link(timeout):
        await asyncio.sleep(0.02)  # the previous activity is now stale
        await service._release_if_idle()
        return True

    device.async_wait_for_session = watcher_ticks_mid_link

    async def scenario():
        await service.connect()
        assert service.session_ready
        await service._release_if_idle()  # the link itself counts as activity
        assert service.session_ready
        await asyncio.sleep(0.02)
        await service._release_if_idle()
        assert not service.session_ready

    asyncio.run(scenario())


def test_webui_migrates_token_and_waits_out_a_relink():
    from ps5rmtctl.webui import INDEX_HTML as html

    assert "localStorage.getItem('ps5token')" in html
    start = html.index("async function migrateSavedToken")
    body = html[start:html.index("migrateSavedToken().then(goOnline)")]
    assert "'/api/login'" in body
    # Kept unless the server gave a definite answer.
    assert "if (r.ok || r.status === 400 || r.status === 401) forget();" in body
    assert "session dropped" not in html
    assert "await waitForRelink(me, sc, wait)" in html and "m.link_failed" in html


def test_webui_cancel_before_ack_drops_a_queued_step():
    from ps5rmtctl.webui import INDEX_HTML as html

    start = html.index("reply = await sendTracked(message)")
    body = html[start:html.index("await waitForRelink(me, sc, wait)", start)]
    assert "e.message === 'no reply') stopBringUp()" in body
    assert "if (me.cancelled) {" in body and "if (reply.linking) stopBringUp();" in body


# ------------------------------------------------------------------ keyboard
class _XorCipher:
    """Stands in for the session cipher: XOR with the message counter."""

    def __init__(self):
        self.enc = self.dec = 0

    def encrypt(self, data):
        self.enc += 1
        return bytes(b ^ (self.enc & 0xFF) for b in data)

    def decrypt(self, data):
        self.dec += 1
        return bytes(b ^ (self.dec & 0xFF) for b in data)


class _KbSession(_FakeSession):
    """A ready session whose control channel goes through ps5rmtctl.keyboard."""

    def __init__(self):
        from ps5rmtctl import keyboard

        self._cipher = _XorCipher()
        self.sent = []
        self.passed = []  # messages handed to the library's own handler
        self.session_id = b"sid"
        self._handle = keyboard._handle.__get__(self)
        self._build_msg = keyboard._build_msg.__get__(self)

    def _send(self, data):
        import asyncio
        import struct

        self.sent.append(data)
        msg_type, plain = _kb_sent(self)[-1]
        if msg_type == 0x23 and getattr(self, "echo", True):
            # Like the console: echo the text back a moment later.
            counter, length = struct.unpack_from("!II", plain)
            text = plain[36:36 + length]
            reply = struct.pack("!III4x16x4xI", counter, 0, length, length) + text
            try:
                loop = asyncio.get_running_loop()
            except RuntimeError:
                return
            loop.call_soon(lambda: self._handle(_kb_frame(self, 0x24, reply)))


def _kb_frame(session, msg_type, payload=b""):
    """A message as the console sends it, encrypted with the next counter."""
    import struct

    session._cipher_remote = getattr(session, "_cipher_remote", 0) + (1 if payload else 0)
    enc = bytes(b ^ (session._cipher_remote & 0xFF) for b in payload)
    return struct.pack("!IHxx", len(enc), msg_type) + enc


def _kb_sent(session):
    """Decode what the client sent: [(type, plaintext payload)]."""
    import struct

    out, counter = [], 0
    for data in session.sent:
        size, msg_type = struct.unpack_from("!IHxx", data)
        payload = data[8:]
        assert len(payload) == size
        if payload:
            counter += 1
            payload = bytes(b ^ (counter & 0xFF) for b in payload)
        out.append((msg_type, payload))
    return out


def _with_library_handler(session):
    from ps5rmtctl import keyboard

    original = keyboard._original_handle
    keyboard._original_handle = lambda self, data: self.passed.append(data)
    return original


def test_keyboard_frames_messages_and_keeps_the_cipher_in_step():
    import struct

    from ps5rmtctl import keyboard

    session = _KbSession()
    state = keyboard.attach(session)
    changes = []
    state.on_change = lambda st: changes.append(st.as_dict())
    original = _with_library_handler(session)
    try:
        text = b"Stranger"
        opened = _kb_frame(session, 0x21, bytes(28) + struct.pack("!I", len(text)) + text)
        session_id = _kb_frame(session, 0x33, b"\x00\x00sid")
        heartbeat = _kb_frame(session, 0xFE)
        stream = session_id + heartbeat + opened
        # Split mid-header and mid-payload, and glue messages together.
        session._handle(stream[:5])
        session._handle(stream[5:21])
        session._handle(stream[21:])
    finally:
        keyboard._original_handle = original
    # The library still sees every other message, one at a time.
    assert [struct.unpack_from("!H", m, 4)[0] for m in session.passed] == [0x33, 0xFE]
    assert changes == [{"open": True}] and state.text == "Stranger"
    # Session id -> keyboard enabled like Chiaki does.
    assert _kb_sent(session) == [
        (0x0D, bytes([0, 0, 0, 1, 0, 0, 0x05, 0xAE]) + bytes(8)),
        (0x20, b"\x01"),
    ]
    assert state.enabled and state.buffer == b""

    keyboard.set_text(session, "Netflix")
    keyboard.close(session, accept=True)
    sent = _kb_sent(session)[2:]
    assert sent[0][0] == 0x23
    header, body = sent[0][1][:0x24], sent[0][1][0x24:]
    assert struct.unpack("!II8x16xI", header) == (1, 7, 7) and body == b"Netflix"
    assert sent[1] == (0x25, b"\x00\x00\x00\x00")
    assert not state.is_open and changes[-1] == {"open": False}
    # Empty payloads don't use up a cipher step (heartbeats).
    before = session._cipher.enc
    session._send(session._build_msg(0x1FE))
    assert session._cipher.enc == before and session.sent[-1] == struct.pack("!IHxx", 0, 0x1FE)


def test_keyboard_text_echo_and_remote_close():
    import struct

    from ps5rmtctl import keyboard

    session = _KbSession()
    state = keyboard.attach(session)
    state.enabled = True
    original = _with_library_handler(session)
    try:
        session._handle(_kb_frame(session, 0x21, bytes(28) + struct.pack("!I", 0)))
        assert state.is_open and state.text == ""
        echo = struct.pack("!III4x16x4xI", 1, 0, 3, 3) + b"abc"
        session._handle(_kb_frame(session, 0x24, echo))
        assert state.text == "abc"
        session._handle(_kb_frame(session, 0x22, b"\x00\x00\x00\x00"))
        assert not state.is_open and state.text == ""
        # The echo of text we submitted can arrive after we closed it: no reopen.
        session._handle(_kb_frame(session, 0x24, echo))
        assert not state.is_open
        # A short message is ignored rather than crashing the session.
        session._handle(_kb_frame(session, 0x21, b"\x00"))
        assert not state.is_open and not session.passed
    finally:
        keyboard._original_handle = original


def _kb_service():
    from ps5rmtctl.service import PS5Service

    service = PS5Service("192.0.2.1", "u", idle_timeout=0, enable_keyboard=True)
    device = service.ps5.device = _FakeDevice(on=True)
    device.create_session = lambda user, loop=None, receiver=None: setattr(
        device, "session", _KbSession()
    ) or device.session
    return service, device


def test_send_text_needs_a_link_and_an_open_keyboard():
    import asyncio

    from ps5rmtctl.core import PS5Error

    service, device = _kb_service()

    async def scenario():
        try:
            await service.send_text("hi")
        except PS5Error as exc:
            assert "Not linked" in str(exc)
        else:
            raise AssertionError("expected an error without a session")
        assert device.connects == 0  # text never links or wakes
        await service.connect()
        try:
            await service.send_text("hi")
        except PS5Error as exc:
            assert "not open" in str(exc)
        else:
            raise AssertionError("expected an error with the keyboard closed")
        # Opens while we wait: the text goes in and is submitted.
        state = service._keyboard_state()
        asyncio.get_running_loop().call_later(0.05, state._set, True, "")
        result = await service.send_text("Netflix", submit=True, wait=1)
        assert result == {"text": "Netflix", "submitted": True}
        assert [t for t, _ in _kb_sent(device.session)] == [0x23, 0x25]
        assert service.keyboard == {"open": False}
        # Cancelling (closing) while a text step waits stops it from typing later.
        waiting = asyncio.ensure_future(service.send_text("late", submit=True, wait=1))
        await asyncio.sleep(0.02)
        await service.close_keyboard()
        state._set(True, "")
        try:
            await waiting
        except PS5Error as exc:
            assert "cancelled" in str(exc)
        else:
            raise AssertionError("a cancelled text step still typed")

    asyncio.run(scenario())


def test_keyboard_opening_is_pushed_and_text_works_over_the_api():
    import asyncio

    service, device = _kb_service()

    async def scenario():
        await service.connect()
        state, session = service._keyboard_state(), device.session
        async with _client(service) as client:
            auth = {"Authorization": f"Bearer {GOOD_TOKEN}"}
            ws = await client.ws_connect("/ws", headers=auth)
            state._set(True, "ab")
            # Only whether it is open: the text may be a password typed at the TV.
            assert (await _next_with(ws, "keyboard"))["keyboard"] == {"open": True}
            status = await (await client.get("/api/status", headers=auth)).json()
            assert status["keyboard"] == {"open": True} and status["keyboard_enabled"] is True

            await ws.send_json({"action": "text", "text": "abc", "ref": 3})
            assert (await _next_with(ws, "ref")) == {"ok": True, "action": "text", "ref": 3}
            for bad in ({"text": 5}, {"text": "a\nb"}, {"text": "x" * 257}, {"text": "a", "submit": "yes"},
                        {"text": "a", "wait": 99}):
                r = await client.post("/api/text", json=bad, headers=auth)
                assert r.status == 400, bad
            r = await client.post("/api/text", json={"text": "abcd", "submit": True}, headers=auth)
            assert r.status == 200 and (await r.json())["result"]["submitted"]
            assert (await _next_with(ws, "keyboard"))["keyboard"]["open"] is False
            r = await client.post("/api/text", json={"text": "late"}, headers=auth)
            assert r.status == 502 and "not open" in (await r.json())["error"]

            # A shortcut's text step waits for the keyboard without blocking input.
            await ws.send_json({"action": "text", "text": "Netflix", "submit": True, "wait": 2, "ref": 9})
            await ws.send_json({"action": "press", "button": "x", "ref": 10})
            assert (await _next_with(ws, "ref"))["ref"] == 10
            state._set(True, "")
            reply = await _next_with(ws, "ref")
            assert reply == {"ok": True, "action": "text", "ref": 9}
            await ws.close()
        assert [t for t, _ in _kb_sent(session)] == [0x23, 0x23, 0x25, 0x23, 0x25]

    asyncio.run(scenario())


def test_keyboard_can_be_turned_off():
    import asyncio

    from ps5rmtctl.core import PS5Error
    from ps5rmtctl.service import PS5Service

    service = PS5Service("192.0.2.1", "u", idle_timeout=0)  # off by default
    service.ps5.device = _FakeDevice(on=True)
    assert service._status_locked()["keyboard_enabled"] is False

    async def scenario():
        await service.connect()
        try:
            await service.send_text("hi")
        except PS5Error as exc:
            assert "turned off" in str(exc)
        else:
            raise AssertionError("expected an error")

    asyncio.run(scenario())


def test_webui_has_text_entry_and_app_shortcuts():
    from ps5rmtctl.webui import INDEX_HTML as html

    assert 'id="typebar"' in html and "applyKeyboard(m.keyboard)" in html
    assert "action: 'text', text: typeInput.value, submit: true }, SUBMIT_TIMEOUT" in html
    assert "document.activeElement === typeInput" in html  # typing never drives the d-pad
    assert "RETIRED_APPS = ['Disney+']" in html
    for app in ("'Netflix'", "'YouTube'"):
        assert app in html
    assert "STEP_SET.has(s) || validTextStep(s)" in html and "prefGet('apps-seeded')" in html
    # App shortcuts search by name, so they only appear when the server can type.
    assert "lastStatus.keyboard_enabled && !keyboardEnabled" in html
    assert html.count("seedAppShortcuts()") == 2
    assert "if (me.texting) send({ action: 'keyboard', accept: false })" in html


# ------------------------------------------------------ ending sessions properly
class _Console:
    """A loopback stand-in for the console's control and stream ports."""

    async def __aenter__(self):
        import asyncio
        import socket

        loop = asyncio.get_running_loop()
        self.udp = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.udp.bind(("127.0.0.1", 0))
        self.udp.setblocking(False)
        self.server = await asyncio.start_server(self._accept, "127.0.0.1", 0)
        self.hung_up = asyncio.Event()
        self.session = await self._live_session(loop)
        return self

    async def __aexit__(self, *exc):
        self.udp.close()
        self.server.close()

    async def _accept(self, reader, writer):
        await reader.read()  # returns once the client closes the connection
        self.hung_up.set()
        writer.close()

    async def _live_session(self, loop):
        """A real library session, in the state it has once a link is up."""
        import asyncio
        import socket

        from pyremoteplay.session import Session
        from pyremoteplay.stream import RPStream

        session = Session("127.0.0.1", {}, loop=loop)
        session._ready_event, session._stop_event = asyncio.Event(), asyncio.Event()
        session._sock = socket.create_connection(self.server.sockets[0].getsockname())
        session._sock.setblocking(False)
        _, session._protocol = await loop.connect_accepted_socket(
            lambda: Session._Protocol(session), session._sock
        )
        self.stream = session._stream = RPStream(session, session._stop_event)
        self.stream._port = self.udp.getsockname()[1]
        await self.stream.async_connect()
        await self.datagram()  # INIT
        session._state = Session.State.READY
        return session

    async def datagram(self):
        import asyncio

        loop = asyncio.get_running_loop()
        return await asyncio.wait_for(loop.sock_recv(self.udp, 4096), 1)

    async def assert_ended(self):
        import asyncio

        assert b"Client Disconnecting" in await self.datagram()
        await asyncio.wait_for(self.hung_up.wait(), 1)
        assert self.stream._protocol.transport.is_closing()


def _install_teardown():
    from ps5rmtctl import teardown

    teardown.install()
    return teardown


def test_stop_tells_the_console_and_closes_both_sockets():
    import asyncio

    _install_teardown()

    async def scenario():
        async with _Console() as console:
            console.session.stop()
            console.session.stop()  # repeating it is harmless
            assert console.session.is_stopped
            await console.assert_ended()

    asyncio.run(scenario())


def test_session_the_console_ended_first_is_still_closed():
    import asyncio
    import types

    teardown = _install_teardown()

    async def scenario():
        async with _Console() as console:
            console.session.stop_event.set()  # what a DISCONNECT from the host does
            device = types.SimpleNamespace(session=console.session, disconnect=lambda: None)
            teardown.release(device)
            await console.assert_ended()

    asyncio.run(scenario())


def test_stopping_mid_network_test_opens_no_new_stream():
    import asyncio

    from pyremoteplay.session import Session

    _install_teardown()

    async def scenario():
        session = Session("127.0.0.1", {}, loop=asyncio.get_running_loop())
        session._ready_event, session._stop_event = asyncio.Event(), asyncio.Event()
        session._session_id = b"sid"
        session._start_stream()  # its socket is not open yet when we stop
        test = session._stream
        assert test.is_test
        session.stop()
        await asyncio.sleep(0.05)
        assert session._stream is None and test._protocol is None

    asyncio.run(scenario())


def test_sign_in_finishing_after_a_cancel_is_hung_up():
    import socket

    from pyremoteplay.session import Session

    teardown = _install_teardown()
    ours, theirs = socket.socketpair()
    session = Session("127.0.0.1", {})
    original = teardown._original_authenticate

    def slow_sign_in(self, nonce):
        self.stop()  # the user pressed Stop while the request was in flight
        self._sock = ours
        return True

    teardown._original_authenticate = slow_sign_in
    try:
        assert session._authenticate(b"") is False
    finally:
        teardown._original_authenticate = original
    theirs.settimeout(1)
    assert theirs.recv(1) == b"" and ours.fileno() == -1
    theirs.close()


def _with_quick_retries(func):
    def run():
        from ps5rmtctl import service

        saved = service.BUSY_RETRY_DELAY, service.REST_SETTLE
        service.BUSY_RETRY_DELAY, service.REST_SETTLE = 0.01, 0
        try:
            func()
        finally:
            service.BUSY_RETRY_DELAY, service.REST_SETTLE = saved

    run.__name__ = func.__name__
    return run


@_with_quick_retries
def test_link_waits_out_a_session_the_console_has_not_dropped():
    import asyncio

    from requests.exceptions import ConnectionError as PortClosed

    from ps5rmtctl.service import _IN_USE

    service, device = _fake_service(on=True)
    outcomes, sessions, phases = [_IN_USE, PortClosed("refused"), None], [], []

    async def connect():
        sessions.append(device.session)
        phases.append(service.phase)
        outcome = outcomes.pop(0)
        if isinstance(outcome, Exception):
            raise outcome
        device.session.error = outcome or ""
        return outcome is None

    device.connect = connect

    async def scenario():
        await asyncio.wait_for(service.connect(), 1)
        status = await service.status()
        assert status["session_ready"] and status["problem"] is None

    asyncio.run(scenario())
    assert phases == ["linking", "clearing", "clearing"]
    assert [s.stopped for s in sessions] == [True, True, False]  # no attempt leaks


def test_relinking_waits_for_the_console_to_finish_the_last_session():
    import asyncio
    import time

    service, device = _fake_service(on=True)
    service.cooldown = 0.1

    async def scenario():
        start = time.monotonic()
        await service.connect()
        assert time.monotonic() - start < 0.05  # nothing to wait for
        await service.disconnect()
        relink = asyncio.ensure_future(service.connect())
        await asyncio.sleep(0.05)
        assert device.connects == 1 and service.phase == "clearing"
        await asyncio.wait_for(relink, 1)
        assert device.connects == 2

    asyncio.run(scenario())


@_with_quick_retries
def test_link_problems_are_named_until_the_next_attempt():
    import asyncio

    from ps5rmtctl.core import PS5Error
    from ps5rmtctl.service import _IN_USE

    service, device = _fake_service(on=True)
    service.busy_timeout = 0.03
    service.connect_timeout = 0.05

    async def occupied():
        device.session.error = _IN_USE
        return False

    async def signed_in_but_silent():
        device.session.is_running, device.session.session_id = True, b""
        await asyncio.Event().wait()

    async def fails_with(kind):
        try:
            await asyncio.wait_for(service.connect(), 1)
        except PS5Error:
            assert (await service.status())["problem"]["kind"] == kind
        else:
            raise AssertionError("linked")

    async def scenario():
        device.connect = occupied
        await fails_with("occupied")
        device.connect = signed_in_but_silent
        await fails_with("stuck")
        await service.disconnect()  # dismissing it
        assert (await service.status())["problem"] is None

    asyncio.run(scenario())


class _RestingSession(_FakeSession):
    """A console that signs us in; it only becomes ready when not stuck."""

    is_running = True
    session_id = b""
    _protocol = object()

    def __init__(self, device, ready):
        self.device, self.is_ready = device, ready

    def _build_msg(self, msg_type, payload=b""):
        return msg_type

    def _send(self, message):
        assert message == 0x50  # STANDBY
        self.device.is_on = False


@_with_quick_retries
def test_reset_rests_wakes_and_links_a_stuck_console():
    import asyncio

    service, device = _fake_service(on=True)
    stuck = True

    def create_session(user, loop=None, receiver=None):
        device.session = _RestingSession(device, ready=not stuck)
        return device.session

    async def connect():
        if stuck:
            await asyncio.Event().wait()
        return True

    def wakeup(user=None):
        nonlocal stuck
        stuck = False
        device.wakeups += 1
        device.is_on = True

    device.create_session, device.connect, device.wakeup = create_session, connect, wakeup

    async def scenario():
        status = await asyncio.wait_for(service.reset(), 2)
        assert status["session_ready"] and device.wakeups == 1

    asyncio.run(scenario())


def test_wakeup_is_repeated_until_the_console_answers():
    import asyncio

    from ps5rmtctl import service as module

    service, device = _fake_service(on=False)

    def ignored_at_first(user=None):
        device.wakeups += 1
        device.is_on = device.wakeups >= 3

    async def wait_for_wakeup(timeout):
        await asyncio.sleep(timeout)
        return device.is_on

    device.wakeup, device.async_wait_for_wakeup = ignored_at_first, wait_for_wakeup
    saved, module.WAKE_RESEND = module.WAKE_RESEND, 0.01
    try:
        asyncio.run(asyncio.wait_for(service.wake(), 1))
    finally:
        module.WAKE_RESEND = saved
    assert device.wakeups == 3


def test_rest_mode_releases_the_session_and_input_does_not_undo_it():
    import asyncio

    from ps5rmtctl.service import ConsoleBusy

    service, device = _fake_service(on=True)
    device.create_session = lambda user, loop=None, receiver=None: (
        setattr(device, "session", _RestingSession(device, ready=True)) or device.session
    )
    going = None

    async def scenario():
        nonlocal going
        going = asyncio.Event()
        await service.connect()
        poll = service._poll_status

        async def slow_poll():
            await going.wait()
            return await poll()

        service._poll_status = slow_poll
        rest = asyncio.ensure_future(service.standby())
        await asyncio.sleep(0.01)
        for attempt in (service.press("x"), service.connect(), service.wake()):
            try:
                await asyncio.wait_for(attempt, 0.5)
            except ConsoleBusy:
                continue
            raise AssertionError("woke a console that was going to rest")
        going.set()
        status = await asyncio.wait_for(rest, 1)
        assert status["on"] is False and status["session_ready"] is False

    asyncio.run(scenario())
    assert device.wakeups == 0


def test_input_cannot_undo_rest_mode_during_the_cooldown():
    import asyncio

    from ps5rmtctl.service import ConsoleBusy

    service, device = _fake_service(on=True)
    service.cooldown = 0.1
    device.create_session = lambda user, loop=None, receiver=None: (
        setattr(device, "session", _RestingSession(device, ready=True)) or device.session
    )

    async def scenario():
        await service.connect()
        await service.disconnect()
        rest = asyncio.ensure_future(service.standby())
        await asyncio.sleep(0.03)
        try:
            await asyncio.wait_for(service.press("x"), 1)
        except ConsoleBusy:
            pass
        else:
            raise AssertionError("input accepted while going to rest")
        assert (await asyncio.wait_for(rest, 1))["on"] is False

    asyncio.run(scenario())
    assert device.wakeups == 0


def test_pages_hear_at_once_when_the_session_ends():
    import asyncio

    service, _ = _fake_service(on=True)

    async def scenario():
        async with _client(service) as client:
            auth = {"Authorization": f"Bearer {GOOD_TOKEN}"}
            ws = await client.ws_connect("/ws", headers=auth)
            for path in ("/api/connect", "/api/disconnect"):  # done by someone else
                assert (await client.post(path, headers=auth)).status == 200
                assert (await asyncio.wait_for(ws.receive_json(), 1)) == {"changed": True}
            assert service._clients == 1
            await ws.close()
            await asyncio.sleep(0.05)
            assert service._clients == 0 and service._abandoned_at is not None

    asyncio.run(scenario())


def test_png_icons_and_power_endpoints():
    import asyncio

    service, device = _fake_service(on=False)

    async def scenario():
        async with _client(service) as client:
            for size in (180, 512):
                icon = await client.get(f"/icon-{size}.png")
                assert icon.content_type == "image/png"
                assert (await icon.read()).startswith(b"\x89PNG")
            assert (await client.get("/icon-1.png")).status == 404
            for path in ("/api/standby", "/api/reset"):
                assert (await client.post(path)).status == 401
            auth = {"Authorization": f"Bearer {GOOD_TOKEN}"}
            assert (await client.post("/api/standby", headers=auth)).status == 200

    asyncio.run(scenario())
    assert device.wakeups == 0 and device.connects == 0  # already resting


def test_webui_explains_link_problems_and_confirms_disruptive_actions():
    from ps5rmtctl.webui import INDEX_HTML as html

    for element in ("alert-retry", "alert-reset", "menu-reset", "confirm-ok", "set-awake"):
        assert f'id="{element}"' in html, element
    # Rest mode and reset suspend whatever is running, so both ask first.
    assert html.index("await ask('Put the PS5 in rest mode?'") < html.index("bringUp('/api/standby'")
    assert html.index("await ask('Reset the PS5 link?'") < html.index("bringUp('/api/reset'")
    assert html.count("'/api/standby'") == 1 and html.count("'/api/reset'") == 1


def test_session_is_released_soon_after_the_last_page_closes():
    import asyncio

    from ps5rmtctl import service as module

    service, _ = _fake_service(on=True)
    service.idle_timeout = 60
    saved, module.ABANDONED_TIMEOUT = module.ABANDONED_TIMEOUT, 0.02

    async def scenario():
        service.client_opened()
        service.client_opened()
        await service.connect()
        service.client_closed()
        await asyncio.sleep(0.03)
        await service._release_if_idle()
        assert service.session_ready  # another page is still open
        service.client_closed()
        await service._release_if_idle()
        assert service.session_ready  # a page reload must not drop the link
        await asyncio.sleep(0.03)
        await service._release_if_idle()
        assert not service.session_ready

    try:
        asyncio.run(scenario())
    finally:
        module.ABANDONED_TIMEOUT = saved


def _run():
    from ps5rmtctl import service

    service.KEYBOARD_SUBMIT_SETTLE = 0  # the real pause waits for PS5 search results
    tests =[v for k, v in sorted(globals().items()) if k.startswith("test_")]
    for t in tests:
        t()
        print(f"  ok  {t.__name__}")
    print(f"\n{len(tests)} tests passed")


if __name__ == "__main__":
    _run()
    sys.exit(0)
