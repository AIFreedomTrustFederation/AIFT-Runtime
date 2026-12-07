"""In-process, deny-by-default capability credentials for trusted local services.

No HTTP interface, persistence, external credentials or implicit delegation.
Only a trusted caller may configure grants, issue or revoke credentials.
"""
from __future__ import annotations

import hashlib
import re
import secrets
import threading
import time
from dataclasses import dataclass

MAX_TTL_SECONDS = 900
MAX_ACTIVE = 1024
_IDENTIFIER = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.:/-]{0,127}", re.ASCII)
_TOKEN = re.compile(r"[A-Za-z0-9_-]{43}", re.ASCII)


def _identifier(value: str) -> str:
    if not isinstance(value, str) or not _IDENTIFIER.fullmatch(value):
        raise ValueError("invalid exact identifier")
    return value


@dataclass(frozen=True)
class Grant:
    principal: str
    audience: str
    capability: str
    resource: str

    def __post_init__(self):
        for value in (self.principal, self.audience, self.capability, self.resource):
            _identifier(value)


@dataclass(frozen=True)
class _Lease:
    grant: Grant
    expires: float


class CapabilityBroker:
    """Volatile opaque bearer leases. A grant is an exact tuple, never a wildcard.

    The embedding service is responsible for authenticating principals and
    protecting access to issue/revoke. This class is not an identity provider.
    Restart invalidates every issued lease.
    """

    def __init__(self, grants=(), *, clock=time.monotonic):
        self._grants = frozenset(grants)
        if any(not isinstance(grant, Grant) for grant in self._grants):
            raise ValueError("grants must be explicit Grant records")
        self._clock = clock
        self._leases: dict[bytes, _Lease] = {}
        self._lock = threading.Lock()

    @staticmethod
    def _digest(token: str) -> bytes | None:
        if not isinstance(token, str) or not _TOKEN.fullmatch(token):
            return None
        return hashlib.sha256(token.encode("ascii")).digest()

    def issue(self, grant: Grant, *, ttl_seconds: int = 300) -> str:
        if type(ttl_seconds) is not int or not 1 <= ttl_seconds <= MAX_TTL_SECONDS:
            raise ValueError("invalid credential lifetime")
        with self._lock:
            if not isinstance(grant, Grant) or grant not in self._grants:
                raise PermissionError("capability not granted")
            now = self._clock()
            self._leases = {key: lease for key, lease in self._leases.items()
                            if lease.expires > now}
            if len(self._leases) >= MAX_ACTIVE:
                raise RuntimeError("credential capacity reached")
            token = secrets.token_urlsafe(32)
            digest = self._digest(token)
            while digest in self._leases:
                token = secrets.token_urlsafe(32)
                digest = self._digest(token)
            self._leases[digest] = _Lease(grant, now + ttl_seconds)
            return token

    def authorize(self, token: str, expected: Grant) -> bool:
        digest = self._digest(token)
        if digest is None or not isinstance(expected, Grant):
            return False
        with self._lock:
            lease = self._leases.get(digest)
            if lease is None:
                return False
            if lease.expires <= self._clock() or lease.grant not in self._grants:
                self._leases.pop(digest, None)
                return False
            return lease.grant == expected

    def revoke(self, token: str) -> bool:
        digest = self._digest(token)
        if digest is None:
            return False
        with self._lock:
            return self._leases.pop(digest, None) is not None

    def revoke_grant(self, grant: Grant) -> int:
        """Remove a grant and every existing lease issued under it."""
        with self._lock:
            self._grants = self._grants.difference((grant,))
            keys = [key for key, lease in self._leases.items() if lease.grant == grant]
            for key in keys:
                del self._leases[key]
            return len(keys)
