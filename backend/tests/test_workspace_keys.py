"""Workspace keys (BridgeBot spec 066): keys issued by BridgeBot in kb_api_keys, each limited to its own workspace.

Needs DATABASE_URL (the same database as the other API tests). kb_api_keys is created here when the database
isn't BridgeBot's; the test rows are removed afterwards.
"""
import asyncio
import hashlib
import os
import secrets
import uuid
from datetime import datetime, timedelta, timezone

import asyncpg
import pytest
from fastapi.testclient import TestClient

from ticket_agent import auth
from ticket_agent.api import create_app
from ticket_agent.config import AgentConfig

WS_A, WS_B = "demo", "ws-b-key-test"
DEAD_DB = "postgresql://nobody:nothing@127.0.0.1:1/none"

# BridgeBot's table (its server.py); created only when missing.
KB_API_KEYS_DDL = """
CREATE TABLE IF NOT EXISTS kb_api_keys (
    key_id       TEXT PRIMARY KEY,
    key_sha256   TEXT NOT NULL,
    instance_ids TEXT[] NOT NULL,
    scopes       TEXT[] NOT NULL DEFAULT ARRAY['kb.read', 'kb.internal'],
    name         TEXT NOT NULL DEFAULT '',
    created_by   TEXT NOT NULL DEFAULT '',
    created_at   TIMESTAMPTZ NOT NULL DEFAULT now(),
    expires_at   TIMESTAMPTZ,
    disabled     BOOLEAN NOT NULL DEFAULT false,
    disabled_at  TIMESTAMPTZ
)"""


def _new_key() -> tuple[str, str]:
    """Same format as BridgeBot's _new_kb_key."""
    key_id = "t" + secrets.token_hex(6)
    return key_id, f"bbkb_{key_id}_{secrets.token_urlsafe(32)}"


def _run(coro):
    return asyncio.run(coro)


async def _db(sql: str, *args):
    conn = await asyncpg.connect(os.environ["DATABASE_URL"])
    try:
        return await conn.execute(sql, *args)
    finally:
        await conn.close()


@pytest.fixture(scope="module")
def keys():
    """Raw keys by name; their rows are deleted at the end."""
    now = datetime.now(timezone.utc)
    specs = {
        "a": ([WS_A], ["ticket.analyze"], None, False),
        "b": ([WS_B], ["ticket.analyze"], None, False),
        "disabled": ([WS_A], ["ticket.analyze"], None, True),
        "expired": ([WS_A], ["ticket.analyze"], now - timedelta(minutes=1), False),
        "kb_only": ([WS_A], ["kb.read", "kb.internal"], None, False),
        "revoke_me": ([WS_A], ["ticket.analyze"], None, False),
    }
    out, ids = {}, []

    async def setup():
        conn = await asyncpg.connect(os.environ["DATABASE_URL"])
        try:
            await conn.execute(KB_API_KEYS_DDL)
            for name, (instances, scopes, expires, disabled) in specs.items():
                key_id, raw = _new_key()
                await conn.execute(
                    "INSERT INTO kb_api_keys (key_id, key_sha256, instance_ids, scopes, name, expires_at, disabled) "
                    "VALUES ($1, $2, $3, $4, $5, $6, $7)",
                    key_id, hashlib.sha256(raw.encode()).hexdigest(), instances, scopes, f"test {name}",
                    expires, disabled)
                out[name], out[f"{name}_id"] = raw, key_id
                ids.append(key_id)
        finally:
            await conn.close()
    _run(setup())
    yield out
    _run(_db("DELETE FROM kb_api_keys WHERE key_id = ANY($1::text[])", ids))


@pytest.fixture(scope="module")
def client(keys):
    with TestClient(create_app()) as c:
        yield c


@pytest.fixture(scope="module")
def runs(client):
    """One saved run per workspace (the table exists once the app has started)."""
    made = {WS_A: str(uuid.uuid4()), WS_B: str(uuid.uuid4())}

    async def setup():
        conn = await asyncpg.connect(os.environ["DATABASE_URL"])
        try:
            for ws, run_id in made.items():
                await conn.execute(
                    "INSERT INTO ticket_agent_runs (id, created_at, instance_id, subject, request) "
                    "VALUES ($1, now(), $2, 'workspace key test', '{}'::jsonb)", run_id, ws)
        finally:
            await conn.close()
    _run(setup())
    yield made
    _run(_db("DELETE FROM ticket_agent_runs WHERE id = ANY($1::text[])", list(made.values())))


def h(key: str) -> dict:
    return {"X-Access-Key": key}


def test_a_workspace_key_works_for_its_own_workspace(client, keys):
    r = client.get(f"/api/kb/status?instance_id={WS_A}", headers=h(keys["a"]))
    assert r.status_code == 200
    assert set(r.json()["instances"]) <= {WS_A}  # other workspaces are never listed
    assert client.get(f"/api/kb/entries?instance_id={WS_A}", headers=h(keys["a"])).status_code == 200
    assert client.post("/api/kb/search", headers=h(keys["a"]),
                       json={"instance_id": WS_A, "query": "transfer"}).status_code == 200
    assert client.get(f"/api/health?instance_id={WS_A}", headers=h(keys["a"])).status_code == 200
    assert client.get("/api/kb/status", headers={"Authorization": f"Bearer {keys['a']}"},
                      params={"instance_id": WS_A}).status_code == 200


