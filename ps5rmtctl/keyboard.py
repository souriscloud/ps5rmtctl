"""Type into the PS5's on-screen keyboard over the Remote Play control channel.

When a Remote Play client enables the remote keyboard, the console tells it
whenever its on-screen keyboard opens (and with what text), and accepts the
whole string from the client instead of letter-by-letter d-pad input. The
message layout follows Chiaki (``lib/src/ctrl.c``).

pyremoteplay 0.7.6 names these message types but neither handles nor sends
them, and its control-channel plumbing has three gaps this module patches:

* ``_build_msg`` encrypts the payload but sends the plaintext, and it advances
  the cipher counter even for empty payloads. The console (like Chiaki) counts
  one step per payload only, so every later payload would decrypt as garbage.
* The heartbeat reply carries a stray 8-byte header as a plaintext payload;
  Chiaki sends it with no payload.
* ``data_received`` treats each TCP read as exactly one message. Reads can hold
  several messages or a partial one, and each payload has its own counter.

The patches apply to every pyremoteplay ``Session`` once :func:`install` runs;
only sessions passed to :func:`attach` turn the keyboard on.
"""
from __future__ import annotations

import asyncio
import logging
import struct
import time
from collections.abc import Callable

from pyremoteplay.session import Session

_LOGGER = logging.getLogger(__name__)

HEADER = struct.Struct("!IHxx")  # payload size, message type, padding

MSG_KEYBOARD_ENABLE = 0x0D
MSG_KEYBOARD_ENABLE_TOGGLE = 0x20
MSG_KEYBOARD_OPEN = 0x21
MSG_KEYBOARD_CLOSE_REMOTE = 0x22
MSG_KEYBOARD_TEXT_CHANGE_REQ = 0x23
MSG_KEYBOARD_TEXT_CHANGE_RES = 0x24
MSG_KEYBOARD_CLOSE_REQ = 0x25
MSG_SESSION_ID = 0x33
MSG_HEARTBEAT_RESPONSE = 0x1FE

_INCOMING = (MSG_KEYBOARD_OPEN, MSG_KEYBOARD_CLOSE_REMOTE, MSG_KEYBOARD_TEXT_CHANGE_RES)
# Chiaki sends this fixed "signature" to enable the keyboard; its meaning is unknown.
_ENABLE_SIGNATURE = bytes([0, 0, 0, 1, 0, 0, 0x05, 0xAE]) + bytes(8)
_OPEN_HEADER = struct.Struct("!28xI")              # ..., text length
_TEXT_RESPONSE_HEADER = struct.Struct("!III4x16x4xI")  # counter, ?, length, ..., length
_TEXT_REQUEST_HEADER = struct.Struct("!II8x16xI")   # counter, length, ..., length
_ACCEPT = b"\x00\x00\x00\x00"
_CANCEL = b"\x00\x00\x00\x01"
# A control message is a few hundred bytes at most; anything far larger means
# we lost the framing, so hand the bytes to the library as before.
_MAX_PAYLOAD = 1 << 16

_ATTR = "_ps5rmtctl_keyboard"
_installed = False


class KeyboardState:
    """The console's on-screen keyboard as last reported, for one session."""

    def __init__(self, on_change: Callable[[KeyboardState], None] | None = None):
        self.enabled = False
        self.is_open = False
        self.text = ""
        self.counter = 0
        self.buffer = bytearray()
        self.on_change = on_change
        self.echoed = ""
        self.opened_at: float | None = None
        self._opened: asyncio.Event | None = None
        self._echo: asyncio.Event | None = None

    def as_dict(self) -> dict:
        # The text stays on the server: it may be a password typed at the TV.
        return {"open": self.is_open}

    def opened_event(self) -> asyncio.Event:
        if self._opened is None:
            self._opened = asyncio.Event()
            if self.is_open:
                self._opened.set()
        return self._opened

    def expect_echo(self) -> asyncio.Event:
        """An event set when the console next echoes the keyboard text."""
        self._echo = asyncio.Event()
        return self._echo

    def _echo_received(self, text: str) -> None:
        self.echoed = text
        if self._echo is not None:
            self._echo.set()

    def _set(self, is_open: bool, text: str | None = None) -> None:
        changed = is_open != self.is_open or (text is not None and text != self.text)
        if is_open and not self.is_open:
            self.opened_at = time.monotonic()
        self.is_open = is_open
        if text is not None:
            self.text = text
        elif not is_open:
            self.text = ""
        if self._opened is not None:
            if is_open:
                self._opened.set()
            else:
                self._opened.clear()
        if changed and self.on_change is not None:
            try:
                self.on_change(self)
            except Exception:  # a listener must never break the session
                _LOGGER.exception("Keyboard listener failed")


def attach(session, on_change: Callable[[KeyboardState], None] | None = None) -> KeyboardState:
    """Turn the remote keyboard on for ``session`` once it is up."""
    state = KeyboardState(on_change)
    setattr(session, _ATTR, state)
    return state


def state_of(session) -> KeyboardState | None:
    return getattr(session, _ATTR, None) if session is not None else None


# ----------------------------------------------------------------- sending
def _send_ctrl(session, msg_type: int, payload: bytes = b"") -> None:
    if not session.is_ready:
        raise RuntimeError("Remote Play session is not ready")
    session._send(session._build_msg(msg_type, payload))


