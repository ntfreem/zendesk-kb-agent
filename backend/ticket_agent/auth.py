"""Shared access key for every /api endpoint, plus a small failed-attempt limiter."""
import hmac
import os
import time
from collections import OrderedDict, deque

from fastapi import HTTPException, Request, status

MIN_KEY_LENGTH = 32
MAX_FAILURES = 20
WINDOW_SECONDS = 300
MAX_TRACKED_CLIENTS = 10000


def validate_access_key(key: str) -> str:
    if len(key or "") < MIN_KEY_LENGTH:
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


class AccessGuard:
    def __init__(self, key: str, trusted_hops: int | None = None):
        self.key = validate_access_key(key).encode()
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

    async def __call__(self, request: Request) -> None:
        supplied = self._supplied(request)
        if supplied and hmac.compare_digest(supplied.encode(), self.key):
            return  # the valid key is never locked out by someone else's failures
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
