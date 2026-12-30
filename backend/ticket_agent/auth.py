"""Access to every /api endpoint, plus a small failed-attempt limiter.

Two kinds of key are accepted:
  - workspace keys, issued by BridgeBot in its kb_api_keys table (same format and hash as bridgebot-kb-api keys,
    scope ticket.analyze). Each is limited to its own workspaces. Read on every request, so new, rotated and
    revoked keys apply at once.
  - the operator key (TICKET_AGENT_ACCESS_KEY), optional, for the test page: it sees every workspace.
"""
import hashlib
import hmac
import logging
import os
import time
from collections import OrderedDict, deque
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Awaitable, Callable, Optional

from fastapi import HTTPException, Request, status

logger = logging.getLogger("ticket_agent.auth")

MIN_KEY_LENGTH = 32
MAX_FAILURES = 20
WINDOW_SECONDS = 300
MAX_TRACKED_CLIENTS = 10000


SCOPE = "ticket.analyze"
KEY_PREFIXES = ("bbkb",)
KEY_SQL = ("SELECT key_id, key_sha256, scopes, instance_ids, expires_at, disabled "
           "FROM kb_api_keys WHERE key_id = $1")
_DUMMY_HASH = "0" * 64


@dataclass(frozen=True)
class Principal:
    """Who is calling: the operator (every workspace) or a workspace key (its workspaces only)."""
    key_id: str
    instance_ids: tuple = ()
    operator: bool = False

    def allows(self, instance_id: str) -> bool:
        return self.operator or instance_id in self.instance_ids

    def check(self, instance_id: str) -> None:
        if not self.allows(instance_id):
            raise HTTPException(status.HTTP_403_FORBIDDEN, "This key can't be used for that workspace")

    def visible(self, instance_ids: list[str]) -> list[str]:
        return list(instance_ids) if self.operator else [i for i in instance_ids if i in self.instance_ids]

    @property
    def scope(self) -> Optional[list[str]]:
        """Workspaces a listing is limited to; None for the operator (all of them)."""
        return None if self.operator else list(self.instance_ids)


def parse_key_id(raw: str) -> Optional[str]:
    parts = raw.split("_")
    return parts[1] if len(parts) >= 3 and parts[0] in KEY_PREFIXES and parts[1] else None


def hash_key(raw: str) -> str:
    return hashlib.sha256(raw.encode()).hexdigest()


class KeysUnavailable(RuntimeError):
    """The database holding workspace keys can't be reached."""


def workspace_principal(raw: str, row) -> Optional[Principal]:
    """The caller for a workspace key and its kb_api_keys row, or None when the key doesn't grant access."""
    expected = ((row["key_sha256"] if row else "") or _DUMMY_HASH).lower()
    if not hmac.compare_digest(hash_key(raw), expected) or row is None:
        return None
    if row["disabled"] or SCOPE not in (row["scopes"] or ()):
        return None
    if row["expires_at"] and row["expires_at"] <= datetime.now(timezone.utc):
        return None
    ids = tuple(i for i in (row["instance_ids"] or ()) if i)
    return Principal(key_id=row["key_id"], instance_ids=ids) if ids else None


def validate_access_key(key: str) -> str:
    """The operator key, when one is set, must be strong. Empty means workspace keys only."""
    if not key:
        return ""
    if len(key) < MIN_KEY_LENGTH:
        raise ValueError(f"TICKET_AGENT_ACCESS_KEY must be at least {MIN_KEY_LENGTH} characters "
                         "(generate one: python -c 'import secrets; print(secrets.token_urlsafe(32))')")
    return key


def parse_origins(raw: str) -> list[str]:
    origins = [o.strip().rstrip("/") for o in (raw or "").split(",") if o.strip()]
    if not origins:
        raise ValueError("CORS_ORIGINS must list the sites allowed to call the agent, e.g. https://bridgebot.example.com")
    if "*" in origins:
        raise ValueError("CORS_ORIGINS must not be '*': list your own sites only")
    return origins


def client_id(request: Request, trusted_hops: int) -> str:
    """Socket peer, or with N trusted proxies the hop the nearest proxy saw (right-most entries are trusted).

    The left part of X-Forwarded-For is client-controlled and is never used."""
    peer = request.client.host if request.client else "unknown"
    if trusted_hops <= 0:
        return peer
    hops = [h.strip() for h in request.headers.get("x-forwarded-for", "").split(",") if h.strip()]
    return hops[-trusted_hops] if len(hops) >= trusted_hops else peer


KeyLookup = Callable[[str], Awaitable[Optional[dict]]]


class AccessGuard:
    def __init__(self, key: str, trusted_hops: int | None = None, lookup: Optional[KeyLookup] = None):
        self.key = validate_access_key(key).encode()
        self.lookup = lookup  # key_id -> kb_api_keys row; raises KeysUnavailable when the database is down
        self.keys_error: Optional[str] = None  # why workspace keys can't be read, for /health
        self.trusted_hops = int(os.environ.get("TRUSTED_PROXY_HOPS") or 0) if trusted_hops is None else trusted_hops
        self.failures: OrderedDict[str, deque] = OrderedDict()

    def _record_failure(self, client: str, now: float) -> None:
        recent = self.failures.pop(client, deque())
        recent.append(now)
        self.failures[client] = recent  # most recently failing clients last
        while len(self.failures) > MAX_TRACKED_CLIENTS:
            self.failures.popitem(last=False)

    def _supplied(self, request: Request) -> str | None:
        key = request.headers.get("x-access-key")
        if key is None:
            scheme, _, value = request.headers.get("authorization", "").partition(" ")
            key = value.strip() if scheme.lower() == "bearer" else None
        return key

    async def _workspace(self, supplied: str) -> Optional[Principal]:
        key_id = parse_key_id(supplied)
        if not key_id or self.lookup is None:
            return None
        try:
            row = await self.lookup(key_id)
        except KeysUnavailable as e:
            raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, "Workspace keys can't be checked right now") from e
        return workspace_principal(supplied, row)

    async def __call__(self, request: Request) -> Principal:
        supplied = self._supplied(request)
        if supplied and self.key and hmac.compare_digest(supplied.encode(), self.key):
            return Principal(key_id="operator", operator=True)  # never locked out by someone else's failures
        if supplied and (principal := await self._workspace(supplied)):
            return principal
        client = client_id(request, self.trusted_hops)
        now = time.monotonic()
        recent = self.failures.get(client, deque())
        while recent and now - recent[0] > WINDOW_SECONDS:
            recent.popleft()
        if len(recent) >= MAX_FAILURES:
            retry = int(WINDOW_SECONDS - (now - recent[0])) + 1
            raise HTTPException(status.HTTP_429_TOO_MANY_REQUESTS, "Too many failed access attempts",
                                headers={"Retry-After": str(retry)})
        self._record_failure(client, now)
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Missing or invalid access key",
                            headers={"WWW-Authenticate": "Bearer"})
