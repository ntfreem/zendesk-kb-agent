# Round 2 API tests: warnings/provenance in /health and /kb/search, dry_run (no row written, including on error)
import os
import subprocess
import uuid

import pytest
import requests

BASE_URL = os.environ.get("REACT_APP_BACKEND_URL").rstrip("/")
DB = "postgresql://postgres@localhost:5432/bridgebot_kb"
CREATED_RUN_IDS: list[str] = []


@pytest.fixture(scope="module")
def s():
    sess = requests.Session()
    sess.headers.update({"Content-Type": "application/json", "X-Access-Key": os.environ["TICKET_AGENT_ACCESS_KEY"]})
    yield sess
    if CREATED_RUN_IDS:  # delete only the rows this module created, by id
        ids = ",".join(f"'{i}'" for i in CREATED_RUN_IDS)
        subprocess.run(["psql", DB, "-c", f"delete from ticket_agent_runs where id in ({ids})"], check=False)


def codes(d):
    return [w["code"] for w in d["warnings"]]


def run_ids(s):
    return {r["run_id"] if "run_id" in r else r.get("id") for r in s.get(f"{BASE_URL}/api/runs?limit=200").json()["runs"]}


# Health warnings
def test_health_demo_warnings(s):
    d = s.get(f"{BASE_URL}/api/health", params={"instance_id": "demo"}).json()
    assert {"bm25_fallback", "sample_data", "local_database", "no_env_api_key"} <= set(codes(d))
    assert "empty_kb" not in codes(d)
    assert all(w["message"] for w in d["warnings"])
    info = d["database_info"]
    assert info["host"] == "localhost" and info["database"] == "bridgebot_kb" and info["bm25_mode"] == "fulltext"


def test_health_no_instance(s):
    c = codes(s.get(f"{BASE_URL}/api/health").json())
    assert "sample_data" not in c and "empty_kb" not in c
    assert "bm25_fallback" in c


def test_health_nonexistent_instance(s):
    c = codes(s.get(f"{BASE_URL}/api/health", params={"instance_id": "nonexistent"}).json())
    assert "empty_kb" in c and "sample_data" not in c


def test_health_whitespace_instance(s):
    c = codes(s.get(f"{BASE_URL}/api/health", params={"instance_id": "   "}).json())
    assert "empty_kb" not in c


def test_kb_search_warnings_and_database(s):
    d = s.post(f"{BASE_URL}/api/kb/search", json={"instance_id": "demo", "query": "kraken not received"}).json()
    assert {"bm25_fallback", "sample_data", "local_database"} <= set(codes(d))
    assert d["database"]["host"] == "localhost" and d["database"]["database"] == "bridgebot_kb"
    d2 = s.post(f"{BASE_URL}/api/kb/search", json={"instance_id": "nothing", "query": "kraken"}).json()
    assert "empty_kb" in codes(d2)


# dry_run
def test_dry_run_error_writes_nothing(s):
    before = run_ids(s)
    r = s.post(f"{BASE_URL}/api/analyze", json={"instance_id": "demo", "query": f"TEST_dry {uuid.uuid4()}",
                                                "dry_run": True}, timeout=60)
    assert r.status_code == 424
    assert "detail" in r.json()
    after = run_ids(s)
    assert after == before


def test_dry_run_validation_error_writes_nothing(s):
    before = run_ids(s)
    r = s.post(f"{BASE_URL}/api/analyze", json={"instance_id": "demo", "query": "TEST_x", "model": "bogus",
                                                "dry_run": True})
    assert r.status_code == 422
    assert run_ids(s) == before


def test_non_dry_run_error_logs_row(s):
    q = f"TEST_nodry {uuid.uuid4()}"
    before = run_ids(s)
    r = s.post(f"{BASE_URL}/api/analyze", json={"instance_id": "demo", "query": q}, timeout=60)
    assert r.status_code == 424
    new = run_ids(s) - before
    CREATED_RUN_IDS.extend(new)
    assert len(new) == 1
    doc = s.get(f"{BASE_URL}/api/runs/{list(new)[0]}").json()
    assert doc["error"] and doc["request"]["query"] == q
    assert doc["request"].get("dry_run") is False


def test_dry_run_type_validation(s):
    r = s.post(f"{BASE_URL}/api/analyze", json={"instance_id": "demo", "query": "x", "dry_run": "maybe"})
    assert r.status_code == 422
