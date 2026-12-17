"""Knowledge retrieval through Gridscan API Agent V2 keeps the Ticket Agent's evidence rules: groups and
budgets, the ticket's own saved solution left out, saved solutions paired with their issue, linked
entries, Tech Note texts; and it never falls back to the direct database search.
Offline: python -m pytest tests/test_v2kb.py -q --noconftest"""
import asyncio
import json

import httpx
import pytest

from ticket_agent import v2kb
from ticket_agent.config import AgentConfig
from ticket_agent.v2kb import V2KnowledgeBase, V2Unavailable

WS = "ws1"
ZURL = "https://acme.zendesk.com/agent/tickets/{}"


def hit(entry, part=1, parts=1, **k):
    return {"chunk_id": f"{entry}:{part - 1}", "entry_id": entry, "title": k.pop("title", entry), "part": part,
            "parts": parts, "priority": 0, "type": "faq", "data_class": "org_faq", "content": f"text of {entry}",
            "score": 0.03, **k}


GROUPS = {
    "knowledge": [hit("faq1", title="Claiming NIGHT"), hit("tn1", type="tech_note", data_class="internal_tech_note",
                                                          title="Thaw schedule")],
    "ticket_solutions": [
        hit("sol-own", url=ZURL.format(555), data_class="customer_ticket_solution", tags=["zendesk", "zendesk-ticket-555"]),
        hit("sol-9172", url=ZURL.format(9172), data_class="customer_ticket_solution",
            tags=["zendesk", "zendesk-ticket-9172", "zendesk-reviewed-solution"], content="Ticket summary:\nchunk only")],
    "urls": [hit("web1", type="url", data_class="public_web", url="https://docs.example/night")],
    "documents": [],
}
ENTRIES = {
    "sol-9172": {"entry_id": "sol-9172", "title": "sol-9172", "type": "faq", "url": ZURL.format(9172),
                 "content": "Ticket summary:\nNIGHT missing\n\nReviewed solution:\nRedeem after the thaw."},
    "tn1": {"entry_id": "tn1", "title": "Thaw schedule", "type": "tech_note", "content": "Full tech note text"},
    "linked-away": {"entry_id": "linked-away", "title": "Linked FAQ", "type": "faq", "url": None, "tags": []},
}


@pytest.fixture
def v2(monkeypatch):
    seen = []

    def handler(request):
        body = json.loads(request.content or b"{}")
        seen.append({"path": request.url.path, "headers": dict(request.headers), "body": body})
        if state.get("down"):
            return httpx.Response(503, json={"detail": "Knowledge Base unavailable"})
        if request.url.path == "/api/evidence":
            if body.get("entry_ids"):
                return httpx.Response(200, json={"groups": {"knowledge": [hit("linked-away", title="Linked FAQ")]}, "errors": {}})
            return httpx.Response(200, json={"groups": GROUPS, "errors": {}, "knowledge_available": True})
        if request.url.path == "/api/evidence/entries":
            return httpx.Response(200, json={"entries": [ENTRIES[e] for e in body["entry_ids"] if e in ENTRIES]})
        return httpx.Response(404)

    real = httpx.AsyncClient
    monkeypatch.setattr(v2kb.httpx, "AsyncClient", lambda **k: real(transport=httpx.MockTransport(handler)))
    state = {"seen": seen}
    kb = V2KnowledgeBase(AgentConfig(database_url="postgresql://unused", gridscan_agent_url="http://agent",
                                     gridscan_agent_token="zd-key", kb_backend="v2"))
    return kb, state


def run(coro):
    return asyncio.run(coro)


def test_groups_come_from_v2_with_the_ticket_agents_key_and_workspace(v2):
    kb, state = v2
    ev = run(kb.draft_evidence("night not received", WS, [], ticket_id=555))
    first = state["seen"][0]
    assert first["path"] == "/api/evidence" and first["headers"]["x-api-key"] == "zd-key"
    assert first["headers"]["x-workspace-id"] == WS
    assert first["body"]["groups"] == ["knowledge", "ticket_solutions", "urls", "documents"]
    assert [e["source_id"] for e in ev["knowledge"]["entries"]] == ["faq1", "tn1"]
    assert "[Tech Note: Thaw schedule]" in ev["knowledge"]["context"]
    assert "[Web page https://docs.example/night: web1]" in ev["urls"]["context"]
    assert ev["retrieval"] == {"backend": "gridscan_agent_v2", "error": None}


