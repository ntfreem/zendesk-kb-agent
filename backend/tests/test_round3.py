"""Round 3 regression tests (raw Zendesk payloads, truncated JSON, real vector failures). No Anthropic key needed."""
import json
import os
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

BACKEND = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BACKEND))
os.environ.setdefault("DATABASE_URL", "postgresql://postgres@localhost:5432/bridgebot_kb")

from ticket_agent import kb as kb_mod  # noqa: E402
from ticket_agent import llm as llm_mod  # noqa: E402
from ticket_agent.api import create_app  # noqa: E402

TX = "7f3a9c2e5b81d4f06a3c9e7b2d1f8a4c6e0b3d9f7a2c5e8b1d4f6a9c3e7b0d2f5a"
CONTENT_URL = "https://acme.zendesk.com/attachments/token/SECRETTOKEN/?name=wallet.png"
RAW_ZENDESK = {
    "id": 777, "url": "https://acme.zendesk.com/api/v2/tickets/777.json", "subject": "Transfer missing",
    "status": "open", "requester_id": 9001, "description": None, "tags": ["night"], "custom_fields": [],
    "comments": [
        {"id": 1, "type": "Comment", "author_id": 9001, "public": True, "created_at": "2026-11-10T09:02:00Z",
         "body": f"My NIGHT transfer to Kraken is missing. tx {TX}", "html_body": "<p>missing</p>",
         "plain_body": "missing", "audit_id": 55, "via": {"channel": "email", "source": {}}, "metadata": {},
         "attachments": [{"id": 9988, "file_name": "wallet.png", "content_url": CONTENT_URL,
                          "content_type": "image/png", "size": 48213, "thumbnails": [], "inline": False}]},
        {"id": 2, "type": "Comment", "author_id": 501, "public": False, "created_at": "2026-11-10T10:00:00Z",
         "body": "Internal: checking", "attachments": []},
    ],
}


async def fake_complete(self, model, system, user, schema=None):
    self.calls.append({"requested_model": model, "response_model": model, "request_id": "req_fake"})
    if schema and "current_issue" in json.dumps(schema):
        data = {"customer_requests": [], "resolved_issues": [], "unverified": [], "key_facts": [],
                "current_issue": {"text": "NIGHT transfer to Kraken missing", "refs": ["c1"], "has_open_issue": True},
                "provided_by_customer": [{"item": "transaction ID", "refs": ["c1"], "verified": False}],
                "corrections": [], "conflicts": [], "kb_search_query": "NIGHT transfer exchange Kraken not received"}
        return {"text": json.dumps(data), "data": data, "usage": {"input_tokens": 1, "output_tokens": 1}}
    if schema:
        data = {"status": "supported", "draft": "Look up the transaction on both explorers.", "reason": "tech note"}
        return {"text": json.dumps(data), "data": data, "usage": {"input_tokens": 1, "output_tokens": 1}}
    return {"text": "summary", "data": None, "usage": {"input_tokens": 1, "output_tokens": 1}}


@pytest.fixture()
def client():
    with TestClient(create_app(), headers={"X-Access-Key": os.environ["TICKET_AGENT_ACCESS_KEY"]}) as c:
        yield c


@pytest.fixture()
def cleanup(client):
    ids = []
    yield ids
    import asyncpg, asyncio  # noqa: E401

    async def run():
        conn = await asyncpg.connect(os.environ["DATABASE_URL"])
        await conn.execute("DELETE FROM ticket_agent_runs WHERE id = ANY($1::text[]) OR ticket_id = '777'", ids)
        await conn.close()
    asyncio.run(run())


def test_raw_zendesk_ticket_accepted(client, cleanup, monkeypatch):
    monkeypatch.setattr(llm_mod.Claude, "complete", fake_complete)
    r = client.post("/api/analyze", json={"instance_id": "demo", "ticket": RAW_ZENDESK, "api_key": "fake",
                                          "linked_source_ids": []})
    assert r.status_code == 200, r.text
    body = r.json()
    cleanup.append(body["run_id"])
    thread = body["debug"]["thread_text"]
    assert "wallet.png (image/png, 47 KB)" in thread
    assert "SECRETTOKEN" not in json.dumps(body["debug"]["understanding_passes"])  # token URL never sent to Claude
    assert body["debug"]["comments"][1]["role"] == "Agent (internal note)"
    assert body["solution"]["status"] == "supported"


