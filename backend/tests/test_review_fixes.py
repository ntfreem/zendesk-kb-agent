"""Offline checks for the review fixes: comment roles, empty drafts, summary cleanup, 424 on DB outage."""
import asyncio
import json

from fastapi.testclient import TestClient

from ticket_agent import AgentConfig, TicketAnalysisAgent
from ticket_agent import llm as llm_mod
from ticket_agent.api import create_app
from ticket_agent.llm import LLMError
from ticket_agent.thread import customer_side, normalize_comments

TX = "a" * 64
DEAD_DB = "postgresql://x:y@127.0.0.1:1/none"


def test_zendesk_end_users_are_customers():
    ticket = {"requester_id": 1, "comments": [
        {"id": 1, "author_id": 1, "body": "hi"},
        {"id": 2, "author_id": 2, "role": "end-user", "body": f"CC here, tx {TX}"},
        {"id": 3, "author_id": 3, "role": "end_user", "body": "x"},
        {"id": 4, "author_id": 4, "role": "customer", "body": "x"},
        {"id": 5, "author_id": 5, "role": "admin", "body": "x"},
        {"id": 6, "author_id": 6, "role": "agent", "public": False, "body": "x"},
        {"id": 7, "author_id": 7, "body": "x"}]}
    comments = normalize_comments(ticket)
    roles = [c["role"] for c in comments]
    # Spec 068: an end-user who isn't the requester is labelled "Other end-user"; the customer-only rules still
    # read them as customer-side.
    assert roles == ["Customer", "Other end-user", "Other end-user", "Customer", "Agent", "Agent (internal note)",
                     "Agent"]
    assert [customer_side(c) for c in comments] == [True, True, True, True, False, False, False]


def _agent():
    agent = TicketAnalysisAgent(AgentConfig(database_url=DEAD_DB, anthropic_api_key="sk-test"))
    evidence = {g: {"context": "kb", "entries": [{"source_id": "s"}], "candidates": 1, "ranked": []}
                for g in ("knowledge", "ticket_solutions", "urls", "documents")} | {"linked_not_sent": []}

    async def draft_evidence(*a, **k):
        return evidence

    async def warnings(*a, **k):
        return []
    agent.kb.draft_evidence = draft_evidence
    agent.warnings = warnings
    return agent


UNDERSTANDING = {"customer_requests": [], "resolved_issues": [],
                 "current_issue": {"text": "deposit missing", "refs": ["c1"], "has_open_issue": True},
                 "unverified": [], "key_facts": [], "provided_by_customer": [], "corrections": [],
                 "conflicts": [], "kb_search_query": "deposit missing"}
REQUEST = {"instance_id": "demo", "dry_run": True, "ticket": {"requester_id": 1, "comments": [
    {"id": 1, "author_id": 1, "body": f"My deposit is missing, tx {TX}"}]}}


def test_draft_that_only_rerequests_becomes_needs_review(monkeypatch):
    async def fake(self, model, system, user, schema=None):
        if schema and "current_issue" in json.dumps(schema):
            return {"text": "", "data": UNDERSTANDING, "usage": {"input_tokens": 1, "output_tokens": 1}}
        if schema:
            data = {"status": "supported", "draft": "Please provide the transaction ID.", "reason": "r"}
            return {"text": "", "data": data, "usage": {"input_tokens": 1, "output_tokens": 1}}
        return {"text": "Summary", "data": None, "usage": {"input_tokens": 1, "output_tokens": 1}}
    monkeypatch.setattr(llm_mod.Claude, "complete", fake)
    result = asyncio.run(_agent().analyze(dict(REQUEST)))
    assert result["solution"]["status"] == "needs_agent_review"
    assert result["solution"]["draft"] == "Needs agent review"


def test_summary_is_cancelled_when_draft_fails(monkeypatch):
    state = []

    async def fake(self, model, system, user, schema=None):
        if schema and "current_issue" in json.dumps(schema):
            return {"text": "", "data": UNDERSTANDING, "usage": {"input_tokens": 1, "output_tokens": 1}}
        if schema:
            await asyncio.sleep(0.05)  # let the summary call start, as a real API round trip would
            raise LLMError("draft failed")
        try:
            await asyncio.sleep(30)
        except asyncio.CancelledError:
            state.append("summary cancelled")
            raise
    monkeypatch.setattr(llm_mod.Claude, "complete", fake)

    async def run():
        try:
            await _agent().analyze(dict(REQUEST))
        except LLMError:
            state.append("error returned")
    asyncio.run(asyncio.wait_for(run(), 10))
    assert state == ["summary cancelled", "error returned"]


def test_analyze_with_database_down_is_424():
    app = create_app(AgentConfig(database_url=DEAD_DB, access_key="k" * 40, cors_origins="https://a.example"))
    with TestClient(app) as client:
        r = client.post("/api/analyze", headers={"X-Access-Key": "k" * 40},
                        json={"instance_id": "demo", "query": "deposit missing"})
    assert r.status_code == 424
    assert r.json()["detail"].startswith("Database not connected")


def test_healthy_localhost_paradedb_has_no_warnings():
    agent = TicketAnalysisAgent(AgentConfig(database_url="postgresql://u:p@localhost:5433/postgres",
                                            anthropic_api_key="sk-test"))
    agent.kb.bm25_mode = "paradedb"
    agent.kb.vector_ready, agent.kb.iterative_scan, agent.kb.pgvector_version = True, True, "0.8.6"
    agent.kb._embedder = object()  # embedding model loaded
    assert asyncio.run(agent.warnings(None)) == []
