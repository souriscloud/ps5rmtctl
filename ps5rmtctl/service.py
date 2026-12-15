"""Warm, self-healing Remote Play session for daemon/server use.

Unlike :meth:`core.PS5.session` (which opens and tears down a session per call),
``PS5Service`` holds ONE session open and reuses it, so a button press is a
single packet with no per-press handshake. It transparently re-establishes the
session if the console slept or the network blipped (``ensure_connected``), and
serializes all input through an asyncio lock.

Waking and linking can take a minute, so they run as one shared background task
outside that lock. Status, Unlink and shutdown stay responsive meanwhile, and
input that arrives during a link is refused rather than queued and replayed.

Everything runs on a single asyncio event loop (the daemon's) — the Remote Play
session is created with that loop, so there is no cross-thread access.
"""
from __future__ import annotations

import asyncio
import logging
import time
from contextlib import contextmanager
from typing import Callable, Dict, Iterable, List, Optional, Set

from . import keyboard
from .buttons import resolve
from .core import PS5, PS5Error

_LOGGER = logging.getLogger(__name__)

# Bounds on library calls that have no timeout of their own.
STATUS_TIMEOUT = 5.0
CONNECT_TIMEOUT = 20.0
# Longest a text request may wait for the console's keyboard to open.
MAX_KEYBOARD_WAIT = 10.0
# The console applies keyboard text asynchronously: accepting before it has
# echoed the text back submits an empty field, so wait for the echo first.
KEYBOARD_SETTLE = 0.3
KEYBOARD_ECHO_WAIT = 2.0
# Submitting soon after a fresh PS5 search opens leaves focus on the field
# (Cross then reopens the keyboard); 1.5 s was too short on the console, 3 s works.
KEYBOARD_SUBMIT_SETTLE = 3.0
# Consecutive unanswered status polls before the console counts as gone. One
# lost UDP packet must not drop a working session.
MAX_STATUS_MISSES = 3

_LIBRARY_ERRORS = (OSError, RuntimeError, ValueError, KeyError)


class ConsoleBusy(PS5Error):
    """The console is still waking or linking; the input was not sent."""


class _TimedHold:
    """One timed hold of a button, so its timer can only end that hold."""

    __slots__ = ("owner",)

    def __init__(self, owner: object):
        self.owner = owner


def _holder_owner(holder: object) -> object:
    return holder.owner if isinstance(holder, _TimedHold) else holder


def _drop_holder(holders: set[object], owner: object) -> None:
    """Remove ``owner``'s direct press and any timed holds it started."""
    holders.difference_update([h for h in holders if _holder_owner(h) is owner])


@contextmanager
def _library_errors(doing: str):
    """Turn pyremoteplay/network exceptions into a clean :class:`PS5Error`."""
    try:
        yield
    except PS5Error:
        raise
    except _LIBRARY_ERRORS as exc:
        _LOGGER.warning("Failed to %s: %s: %s", doing, type(exc).__name__, exc)
        raise PS5Error(f"Could not {doing} ({type(exc).__name__}).") from exc


def clamp_unit(value) -> float:
    """Coerce ``value`` to a float in [-1.0, 1.0]; non-numeric/NaN -> 0.0."""
    try:
        v = float(value)
    except (TypeError, ValueError, OverflowError):
        return 0.0
    if v != v:  # NaN
        return 0.0
    return max(-1.0, min(1.0, v))