def test_the_tickets_own_solution_is_left_out_and_saved_solutions_are_paired(v2):
    kb, _ = v2
    ev = run(kb.draft_evidence("night not received", WS, [], ticket_id=555))
    assert ev["own_ticket_left_out"] == ["sol-own"]
    assert [e["source_id"] for e in ev["ticket_solutions"]["entries"]] == ["sol-9172"]
    ctx = ev["ticket_solutions"]["context"]
    assert "[Saved solution from a Zendesk ticket: sol-9172" in ctx and "Reviewed solution:\nRedeem after the thaw." in ctx
    assert "ticket #" not in ctx                    # the label no longer names the ticket


def test_cleaned_entries_are_ticket_solutions_and_the_own_one_is_left_out_by_id(v2):
    from ticket_agent.kb import SOLUTION_TAG, kb_kind, is_own_entry
    clean = hit("sol-clean", data_class="customer_ticket_solution", tags=["zendesk", SOLUTION_TAG])
    assert kb_kind(clean) == "ticket_solution"
    row = {"source_id": "sol-clean", "tags": clean["tags"]}
    assert is_own_entry(row, None, {"sol-clean"}) and not is_own_entry(row, "555", set())
    kb, _ = v2
    GROUPS["ticket_solutions"].append(clean)
    try:
        ev = run(kb.draft_evidence("night not received", WS, [], ticket_id=777, own_ids=["sol-clean"]))
    finally:
        GROUPS["ticket_solutions"].remove(clean)
    assert ev["own_ticket_left_out"] == ["sol-clean"]
    assert "sol-clean" not in [e["source_id"] for e in ev["ticket_solutions"]["entries"]]


def test_linked_entries_get_extra_parts(v2):
    kb, state = v2
    ev = run(kb.draft_evidence("night", WS, ["linked-away", "faq1"]))
    assert any(s["body"].get("entry_ids") == ["faq1", "linked-away"] for s in state["seen"])
    know = {e["source_id"]: e for e in ev["knowledge"]["entries"]}
    assert know["linked-away"]["linked"] and know["faq1"]["linked"]
    assert ev["linked_not_sent"] == []


def test_tech_note_texts_come_from_v2(v2):
    kb, _ = v2
    assert run(kb.source_texts(WS, ["tn1"])) == {"tn1": {"id": "tn1", "title": "Thaw schedule", "content": "Full tech note text"}}


def test_v2_down_gives_no_evidence_and_says_so(v2):
    kb, state = v2
    state["down"] = True
    ev = run(kb.draft_evidence("night", WS, []))
    assert all(not ev[g]["entries"] for g in ("knowledge", "ticket_solutions", "urls", "documents"))
    assert "503" in ev["retrieval"]["error"]


@pytest.mark.parametrize("method", ["bm25_rows", "vector_rows", "group_search", "reference_scores"])
def test_the_direct_search_cannot_run(v2, method):
    kb, _ = v2
    with pytest.raises(V2Unavailable):
        run(getattr(kb, method)("q", WS))


def test_backend_switch(monkeypatch):
    monkeypatch.setenv("DATABASE_URL", "postgresql://x")
    monkeypatch.delenv("KB_RETRIEVAL_BACKEND", raising=False)
    assert AgentConfig.from_env().kb_backend == "paradedb"
    monkeypatch.setenv("KB_RETRIEVAL_BACKEND", "v2")
    assert AgentConfig.from_env().kb_backend == "v2"
    from ticket_agent.agent import TicketAnalysisAgent
    assert isinstance(TicketAnalysisAgent(AgentConfig.from_env()).kb, V2KnowledgeBase)