@pytest.mark.parametrize("method,path,body", [
    ("get", f"/api/kb/status?instance_id={WS_B}", None),
    ("get", f"/api/kb/entries?instance_id={WS_B}", None),
    ("get", f"/api/health?instance_id={WS_B}", None),
    ("post", "/api/kb/search", {"instance_id": WS_B, "query": "transfer"}),
    ("post", "/api/analyze", {"instance_id": WS_B, "query": "transfer never arrived", "dry_run": True}),
])
def test_a_workspace_key_is_refused_for_another_workspace(client, keys, method, path, body):
    r = getattr(client, method)(path, headers=h(keys["a"]), **({"json": body} if body else {}))
    assert r.status_code == 403, r.text


@pytest.mark.parametrize("name", ["disabled", "expired", "kb_only"])
def test_disabled_expired_and_kb_only_keys_are_refused(client, keys, name):
    assert client.get(f"/api/kb/status?instance_id={WS_A}", headers=h(keys[name])).status_code == 401


def test_a_wrong_secret_for_a_real_key_id_is_refused(client, keys):
    forged = f"bbkb_{keys['a_id']}_{secrets.token_urlsafe(32)}"
    assert client.get(f"/api/kb/status?instance_id={WS_A}", headers=h(forged)).status_code == 401


def test_a_revoked_key_stops_at_once(client, keys):
    path = f"/api/kb/status?instance_id={WS_A}"
    assert client.get(path, headers=h(keys["revoke_me"])).status_code == 200
    _run(_db("UPDATE kb_api_keys SET disabled = true, disabled_at = now() WHERE key_id = $1", keys["revoke_me_id"]))
    assert client.get(path, headers=h(keys["revoke_me"])).status_code == 401


def test_each_key_sees_only_its_own_runs(client, keys, runs):
    seen_a = {r["id"] for r in client.get("/api/runs?limit=200", headers=h(keys["a"])).json()["runs"]}
    seen_b = {r["id"] for r in client.get("/api/runs?limit=200", headers=h(keys["b"])).json()["runs"]}
    assert runs[WS_A] in seen_a and runs[WS_B] not in seen_a
    assert runs[WS_B] in seen_b and runs[WS_A] not in seen_b
    assert client.get(f"/api/runs/{runs[WS_A]}", headers=h(keys["a"])).status_code == 200
    assert client.get(f"/api/runs/{runs[WS_B]}", headers=h(keys["a"])).status_code == 404


def test_the_operator_key_still_sees_every_workspace(client, runs):
    op = h(os.environ["TICKET_AGENT_ACCESS_KEY"])
    seen = {r["id"] for r in client.get("/api/runs?limit=200", headers=op).json()["runs"]}
    assert {runs[WS_A], runs[WS_B]} <= seen
    assert client.get(f"/api/kb/status?instance_id={WS_B}", headers=op).status_code == 200


def test_health_reports_workspace_keys(client, keys):
    body = client.get("/api/health", headers=h(keys["a"])).json()
    assert body["workspace_keys"] == {"readable": True, "error": None}
    assert body["operator_key_configured"] is True


def test_starts_without_an_operator_key(keys):
    config = AgentConfig(database_url=os.environ["DATABASE_URL"], access_key="", cors_origins="https://a.example")
    with TestClient(create_app(config)) as c:
        assert c.get(f"/api/kb/status?instance_id={WS_A}", headers=h(keys["a"])).status_code == 200
        assert c.get("/api/runs", headers=h("x" * 40)).status_code == 401
        assert c.get("/api/runs").status_code == 401
        assert c.get("/api/health", headers=h(keys["a"])).json()["operator_key_configured"] is False


def test_keys_that_cant_be_checked_give_503_not_access(keys):
    config = AgentConfig(database_url=DEAD_DB, access_key="k" * 40, cors_origins="https://a.example")
    with TestClient(create_app(config)) as c:
        assert c.get("/api/samples", headers=h(keys["a"])).status_code == 503
        assert c.get("/api/samples", headers=h("k" * 40)).status_code == 200  # the operator key needs no database


def test_failed_workspace_keys_count_towards_the_lockout(client):
    codes = [client.get("/api/samples", headers={**h(f"bbkb_tnone_{i}x"), "X-Forwarded-For": "203.0.113.77"}).status_code
             for i in range(auth.MAX_FAILURES + 2)]
    assert 429 in codes


def test_principal():
    p = auth.Principal(key_id="w1", instance_ids=("a",))
    assert p.allows("a") and not p.allows("b") and p.scope == ["a"]
    assert p.visible(["a", "b"]) == ["a"]
    with pytest.raises(Exception):
        p.check("b")
    op = auth.Principal(key_id="operator", operator=True)
    assert op.allows("b") and op.scope is None and op.visible(["a", "b"]) == ["a", "b"]
    assert auth.parse_key_id("bbkb_w123_secret") == "w123"
    assert auth.parse_key_id("ckb_w123_secret") is None and auth.parse_key_id("nounderscores") is None
    assert auth.validate_access_key("") == ""
