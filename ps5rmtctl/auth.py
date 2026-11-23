"""Sign-in primitives for the control server (no aiohttp dependency).

* API token validation and constant-time comparison.
* Signed session values for the browser cookie. They are derived from the API
  token, so they never contain it and all stop working when it changes.
* Failed-login rate limiting per client address.
* Trusted-proxy handling for ``X-Forwarded-*`` and same-origin checks.
"""
from __future__ import annotations

import hashlib
import hmac
import ipaddress
import json
import logging
import os
import pathlib
import secrets
import tempfile
import time
from collections import OrderedDict, deque
from collections.abc import Callable, Iterable
from urllib.parse import urlsplit

_LOGGER = logging.getLogger(__name__)

SESSION_COOKIE = "ps5rmtctl_session"
SESSION_MAX_AGE = 365 * 24 * 3600  # a phone should stay signed in

MIN_TOKEN_LENGTH = 16
TOKEN_HINT = 'python3 -c "import secrets; print(secrets.token_urlsafe(32))"'

_IPAddress = ipaddress.IPv4Address | ipaddress.IPv6Address
_DEFAULT_PORTS = {"http": 80, "https": 443}


def token_problem(token: str) -> str | None:
    """Return why ``token`` is unacceptable as an API token, or None if it is fine."""
    if len(token) < MIN_TOKEN_LENGTH:
        return (
            f"The API token must be at least {MIN_TOKEN_LENGTH} characters "
            f"(got {len(token)}). Generate one with:  {TOKEN_HINT}"
        )
    return None


def tokens_equal(supplied: str, token: str) -> bool:
    # Compare bytes: compare_digest raises TypeError on non-ASCII str input.
    # surrogatepass: JSON can carry lone surrogates, which must not crash this.
    return hmac.compare_digest(
        supplied.encode("utf-8", "surrogatepass"), token.encode("utf-8", "surrogatepass")
    )


