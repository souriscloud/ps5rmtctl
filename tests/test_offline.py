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

    from ps5rmtctl.server import _check_token, build_app
    from ps5rmtctl.service import PS5Service

    # token via header and via query param
    req = make_mocked_request("GET", "/api/status", headers={"Authorization": "Bearer abc"})
    assert _check_token(req, "abc")
    assert not _check_token(req, "nope")
    req_q = make_mocked_request("GET", "/ws?token=abc")
    assert _check_token(req_q, "abc")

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


class _FakeDevice:
    """A console in rest mode that records wakeups and sessions."""

    status_name = "standby"
    app_name = None

    def __init__(self, on=False):
        self.is_on = on
        self.session = None
        self.controller = _FakeController()
        self.wakeups = 0

    def disconnect(self):
        self.session = None

    async def async_get_status(self):
        return {}

    def wakeup(self, user=None):
        self.wakeups += 1
        self.is_on = True

    async def async_wait_for_wakeup(self, timeout):
        return True

    def create_session(self, user, loop=None, receiver=None):
        self.session = _FakeSession()
        return self.session

    async def connect(self):
        return True

    async def async_wait_for_session(self, timeout):
        return True


def _fake_service(on=False):
    from ps5rmtctl.service import PS5Service

    service = PS5Service("192.0.2.1", "u", idle_timeout=0)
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
                response = await client.post(path + "?token=tok", data=body)
                assert response.status == 400, (path, response.status)
            assert (await client.get("/api/status?token=%C3%A9")).status == 401

            ws = await client.ws_connect("/ws?token=tok")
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


def _run():
    tests =[v for k, v in sorted(globals().items()) if k.startswith("test_")]
    for t in tests:
        t()
        print(f"  ok  {t.__name__}")
    print(f"\n{len(tests)} tests passed")


if __name__ == "__main__":
    _run()
    sys.exit(0)
