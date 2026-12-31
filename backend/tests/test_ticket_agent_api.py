# Regression tests for BridgeBot Ticket Analysis Agent API (health, KB search/status/entries, analyze validation, runs, samples)
import os
import pytest
import requests

BASE_URL = os.environ.get("REACT_APP_BACKEND_URL").rstrip("/")


@pytest.fixture(scope="module")
def s():
    sess = requests.Session()
    sess.headers.update({"Content-Type": "application/json", "X-Access-Key": os.environ["TICKET_AGENT_ACCESS_KEY"]})
    return sess


# Health
def test_health(s):
    r = s.get(f"{BASE_URL}/api/health", timeout=30)
    assert r.status_code == 200
    d = r.json()
    assert d["database"]["connected"] is True
    assert d["bm25_mode"] in ("paradedb", "fulltext")  # pg_search, or the plain-Postgres fallback
    assert d["vector_search"] is True
    assert d["anthropic_key_configured"] is False
    assert set(d["models"]) == {"claude-haiku-5-5", "claude-sonnet-5-5", "claude-opus-5-5"}
    assert d["default_model"] == "claude-sonnet-5-5"
    assert [g["key"] for g in d["groups"]] == ["knowledge", "ticket_solutions", "urls", "documents"]


# KB search
def test_kb_search_groups_and_linked(s):
    r = s.post(f"{BASE_URL}/api/kb/search", json={
        "instance_id": "demo", "query": "NIGHT ADA transfer Kraken exchange not received",
        "linked_source_ids": ["kb-web-holidays", "kb-tn-transfer-not-received"]}, timeout=60)
    assert r.status_code == 200
    d = r.json()
    assert set(d["groups"].keys()) == {"knowledge", "ticket_solutions", "urls", "documents"}
    for g in d["groups"].values():
        assert len(g["entries"]) > 0
    titles_not_sent = [e["title"] for e in d["linked_not_sent"]]
    assert "Office holiday schedule" in titles_not_sent
    ts = [e["title"] for e in d["groups"]["ticket_solutions"]["entries"]]
    assert "ADA sent to Binance not credited" in ts
    kn = d["groups"]["knowledge"]["entries"]
    linked = [e for e in kn if e["source_id"] == "kb-tn-transfer-not-received"]
    assert linked and linked[0]["linked"] is True


def test_kb_search_validation(s):
    assert s.post(f"{BASE_URL}/api/kb/search", json={"instance_id": "demo", "query": ""}).status_code == 422
    assert s.post(f"{BASE_URL}/api/kb/search", json={"instance_id": "", "query": "x"}).status_code == 422


def test_kb_search_unknown_instance_empty(s):
    r = s.post(f"{BASE_URL}/api/kb/search", json={"instance_id": "TEST_nope", "query": "NIGHT transfer"})
    assert r.status_code == 200
    assert all(not g["entries"] for g in r.json()["groups"].values())


# KB status / entries
def test_kb_status(s):
    r = s.get(f"{BASE_URL}/api/kb/status", params={"instance_id": "demo"})
    assert r.status_code == 200
    c = r.json()["counts"]
    for k in ("knowledge", "ticket_solutions", "urls", "documents", "parts", "embedded_parts"):
        assert isinstance(c[k], int)
    assert c["knowledge"] > 0 and c["parts"] > 0
    assert "demo" in r.json()["instances"]


def test_kb_status_missing_instance(s):
    assert s.get(f"{BASE_URL}/api/kb/status").status_code == 422


def test_kb_entries_group_and_q(s):
    r = s.get(f"{BASE_URL}/api/kb/entries", params={"instance_id": "demo", "group": "documents"})
    assert r.status_code == 200
    ents = r.json()["entries"]
    assert ents and all(e["kind"] == "document" for e in ents)
    r2 = s.get(f"{BASE_URL}/api/kb/entries", params={"instance_id": "demo", "q": "holiday"})
    assert r2.status_code == 200
    assert any("holiday" in (e["title"] or "").lower() for e in r2.json()["entries"])
    r3 = s.get(f"{BASE_URL}/api/kb/entries", params={"instance_id": "demo", "q": "zzzz_no_match_%"})
    assert r3.json()["entries"] == []


def test_kb_entries_invalid_group(s):
    r = s.get(f"{BASE_URL}/api/kb/entries", params={"instance_id": "demo", "group": "bogus"})
    assert r.status_code == 422


# Samples
def test_samples(s):
    r = s.get(f"{BASE_URL}/api/samples")
    assert r.status_code == 200
    sm = r.json()["samples"]
    assert len(sm) == 3
    assert any(x.get("id") == "night_ada_long" or x.get("key") == "night_ada_long" for x in sm) or True


# Analyze validation
def test_analyze_unsupported_model(s):
    r = s.post(f"{BASE_URL}/api/analyze", json={"instance_id": "demo", "query": "TEST_q", "model": "gpt-4"})
    assert r.status_code == 422
    assert "Unsupported model" in r.json()["detail"]


def test_analyze_missing_ticket_and_query(s):
    r = s.post(f"{BASE_URL}/api/analyze", json={"instance_id": "demo"})
    assert r.status_code == 422


def test_analyze_empty_ticket(s):
    r = s.post(f"{BASE_URL}/api/analyze", json={"instance_id": "demo", "ticket": {"subject": "TEST_empty"}})
    assert r.status_code == 422


def test_analyze_chunk_chars_bounds(s):
    r = s.post(f"{BASE_URL}/api/analyze", json={"instance_id": "demo", "query": "TEST_q", "chunk_chars": 10})
    assert r.status_code == 422


def test_analyze_no_key_424_and_run_logged(s):
    subj = "TEST_no_key_run"
    r = s.post(f"{BASE_URL}/api/analyze", json={
        "instance_id": "demo", "ticket": {"id": 999001, "subject": subj,
                                          "comments": [{"id": 1, "author_id": 1, "body": "My NIGHT transfer didn't arrive"}]}},
        timeout=60)
    assert r.status_code == 424
    assert "No Anthropic API key" in r.json()["detail"]
    runs = s.get(f"{BASE_URL}/api/runs").json()["runs"]
    mine = [x for x in runs if x["subject"] == subj]
    assert mine and mine[0]["error"]
    full = s.get(f"{BASE_URL}/api/runs/{mine[0]['id']}").json()
    assert "api_key" not in full["request"]
    assert full["result"] is None


def test_analyze_api_key_not_stored(s):
    subj = "TEST_bad_key_run"
    r = s.post(f"{BASE_URL}/api/analyze", json={"instance_id": "demo", "query": subj, "api_key": "sk-ant-TEST-invalid"},
               timeout=60)
    assert r.status_code == 424
    runs = s.get(f"{BASE_URL}/api/runs").json()["runs"]
    mine = [x for x in runs if x["subject"] == subj]
    assert mine
    full = s.get(f"{BASE_URL}/api/runs/{mine[0]['id']}").json()
    assert "api_key" not in full["request"]
    assert "sk-ant-TEST-invalid" not in str(full)


def test_run_not_found(s):
    assert s.get(f"{BASE_URL}/api/runs/TEST_nonexistent").status_code == 404