def set_text(session, text: str) -> None:
    """Replace the text in the console's open keyboard."""
    state = state_of(session)
    if state is None:
        raise RuntimeError("Keyboard is not enabled for this session")
    data = text.encode("utf-8")
    state.counter += 1
    header = _TEXT_REQUEST_HEADER.pack(state.counter, len(data), len(data))
    _send_ctrl(session, MSG_KEYBOARD_TEXT_CHANGE_REQ, header + data)
    _LOGGER.info("Sent keyboard text (length %d, request %d)", len(data), state.counter)
    state.text = text


def close(session, accept: bool) -> None:
    """Close the console's keyboard: accept submits the text, else cancel."""
    state = state_of(session)
    if state is None:
        raise RuntimeError("Keyboard is not enabled for this session")
    _send_ctrl(session, MSG_KEYBOARD_CLOSE_REQ, _ACCEPT if accept else _CANCEL)
    _LOGGER.info("Asked the console to %s its keyboard", "accept" if accept else "cancel")
    state._set(False)


def _enable(session, state: KeyboardState) -> None:
    state.enabled = True
    session._send(session._build_msg(MSG_KEYBOARD_ENABLE, _ENABLE_SIGNATURE))
    session._send(session._build_msg(MSG_KEYBOARD_ENABLE_TOGGLE, b"\x01"))
    _LOGGER.info("Remote keyboard enabled")


# ---------------------------------------------------------------- receiving
def _text_after(payload: bytes, header: struct.Struct, length: int) -> str:
    return payload[header.size:header.size + length].decode("utf-8", "replace")


def _on_keyboard_message(state: KeyboardState, msg_type: int, payload: bytes) -> None:
    if msg_type == MSG_KEYBOARD_OPEN:
        if len(payload) < _OPEN_HEADER.size:
            _LOGGER.warning("Short keyboard-open message (%d bytes)", len(payload))
            return
        (length,) = _OPEN_HEADER.unpack_from(payload)
        _LOGGER.info("Console opened its keyboard (%d bytes, text length %d)", len(payload), length)
        state._set(True, _text_after(payload, _OPEN_HEADER, length))
    elif msg_type == MSG_KEYBOARD_TEXT_CHANGE_RES:
        if len(payload) < _TEXT_RESPONSE_HEADER.size:
            _LOGGER.warning("Short keyboard-text message (%d bytes)", len(payload))
            return
        _, _, length, _ = _TEXT_RESPONSE_HEADER.unpack_from(payload)
        text = _text_after(payload, _TEXT_RESPONSE_HEADER, length)
        _LOGGER.info("Console echoed keyboard text (length %d)", length)
        state._echo_received(text)
        # The console echoes our text, possibly after we already submitted and
        # closed it: an echo updates the text but never reopens the keyboard.
        if state.is_open:
            state._set(True, text)
    elif msg_type == MSG_KEYBOARD_CLOSE_REMOTE:
        _LOGGER.info("Console closed its keyboard (%d bytes)", len(payload))
        state._set(False)


_original_handle = Session._handle


def _dispatch(self, message: bytes, state: KeyboardState | None) -> None:
    msg_type = struct.unpack_from("!H", message, 4)[0]
    if msg_type in _INCOMING:
        payload = message[HEADER.size:]
        if payload:
            payload = self._cipher.decrypt(payload)  # keeps the counter in step
        if state is not None:
            _on_keyboard_message(state, msg_type, payload)
        return
    _original_handle(self, message)
    if (
        msg_type == MSG_SESSION_ID
        and state is not None
        and not state.enabled
        and self.session_id
    ):
        try:
            _enable(self, state)
        except Exception:
            _LOGGER.exception("Could not enable the remote keyboard")


def _handle(self, data: bytes) -> None:
    state = state_of(self)
    buffer = state.buffer if state is not None else bytearray()
    buffer += data
    while len(buffer) >= HEADER.size:
        size, _ = HEADER.unpack_from(buffer)
        if size > _MAX_PAYLOAD:
            _LOGGER.warning("Control message framing lost; passing %d bytes through", len(buffer))
            rest = bytes(buffer)
            buffer.clear()
            _original_handle(self, rest)
            return
        end = HEADER.size + size
        if len(buffer) < end:
            break  # wait for the rest of this message
        message = bytes(buffer[:end])
        del buffer[:end]
        _dispatch(self, message, state)
    if state is None and buffer:
        _original_handle(self, bytes(buffer))  # unattached session: keep old behaviour


def _build_msg(self, msg_type: int, payload: bytes = b"") -> bytes:
    payload = bytes(payload)
    if payload:
        payload = self._cipher.encrypt(payload)
    return HEADER.pack(len(payload), msg_type) + payload


def _send_hb_response(self) -> None:
    self._send(self._build_msg(MSG_HEARTBEAT_RESPONSE))


def install() -> None:
    """Patch pyremoteplay's control channel. Safe to call more than once."""
    global _installed
    if _installed:
        return
    Session._handle = _handle
    Session._build_msg = _build_msg
    Session._send_hb_response = _send_hb_response
    _installed = True