def test_raw_zendesk_ticket_passes_validation_over_http(client):
    # No valid key: must fail at Anthropic (424), not at request validation (422).
    r = client.post("/api/analyze", json={"instance_id": "demo", "ticket": RAW_ZENDESK, "dry_run": True})
    assert r.status_code == 424, r.text


def test_truncated_json_is_graceful_and_saved(client, cleanup, monkeypatch):
    async def create(**kwargs):
        return SimpleNamespace(stop_reason="max_tokens", model=kwargs["model"], id="req_trunc",
                               content=[SimpleNamespace(type="text", text='{"customer_requests": [{"text": "cut')],
                               usage=SimpleNamespace(input_tokens=10, output_tokens=16000))
    original = llm_mod.Claude.__init__

    def init(self, api_key, max_tokens=16000):
        original(self, api_key, max_tokens)
        self.client = SimpleNamespace(messages=SimpleNamespace(create=create), close=lambda: _noop())
    monkeypatch.setattr(llm_mod.Claude, "__init__", init)
    r = client.post("/api/analyze", json={"instance_id": "demo", "ticket": RAW_ZENDESK, "api_key": "fake"})
    assert r.status_code == 424, r.text
    assert "malformed JSON" in r.json()["detail"] and "output token limit" in r.json()["detail"]
    runs = client.get("/api/runs").json()["runs"]
    assert any(x["ticket_id"] == "777" and "malformed JSON" in (x["error"] or "") for x in runs)


async def _noop():
    return None


def test_vector_query_failure_is_reported(client, monkeypatch):
    # Same failure pgvector < 0.8 produces for SET hnsw.iterative_scan: an unknown setting.
    monkeypatch.setattr(kb_mod, "ITERATIVE_SCAN_SQL", "SET LOCAL hnsw.not_a_real_setting = on")
    client.post("/api/kb/search", json={"instance_id": "demo", "query": "NIGHT transfer exchange"})
    h = client.get("/api/health", params={"instance_id": "demo"}).json()
    assert h["vector_search"] is False and "not_a_real_setting" in h["vector"]["error"]
    assert "vector_failed" in [w["code"] for w in h["warnings"]]
    monkeypatch.setattr(kb_mod, "ITERATIVE_SCAN_SQL", "SET LOCAL hnsw.iterative_scan = relaxed_order")
    client.post("/api/kb/search", json={"instance_id": "demo", "query": "NIGHT transfer exchange"})
    h = client.get("/api/health", params={"instance_id": "demo"}).json()
    assert h["vector_search"] is True and "vector_failed" not in [w["code"] for w in h["warnings"]]


def test_old_pgvector_skips_iterative_scan_and_warns(client, monkeypatch):
    real_probe = kb_mod.KnowledgeBase._probe_vector

    async def probe(self, conn, has_column):
        await real_probe(self, conn, has_column)
        self.pgvector_version, self.iterative_scan = "0.7.4", False
    monkeypatch.setattr(kb_mod.KnowledgeBase, "_probe_vector", probe)
    monkeypatch.setattr(kb_mod, "ITERATIVE_SCAN_SQL", "SET LOCAL hnsw.not_a_real_setting = on")  # must not run
    client.get("/api/health")  # re-probes the database with the patched version check
    res = client.post("/api/kb/search", json={"instance_id": "demo", "query": "NIGHT transfer exchange"}).json()
    codes = [w["code"] for w in res["warnings"]]
    assert "pgvector_old" in codes and "vector_failed" not in codes


def test_cli_reads_backend_env(tmp_path):
    env = {k: v for k, v in os.environ.items() if k != "DATABASE_URL"}
    code = ("import os, sys; sys.argv=['x']; from ticket_agent import cli; cli._load_env_files(); "
            "print(bool(os.environ.get('DATABASE_URL')))")
    out = subprocess.run([sys.executable, "-c", code], cwd=tmp_path, env={**env, "PYTHONPATH": str(BACKEND)},
                         capture_output=True, text=True, timeout=60)
    assert out.stdout.strip() == "True", out.stderr


# ── access key + CORS (Round 3, point 2) ──
ENDPOINTS = [("get", "/api/health", None), ("get", "/api/runs", None), ("get", "/api/runs/x", None),
             ("get", "/api/samples", None), ("get", "/api/kb/status?instance_id=demo", None),
             ("get", "/api/kb/entries?instance_id=demo", None),
             ("post", "/api/kb/search", {"instance_id": "demo", "query": "x"}),
             ("post", "/api/analyze", {"instance_id": "demo", "query": "x"})]