class PS5Service:
    """Owns a long-lived Remote Play session to one console."""

    def __init__(
        self,
        host: str,
        user: str,
        *,
        wake_timeout: float = 60.0,
        session_timeout: float = 7.0,
        idle_timeout: float = 120.0,
        connect_timeout: float = CONNECT_TIMEOUT,
        status_timeout: float = STATUS_TIMEOUT,
        enable_keyboard: bool = False,
    ):
        self.ps5 = PS5(host, user)
        self.host = host
        self.user = user
        self.wake_timeout = wake_timeout
        self.session_timeout = session_timeout
        self.connect_timeout = connect_timeout
        self.status_timeout = status_timeout
        # Seconds of inactivity after which the session is auto-released so it
        # doesn't block other Remote Play clients. 0 disables auto-release.
        self.idle_timeout = idle_timeout
        self._last_activity = 0.0
        self._lock = asyncio.Lock()
        self._status_lock = asyncio.Lock()
        self._bringup: Optional[asyncio.Future] = None
        self._phase = "linking"
        self._answered = False
        self._status_misses = 0
        # Who is holding what. ``None`` is a REST caller; WebSocket clients pass
        # an owner so one client's disconnect never lets go of another's input.
        self._held: Dict[str, Set[object]] = {}
        self._stick_owner: Dict[str, object] = {}
        # Releases that failed to send and are retried while the session lives.
        self._unreleased_buttons: set[str] = set()
        self._unreleased_sticks: set[str] = set()
        # Remote keyboard: patches the library's control channel when enabled.
        self.enable_keyboard = enable_keyboard
        if enable_keyboard:
            keyboard.install()
        # Called with the keyboard state whenever the console opens, edits or
        # closes its on-screen keyboard (e.g. to push it to web clients).
        self.keyboard_listeners: List[Callable[[dict], None]] = []
        # Bumped by close_keyboard, so a text request still waiting for the
        # keyboard to open (a cancelled shortcut) gives up instead of typing.
        self._text_generation = 0

    @property
    def device(self):
        return self.ps5.device

    @property
    def controller(self):
        return self.device.controller

    @property
    def session_ready(self) -> bool:
        return self._is_ready()

    @property
    def linking(self) -> bool:
        """True while a wake or link is in progress."""
        return self._active_bringup() is not None

    @property
    def phase(self) -> str | None:
        """``"waking"`` or ``"linking"`` during a bring-up, otherwise None."""
        return self._phase if self.linking else None

    @property
    def reachable(self) -> bool:
        return self._answered and self._status_misses < MAX_STATUS_MISSES

    def _is_ready(self) -> bool:
        sess = self.device.session
        return sess is not None and sess.is_ready

    def _touch(self) -> None:
        self._last_activity = asyncio.get_running_loop().time()

    # ---------------------------------------------------------------- keyboard
    def _keyboard_state(self) -> Optional[keyboard.KeyboardState]:
        return keyboard.state_of(self.device.session) if self._is_ready() else None

    @property
    def keyboard(self) -> dict:
        """Whether the console's on-screen keyboard is open: ``{"open": bool}``."""
        state = self._keyboard_state()
        return state.as_dict() if state is not None else {"open": False}

    def _keyboard_changed(self, state: keyboard.KeyboardState) -> None:
        if keyboard.state_of(self.device.session) is not state:
            return  # a session we already dropped
        self._notify_keyboard(state.as_dict())

    def _notify_keyboard(self, snapshot: dict) -> None:
        for listener in list(self.keyboard_listeners):
            try:
                listener(snapshot)
            except Exception:
                _LOGGER.exception("Keyboard listener failed")

    def _keyboard_for_input(self) -> keyboard.KeyboardState:
        if not self.enable_keyboard:
            raise PS5Error("Text input is turned off on this server.")
        if not self._is_ready():
            raise PS5Error("Not linked to the console; text was not sent.")
        state = keyboard.state_of(self.device.session)
        if state is None:
            raise PS5Error("This session has no remote keyboard. Unlink and link again.")
        return state

    async def send_text(self, text: str, *, submit: bool = False, wait: float = 0.0) -> dict:
        """Put ``text`` into the console's open keyboard; ``submit`` confirms it.

        ``wait`` is how long to wait for the keyboard to open, e.g. right after
        a shortcut selected a search field. Never links: the keyboard can only
        be open on a live session.
        """
        state = self._keyboard_for_input()
        generation = self._text_generation
        if not state.is_open and wait > 0:
            try:
                await asyncio.wait_for(state.opened_event().wait(), min(wait, MAX_KEYBOARD_WAIT))
            except TimeoutError:
                pass
        async with self._lock:
            state = self._keyboard_for_input()
            if generation != self._text_generation:
                raise PS5Error("Text was cancelled.")
            if not state.is_open:
                raise PS5Error("The PS5 keyboard is not open. Select a text field first.")
            if submit and state.opened_at is not None:
                # A keyboard that has only just opened ignores text sent at once.
                settle = KEYBOARD_SETTLE - (time.monotonic() - state.opened_at)
                if settle > 0:
                    await asyncio.sleep(settle)
            echo = state.expect_echo()
            with _library_errors("type text"):
                keyboard.set_text(self.device.session, text)
            self._touch()
            if not submit:
                return {"text": text, "submitted": False}
            try:
                await asyncio.wait_for(echo.wait(), KEYBOARD_ECHO_WAIT)
            except TimeoutError:
                _LOGGER.warning("Console did not confirm the keyboard text; submitting anyway")
            await asyncio.sleep(KEYBOARD_SUBMIT_SETTLE)
            state = self._keyboard_for_input()
            if not state.is_open:
                raise PS5Error("The PS5 closed its keyboard before the text was submitted.")
            with _library_errors("submit text"):
                keyboard.close(self.device.session, accept=True)
            self._touch()
        return {"text": text, "submitted": True}

    async def close_keyboard(self, *, accept: bool = False) -> dict:
        """Close the console's keyboard, submitting (accept) or cancelling it."""
        self._text_generation += 1
        async with self._lock:
            state = self._keyboard_for_input()
            if state.is_open:
                with _library_errors("close the keyboard"):
                    keyboard.close(self.device.session, accept=accept)
                self._touch()
        return self.keyboard

    def _forget_inputs(self) -> None:
        self._held.clear()
        self._stick_owner.clear()
        self._unreleased_buttons.clear()
        self._unreleased_sticks.clear()

    def _drop_session(self) -> None:
        # Not via _is_ready(): a session that died on its own still had it open.
        state = keyboard.state_of(self.device.session)
        was_open = state is not None and state.is_open
        self.device.disconnect()
        self._forget_inputs()
        if was_open:  # tell pages to hide their text field
            self._notify_keyboard({"open": False})

    # ------------------------------------------------------------------ status
    async def _poll_status(self) -> dict:
        """Ask the console for its status; ``{}`` means it did not answer."""
        async with self._status_lock:
            try:
                status = await asyncio.wait_for(
                    self.device.async_get_status(), self.status_timeout
                )
            except _LIBRARY_ERRORS as exc:  # includes TimeoutError
                _LOGGER.debug("Status poll failed: %s", exc)
                status = {}
        if status:
            self._answered = True
            self._status_misses = 0
        else:
            self._status_misses += 1
        return status or {}

    def _unreachable_error(self) -> PS5Error:
        return PS5Error("Console is not responding. Is it plugged in and on the network?")

    # ---------------------------------------------------------- wake / link task
    def _active_bringup(self) -> Optional[asyncio.Future]:
        task = self._bringup
        return task if task is not None and not task.done() else None

    def _start_bringup(self, coro) -> asyncio.Future:
        task = asyncio.ensure_future(coro)
        # Mark any failure as retrieved even if every waiter has gone away.
        task.add_done_callback(lambda t: t.cancelled() or t.exception())
        self._bringup = task
        return task

    async def _join(self, task: asyncio.Future) -> None:
        """Wait for the shared task without letting our own cancellation kill it."""
        try:
            await asyncio.shield(task)
        except asyncio.CancelledError:
            current = asyncio.current_task()
            if task.cancelled() and not (current and current.cancelling()):
                raise PS5Error("Linking was cancelled.") from None
            raise

    async def abort_link(self) -> None:
        """Cancel an in-progress wake/link, if any."""
        task = self._active_bringup()
        if task is not None:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)

    async def _wake(self) -> None:
        if self.device.is_on:
            return
        _LOGGER.info("Console is in rest mode; sending wakeup")
        previous, self._phase = self._phase, "waking"
        try:
            self.device.wakeup(user=self.user)  # quick DDP packet
            # The library's loop only checks its timeout between status polls.
            try:
                woke = await asyncio.wait_for(
                    self.device.async_wait_for_wakeup(self.wake_timeout),
                    self.wake_timeout + self.status_timeout,
                )
            except TimeoutError:
                woke = False
            if not woke:
                raise PS5Error("Timed out waiting for the console to wake.")
        finally:
            self._phase = previous

    async def _wake_flow(self) -> None:
        self._phase = "waking"
        with _library_errors("wake the console"):
            if not await self._poll_status():
                raise self._unreachable_error()
            await self._wake()
            await self._poll_status()

    async def _link_flow(self, wake: bool) -> None:
        self._phase = "linking"
        try:
            with _library_errors("link to the console"):
                # Drop any dead session and refresh status (also populates the
                # MAC used as the per-console key for create_session / wakeup).
                self._drop_session()
                # An unanswered poll leaves the library's last status in place,
                # so is_on can't be trusted here. Fail now instead of waiting.
                if not await self._poll_status():
                    raise self._unreachable_error()
                if not self.device.is_on:
                    if not wake:
                        raise PS5Error("Console is off and wake is disabled.")
                    await self._wake()
                    await self._poll_status()

                loop = asyncio.get_running_loop()
                sess = self.device.create_session(self.user, loop=loop, receiver=None)
                if sess is None:
                    raise PS5Error(
                        f"Could not create session. Is user '{self.user}' registered with this console?"
                    )
                if self.enable_keyboard:
                    keyboard.attach(sess, self._keyboard_changed)
                # The library's start() can wait forever if the console drops
                # the connection mid-handshake.
                try:
                    started = await asyncio.wait_for(self.device.connect(), self.connect_timeout)
                except TimeoutError:
                    raise PS5Error("Timed out connecting to the console.") from None
                if not started:
                    err = getattr(self.device.session, "error", "unknown error")
                    raise PS5Error(f"Session failed to start: {err}")
                if not await self.device.async_wait_for_session(self.session_timeout):
                    raise PS5Error("Timed out waiting for the session to become ready.")
                # A new session starts its idle period now, not at the last input.
                self._touch()
        except BaseException:
            self.device.disconnect()
            raise
        _LOGGER.info("Warm session ready: %s as %s", self.host, self.user)

    async def ensure_connected(self, *, wake: bool = True) -> None:
        """(Re)establish the warm session, joining any wake/link already running."""
        if self._is_ready():
            return
        task = self._active_bringup()
        if task is not None:
            await self._join(task)
            if self._is_ready():
                return
        task = self._active_bringup() or self._start_bringup(self._link_flow(wake))
        await self._join(task)

    async def _ready_for_input(self) -> None:
        if self._is_ready():
            return
        if self.linking:
            raise ConsoleBusy("Still linking to the console; input ignored.")
        await self.ensure_connected()

    # ------------------------------------------------------- lifecycle (on-demand)
    async def connect(self) -> dict:
        """Explicitly establish the session (waking the console if needed)."""
        await self.ensure_connected()
        self._touch()
        return self._status_locked()

    async def disconnect(self) -> dict:
        """Release the session immediately so other Remote Play clients can connect."""
        await self.abort_link()
        async with self._lock:
            self._drop_session()
            _LOGGER.info("Session released on request")
            return self._status_locked()

    # ----------------------------------------------------------------- actions
    async def tap(self, names: Iterable[str], *, delay: float = 0.1, gap: float = 0.08) -> List[str]:
        buttons = [resolve(n) for n in names]
        await self._ready_for_input()
        async with self._lock:
            self._require_session()
            await self._retry_releases()
            with _library_errors("send input"):
                for i, button in enumerate(buttons):
                    try:
                        await self.controller.async_button(button, "tap", delay=delay)
                    except asyncio.CancelledError:
                        # Cancelled between the tap's press and release.
                        if button not in self._held:
                            await self._send_releases([button], [])
                        raise
                    if gap and i < len(buttons) - 1:
                        await asyncio.sleep(gap)
            self._touch()
        return buttons

    def _require_session(self) -> None:
        if not self._is_ready():
            raise PS5Error("The session dropped; input was not sent.")

    async def press(self, name: str, *, owner: object = None) -> str:
        button = resolve(name)
        await self._ready_for_input()
        async with self._lock:
            self._require_session()
            self._unreleased_buttons.discard(button)
            await self._retry_releases()
            with _library_errors("send input"):
                await self.controller.async_button(button, "press")
            self._held.setdefault(button, set()).add(owner)
            self._touch()
        return button

    async def release(self, name: str, *, owner: object = None) -> str:
        """Let go of a button. A WebSocket owner only drops its own hold."""
        button = resolve(name)
        async with self._lock:
            # Nothing can be held without a session, so never link/wake to release.
            if not self._is_ready():
                self._held.pop(button, None)
                return button
            owners = self._held.get(button, set())
            if owner is None:
                owners.clear()
            else:
                _drop_holder(owners, owner)
            if owners:
                return button  # another client is still holding it
            self._held.pop(button, None)
            self._unreleased_buttons.discard(button)
            await self._retry_releases()
            with _library_errors("send input"):
                await self.controller.async_button(button, "release")
            self._touch()
        return button

    async def stick(self, side: str, x, y, *, owner: object = None) -> dict:
        """Set an analog stick position. ``x``/``y`` in [-1, 1] (auto-clamped).

        x: left -1 .. right +1; y: up -1 .. down +1. The value persists on the
        console until changed, so a single STATE packet per change is enough —
        no background streaming thread needed.
        """
        side = str(side or "").strip().lower()
        if side not in ("left", "right"):
            raise PS5Error(f"Invalid stick {side!r}: expected 'left' or 'right'.")
        x, y = clamp_unit(x), clamp_unit(y)
        centered = x == 0.0 and y == 0.0
        # Centering is a no-op without a session; never link/wake just for it.
        if centered and not self._is_ready():
            self._stick_owner.pop(side, None)
            return {"stick": side, "x": x, "y": y}
        await self._ready_for_input()
        async with self._lock:
            self._require_session()
            self._unreleased_sticks.discard(side)
            await self._retry_releases()
            with _library_errors("send input"):
                self.controller.stick(side, point=(x, y))
                self.controller.update_sticks()
            if centered:
                self._stick_owner.pop(side, None)
            else:
                self._stick_owner[side] = owner
            self._touch()
        return {"stick": side, "x": x, "y": y}

    async def release_owner(self, owner: object) -> None:
        """Release what ``owner`` holds, leaving other clients' inputs alone.

        Called when a client disconnects so anything held at the moment the
        socket dropped doesn't stay stuck down on the console.
        """
        async with self._lock:
            buttons = []
            for button, owners in list(self._held.items()):
                had_any = bool(owners)
                _drop_holder(owners, owner)
                if had_any and not owners:
                    del self._held[button]
                    buttons.append(button)
            sticks = [side for side, who in self._stick_owner.items() if who is owner]
            for side in sticks:
                del self._stick_owner[side]
            if not self._is_ready() or not (buttons or sticks):
                return
            failure = await self._send_releases(buttons, sticks)
            if failure is not None:
                with _library_errors("release input"):
                    raise failure
            self._touch()

    async def _send_releases(self, buttons: Iterable[str], sticks: Iterable[str]) -> Exception | None:
        """Try every release, remember those that failed, return the first error."""
        failure: Exception | None = None
        for button in buttons:
            try:
                await self.controller.async_button(button, "release")
                self._unreleased_buttons.discard(button)
            except _LIBRARY_ERRORS as exc:
                self._unreleased_buttons.add(button)
                failure = failure or exc
        sticks = list(sticks)
        if sticks:
            try:
                for side in sticks:
                    self.controller.stick(side, point=(0.0, 0.0))
                self.controller.update_sticks()
                self._unreleased_sticks.difference_update(sticks)
            except _LIBRARY_ERRORS as exc:
                self._unreleased_sticks.update(sticks)
                failure = failure or exc
        return failure

    async def _retry_releases(self) -> None:
        """Resend failed releases, skipping anything pressed again since. Needs the lock."""
        if not (self._unreleased_buttons or self._unreleased_sticks) or not self._is_ready():
            return
        self._unreleased_buttons.difference_update(self._held)
        self._unreleased_sticks.difference_update(self._stick_owner)
        failure = await self._send_releases(
            list(self._unreleased_buttons), list(self._unreleased_sticks)
        )
        if failure is not None:
            _LOGGER.warning("Retrying input release failed: %s", type(failure).__name__)

    async def _end_timed_hold(self, button: str, holder: _TimedHold) -> None:
        """Finish one timed hold, unless it was already released or replaced."""
        async with self._lock:
            owners = self._held.get(button)
            if owners is None or holder not in owners:
                return
            owners.discard(holder)
            if owners:
                return
            del self._held[button]
            if not self._is_ready():
                return
            self._unreleased_buttons.discard(button)
            await self._retry_releases()
            with _library_errors("send input"):
                await self.controller.async_button(button, "release")
            self._touch()

    async def hold(self, name: str, duration: float = 1.0, *, owner: object = None) -> str:
        holder = _TimedHold(owner)
        button = await self.press(name, owner=holder)
        # Sleep outside the lock so Unlink and other input still work mid-hold.
        try:
            await asyncio.sleep(duration)
        finally:
            await self._end_timed_hold(button, holder)
        return button

    def _client_is_holding(self) -> bool:
        # REST presses are excluded: a caller that never releases must not be
        # able to keep the console's only session open forever.
        return any(
            _holder_owner(o) is not None for owners in self._held.values() for o in owners
        ) or any(
            o is not None for o in self._stick_owner.values()
        )

    async def run_idle_watcher(self) -> None:
        """Background task: release the session after `idle_timeout` of inactivity."""
        if self.idle_timeout <= 0:
            return
        try:
            while True:
                await asyncio.sleep(min(self.idle_timeout, 15.0))
                await self._release_if_idle()
        except asyncio.CancelledError:
            pass

    async def _release_if_idle(self) -> None:
        if self._unreleased_buttons or self._unreleased_sticks:
            async with self._lock:
                await self._retry_releases()
        if not self._is_ready() or self.linking or self._client_is_holding():
            return
        idle = asyncio.get_running_loop().time() - self._last_activity
        if idle < self.idle_timeout:
            return
        async with self._lock:
            idle = asyncio.get_running_loop().time() - self._last_activity
            if (
                self._is_ready()
                and not self.linking
                and not self._client_is_holding()
                and idle >= self.idle_timeout
            ):
                self._drop_session()
                _LOGGER.info("Released idle session after %.0fs", idle)

    async def wake(self) -> dict:
        task = self._active_bringup()
        await self._join(task if task is not None else self._start_bringup(self._wake_flow()))
        return self._status_locked()

    async def status(self) -> dict:
        # Don't poll during a wake/link: that flow is already polling.
        if not self.linking:
            await self._poll_status()
            if not self.reachable and self._is_ready():
                async with self._lock:
                    if not self.reachable and self._is_ready():
                        self._drop_session()
                        _LOGGER.warning("Console stopped responding; dropped the session")
        return self._status_locked()

    def _status_locked(self) -> dict:
        reachable = self.reachable
        return {
            "host": self.host,
            "user": self.user,
            "reachable": reachable,
            "linking": self.linking,
            "phase": self.phase,
            "on": reachable and self.device.is_on,
            "status": self.device.status_name if reachable else "unreachable",
            "app": self.device.app_name if reachable else None,
            "session_ready": self._is_ready(),
            "keyboard": self.keyboard,
            "keyboard_enabled": self.enable_keyboard,
        }

    async def close(self) -> None:
        await self.abort_link()
        async with self._lock:
            self._drop_session()
            _LOGGER.info("Service closed; session disconnected")
