"""End Remote Play sessions completely, leaving nothing of ours behind.

A PS5 allows one Remote Play session at a time, so whatever we fail to close can
stand in the way of the next link. pyremoteplay 0.7.6 leaves things open in
several ways, all patched here:

* ``Session.stop`` sets the stop event it shares with the live stream *before*
  asking the stream to stop. The stream sees the event, assumes it already
  stopped, and neither sends DISCONNECT nor closes its UDP socket. That socket
  then stays open for the life of the process, still acknowledging the console.
* The same check makes ``Session.stop`` do nothing at all when the console ended
  the session first, leaving the control connection open too.
* Stopping during the network test runs the "test finished" callback, which
  opens the real stream on a session that has already ended.
* A link cancelled while the sign-in request runs in a worker thread leaves the
  connection that thread opens with no owner.

It also waits less for the network test. The test either answers in about 0.1 s
or not at all, and its results only matter for video, which we never request.
"""
from __future__ import annotations

import asyncio
import logging
import socket

from pyremoteplay.session import Session
from pyremoteplay.stream import RPStream

_LOGGER = logging.getLogger(__name__)

NETWORK_TEST_TIMEOUT = 1.0  # the library waits 3 s

_CLOSED = "_ps5rmtctl_closed"
_installed = False


def _is_closed(session) -> bool:
    return getattr(session, _CLOSED, False)


def _quietly(what: str, func, *args, **kwargs) -> None:
    """Run one teardown step; a failure must not skip the steps after it."""
    try:
        func(*args, **kwargs)
    except Exception as exc:
        _LOGGER.debug("Teardown: could not %s: %s: %s", what, type(exc).__name__, exc)


def _close_stream(stream) -> None:
    """Tell the console we are leaving, then close the stream's UDP socket."""
    stream._cb_stop = None  # never let a finished test start the real stream
    stream._stop_event.set()
    protocol = stream._protocol
    if protocol is None:
        return  # not open yet: async_connect closes it when it is
    _quietly("send the stream disconnect", stream._disconnect)
    _quietly("close the stream", protocol.close)


def _close_socket(sock) -> None:
    # shutdown() reaches the console even if another copy of the descriptor is
    # still waiting to be garbage collected.
    _quietly("shut the control socket down", sock.shutdown, socket.SHUT_RDWR)


def _stop(self) -> None:
    """Replacement for ``Session.stop``: complete, and safe to call repeatedly."""
    if _is_closed(self):
        return
    setattr(self, _CLOSED, True)
    stream, self._stream = self._stream, None
    if stream is not None:
        _close_stream(stream)
    if self._stop_event is not None:
        self._stop_event.set()
    self._state = Session.State.STOP
    for task in self._tasks:
        task.cancel()
    self._tasks = []
    executor, self._thread_executor = self._thread_executor, None
    if executor is not None:
        executor.shutdown(wait=False)  # waiting would freeze the event loop
    protocol, self._protocol = self._protocol, None
    if protocol is not None:
        protocol.close()
    if self._sock is not None:
        _close_socket(self._sock)
        if protocol is None:  # no transport owns it
            self._sock.close()
    events, self._events = self._events, None
    if events is not None:
        events.emit("stop")
        events.remove_all_listeners()


_original_authenticate = Session._authenticate


def _authenticate(self, nonce: bytes) -> bool:
    """Runs in a worker thread, so the link may be cancelled at any moment."""
    if _is_closed(self):
        return False
    accepted = _original_authenticate(self, nonce)
    if accepted and _is_closed(self):
        _close_socket(self._sock)
        self._sock.close()
        return False
    return accepted


_original_start_stream = Session._start_stream


def _start_stream(self, test=True, mtu=None, rtt=None) -> None:
    if not _is_closed(self):
        _original_start_stream(self, test=test, mtu=mtu, rtt=rtt)


async def _wait_for_test(self, stop_event) -> None:
    test = self._stream
    try:
        await asyncio.wait_for(stop_event.wait(), timeout=NETWORK_TEST_TIMEOUT)
    except TimeoutError:
        if not _is_closed(self) and self._stream is test and test is not None:
            _LOGGER.debug("Network test did not answer; using defaults")
            test.stop()


async def _async_connect(self) -> None:
    """Open the stream, unless the session ended while the socket was opening."""
    _, protocol = await self._session.loop.create_datagram_endpoint(
        lambda: RPStream.Protocol(self), local_addr=("0.0.0.0", 0)
    )
    if self._stop_event.is_set() or _is_closed(self._session):
        protocol.close()
        return
    self._protocol = protocol
    self._send_init()


def release(device) -> None:
    """Disconnect ``device`` whatever state its session is in.

    ``RPDevice.disconnect`` only stops a session it considers running, which
    skips one that is still signing in or that the console already ended.
    """
    session = device.session
    device.disconnect()
    if session is not None:
        session.stop()


def install() -> None:
    """Patch pyremoteplay. Safe to call more than once."""
    global _installed
    if _installed:
        return
    Session.stop = _stop
    Session._authenticate = _authenticate
    Session._start_stream = _start_stream
    Session._wait_for_test = _wait_for_test
    RPStream.async_connect = _async_connect
    _installed = True