def test_every_endpoint_requires_access_key():
    with TestClient(create_app()) as c:
        for method, path, body in ENDPOINTS:
            r = getattr(c, method)(path, json=body) if body else getattr(c, method)(path)
            assert r.status_code == 401, (path, r.status_code)
            r = getattr(c, method)(path, headers={"X-Access-Key": "wrong-key"}, **({"json": body} if body else {}))
            assert r.status_code == 401, path
        assert c.get("/docs").status_code == 404 and c.get("/openapi.json").status_code == 404


def test_bearer_and_header_accepted():
    key = os.environ["TICKET_AGENT_ACCESS_KEY"]
    with TestClient(create_app()) as c:
        assert c.get("/api/runs", headers={"X-Access-Key": key}).status_code == 200
        assert c.get("/api/runs", headers={"Authorization": f"Bearer {key}"}).status_code == 200
        assert c.get("/api/runs", headers={"Authorization": key}).status_code == 401


def test_failed_attempts_are_rate_limited():
    with TestClient(create_app()) as c:
        codes = [c.get("/api/runs", headers={"X-Access-Key": "bad", "X-Forwarded-For": "203.0.113.9"}).status_code
                 for _ in range(25)]
        assert codes[:20] == [401] * 20 and codes[-1] == 429
        assert c.get("/api/runs", headers={"X-Access-Key": os.environ["TICKET_AGENT_ACCESS_KEY"],
                                           "X-Forwarded-For": "198.51.100.7"}).status_code == 200


def test_cors_only_configured_origins():
    with TestClient(create_app()) as c:
        allowed = os.environ["CORS_ORIGINS"].split(",")[0]
        ok = c.options("/api/health", headers={"Origin": allowed, "Access-Control-Request-Method": "GET",
                                                "Access-Control-Request-Headers": "x-access-key"})
        assert ok.status_code == 200 and ok.headers["access-control-allow-origin"] == allowed
        bad = c.options("/api/health", headers={"Origin": "https://evil.example", "Access-Control-Request-Method": "GET"})
        assert bad.status_code == 400 and "access-control-allow-origin" not in bad.headers


def test_startup_refuses_wildcard_origins_and_weak_keys(monkeypatch):
    from ticket_agent.config import AgentConfig
    base = dict(database_url=os.environ["DATABASE_URL"], access_key="k" * 40, cors_origins="https://a.example")
    with pytest.raises(ValueError):
        create_app(AgentConfig(**{**base, "cors_origins": "*"}))
    with pytest.raises(ValueError):
        create_app(AgentConfig(**{**base, "cors_origins": ""}))
    with pytest.raises(ValueError):
        create_app(AgentConfig(**{**base, "access_key": "short"}))


def test_spoofed_forwarded_for_cannot_evade_limit():
    from ticket_agent import auth
    with TestClient(create_app()) as c:
        codes = [c.get("/api/runs", headers={"X-Access-Key": "bad", "X-Forwarded-For": f"10.9.0.{i}"}).status_code
                 for i in range(25)]
        assert codes[-1] == 429
    req = SimpleNamespace(client=SimpleNamespace(host="10.64.0.1"),
                          headers={"x-forwarded-for": "1.2.3.4, 35.0.0.9, 104.22.0.1, 34.149.0.1"})
    assert auth.client_id(req, 3) == "35.0.0.9"   # client-written left part ignored
    assert auth.client_id(req, 0) == "10.64.0.1"
    assert auth.client_id(SimpleNamespace(client=None, headers={}), 2) == "unknown"
    guard_ = auth.AccessGuard("k" * 40, trusted_hops=0)
    for i in range(auth.MAX_TRACKED_CLIENTS + 50):
        guard_._record_failure(f"c{i}", 0.0)
    assert len(guard_.failures) == auth.MAX_TRACKED_CLIENTS


@pytest.mark.parametrize("draft,flag", [
    (f"Please confirm {TX} is correct.", True), (f"Thanks, {TX} is correct.", False),
    (f"Is {TX} the right hash?", True), (f"We will look up {TX} on cardanoscan; please confirm it is correct.", True),
    (f"Please confirm {TX} on the explorer.", False), ("Please confirm the transaction ID on the explorer.", False),
])
def test_guard_reconfirm_phrasings(draft, flag):
    from ticket_agent import guard
    supplied = [{"kind": "transaction_id", "value": TX, "refs": ["c1"]}]
    assert bool(guard.violations(draft, supplied)) is flag