class SessionManager:
    """Issues and verifies ``v1.<expiry>.<id>.<signature>`` cookie values.

    The signing key is derived from the API token. Rotating the token therefore
    invalidates every session. Sign-outs are remembered until the session would
    have expired. With ``revocations_path`` they also survive a restart; the file
    holds only session ids and expiry times, which cannot be used to sign in.
    """

    def __init__(
        self,
        token: str,
        *,
        now: Callable[[], float] = time.time,
        revocations_path: str | os.PathLike | None = None,
    ):
        self._key = hmac.new(
            token.encode("utf-8", "surrogatepass"), b"ps5rmtctl-session-key-v1", hashlib.sha256
        ).digest()
        self._now = now
        self._path = pathlib.Path(revocations_path) if revocations_path else None
        self._revoked: dict[str, int] = self._load_revocations()

    def _load_revocations(self) -> dict[str, int]:
        if self._path is None:
            return {}
        try:
            stored = json.loads(self._path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return {}
        except (OSError, ValueError) as exc:
            _LOGGER.warning("Could not read saved sign-outs: %s", type(exc).__name__)
            return {}
        if not isinstance(stored, dict):
            _LOGGER.warning("Ignoring malformed saved sign-outs")
            return {}
        now = self._now()
        return {
            sid: exp
            for sid, exp in stored.items()
            if isinstance(exp, int) and not isinstance(exp, bool) and exp > now
        }

    def _save_revocations(self) -> None:
        if self._path is None:
            return
        temp = None
        try:
            self._path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
            fd, temp = tempfile.mkstemp(dir=self._path.parent, prefix=".revoked-")
            with os.fdopen(fd, "w", encoding="utf-8") as handle:  # mkstemp is 0600
                json.dump(self._revoked, handle)
            os.replace(temp, self._path)
        except OSError as exc:
            # The sign-out still holds until the next restart.
            _LOGGER.warning("Could not save sign-out: %s", type(exc).__name__)
            if temp is not None:
                try:
                    os.unlink(temp)
                except OSError:
                    pass

    def _sign(self, expiry: str, session_id: str) -> str:
        message = f"v1.{expiry}.{session_id}".encode("ascii")
        return hmac.new(self._key, message, hashlib.sha256).hexdigest()

    def issue(self) -> str:
        expiry = str(int(self._now()) + SESSION_MAX_AGE)
        session_id = secrets.token_urlsafe(16)
        return f"v1.{expiry}.{session_id}.{self._sign(expiry, session_id)}"

    def verify(self, value: str | None) -> str | None:
        """Return the session id if ``value`` is a live session, else None."""
        if not value or not value.isascii():
            return None
        parts = value.split(".")
        if len(parts) != 4 or parts[0] != "v1" or not parts[1].isdecimal():
            return None
        _, expiry, session_id, signature = parts
        if not hmac.compare_digest(signature, self._sign(expiry, session_id)):
            return None
        if int(expiry) <= self._now() or session_id in self._revoked:
            return None
        return session_id

    def revoke(self, value: str | None) -> str | None:
        """Revoke a live session and return its id (None if it was not live)."""
        session_id = self.verify(value)
        if session_id is None:
            return None
        now = self._now()
        self._revoked = {sid: exp for sid, exp in self._revoked.items() if exp > now}
        self._revoked[session_id] = int(value.split(".")[1])
        self._save_revocations()
        return session_id


class LoginLimiter:
    """Sliding-window limit on failed sign-ins per client address.

    Only failures count, so normal use is never throttled. IPv6 clients are
    grouped by /64, since one host usually controls a whole /64.
    """

    def __init__(
        self,
        *,
        max_failures: int = 10,
        window: float = 300.0,
        max_tracked: int = 4096,
        now: Callable[[], float] = time.monotonic,
    ):
        self.max_failures = max_failures
        self.window = window
        self.max_tracked = max_tracked
        self._now = now
        self._failures: OrderedDict[str, deque[float]] = OrderedDict()

    @staticmethod
    def _key(client: str) -> str:
        address = _parse_ip(client)
        if isinstance(address, ipaddress.IPv6Address):
            return str(ipaddress.ip_network((address, 64), strict=False))
        return str(address) if address is not None else client

    def retry_after(self, client: str) -> int:
        """Seconds until ``client`` may try again (0 means allowed now)."""
        key = self._key(client)
        failures = self._failures.get(key)
        if failures is None:
            return 0
        cutoff = self._now() - self.window
        while failures and failures[0] <= cutoff:
            failures.popleft()
        if not failures:
            del self._failures[key]
            return 0
        if len(failures) < self.max_failures:
            return 0
        return max(1, int(failures[0] + self.window - self._now()) + 1)

    def record_failure(self, client: str) -> None:
        key = self._key(client)
        failures = self._failures.setdefault(key, deque())
        failures.append(self._now())
        self._failures.move_to_end(key)
        while len(self._failures) > self.max_tracked:
            self._failures.popitem(last=False)

    def reset(self, client: str) -> None:
        self._failures.pop(self._key(client), None)


def _parse_ip(value: str | None) -> _IPAddress | None:
    if not value:
        return None
    try:
        address = ipaddress.ip_address(value.strip().split("%", 1)[0])
    except ValueError:
        return None
    mapped = getattr(address, "ipv4_mapped", None)
    return mapped if mapped is not None else address


class TrustedProxies:
    """The set of direct peers whose ``X-Forwarded-*`` headers are believed."""

    def __init__(self, spec: str | Iterable[str] | None = None):
        if spec is None:
            entries: list[str] = []
        elif isinstance(spec, str):
            entries = spec.split(",")
        else:
            entries = list(spec)
        self.networks = []
        for entry in (e.strip() for e in entries):
            if not entry:
                continue
            try:
                self.networks.append(ipaddress.ip_network(entry, strict=False))
            except ValueError:
                raise ValueError(
                    f"Invalid trusted proxy {entry!r}: expected an IP address or CIDR range."
                ) from None

    def __bool__(self) -> bool:
        return bool(self.networks)

    def __contains__(self, value: object) -> bool:
        address = _parse_ip(value) if isinstance(value, str) else None
        if address is None:
            return False
        return any(address in network for network in self.networks)


def client_ip(peer: str | None, forwarded_for: Iterable[str], trusted: TrustedProxies) -> str:
    """Return the real client address.

    ``X-Forwarded-For`` is used only when the direct peer is trusted. The chain
    is walked from the right, skipping trusted proxies, so entries a client
    prepended itself are ignored.
    """
    peer = peer or "unknown"
    if peer not in trusted:
        return peer
    chain = [part.strip() for header in forwarded_for for part in header.split(",")]
    client = peer
    for hop in reversed(chain):
        address = _parse_ip(hop)
        if address is None:
            break
        client = str(address)
        if client not in trusted:
            break
    return client


def rate_limit_keys(
    peer: str | None, forwarded_for: Iterable[str], trusted: TrustedProxies
) -> tuple[str, str | None]:
    """Return ``(client_key, peer_key)`` for failed-sign-in limiting.

    Behind a proxy that is not configured as trusted, every client arrives from
    one address, so limiting by peer would let one client lock out all others.
    The nearest ``X-Forwarded-For`` hop is written by that proxy and separates
    them. A directly connected client could forge it, so such requests also
    count against ``peer_key``, a higher ceiling on the connection's address.
    """
    if peer in trusted:
        return client_ip(peer, forwarded_for, trusted), None
    peer = peer or "unknown"
    chain = [part.strip() for header in forwarded_for for part in header.split(",")]
    nearest = _parse_ip(chain[-1]) if chain else None
    if nearest is None:
        return peer, None
    return str(nearest), peer


def same_origin(origin: str | None, host: str | None, scheme: str | None = None) -> bool:
    """True if the ``Origin`` header names ``host`` (and ``scheme``, when known)."""
    if not origin or not host:
        return False
    try:
        parsed_origin = urlsplit(origin)
        parsed_host = urlsplit(f"//{host}")
        default = _DEFAULT_PORTS.get(parsed_origin.scheme)
        if default is None or not parsed_origin.hostname or parsed_origin.path:
            return False
        origin_port = parsed_origin.port or default
        host_port = parsed_host.port or default
    except ValueError:
        return False
    if scheme and parsed_origin.scheme != scheme:
        return False
    return parsed_origin.hostname == parsed_host.hostname and origin_port == host_port
