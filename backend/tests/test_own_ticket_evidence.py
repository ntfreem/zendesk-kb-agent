"""A ticket's own saved solution is never evidence for that same ticket (seen live on ticket 9533, whose
solution saved that morning came back as "Past ticket #9533 ... was resolved on this basis")."""
import asyncio

from ticket_agent import AgentConfig
from ticket_agent.kb import KnowledgeBase

URL = "https://example.zendesk.com/agent/tickets/{}"


def _row(sid, ticket=None, tags=None):
    return {"id": f"{sid}-1", "source_id": sid, "title": sid, "content": f"content of {sid}", "part": 1, "parts": 1,
            "priority": 0, "type": "faq", "url": URL.format(ticket) if ticket else None, "tags": tags or [],
            "rrf": 1.0, "score": 1.0}


ROWS = {"knowledge": [_row("tech-note")],
        "ticket_solutions": [_row("self-by-url", 9533), _row("self-by-tag", tags=["zendesk-ticket-9533"]),
                             _row("other", 9304), _row("prefix", 95330)],
        "urls": [], "documents": []}


def _kb():
    kb = KnowledgeBase(AgentConfig(database_url="postgresql://x:y@127.0.0.1:1/none"))

    async def group_search(query, instance_id, group, linked, reference):
        return [dict(r) for r in ROWS[group]]

    async def pair(instance_id, ranked):
        return ranked

    async def linkable(instance_id, ids):
        return {i: {"id": i, "title": i, "type": "faq", "url": URL.format(9533) if i.startswith("self") else None,
                    "tags": [], "is_active": True} for i in ids}

    async def reference(query, instance_id):
        return (1.0, 1.0)
    kb.group_search, kb.pair_solution_evidence, kb.linkable_sources, kb.reference_scores = \
        group_search, pair, linkable, reference
    return kb


def test_own_saved_solutions_are_left_out():
    ev = asyncio.run(_kb().draft_evidence("q", "i", ["self-linked", "kept-linked"], ticket_id=9533))
    used = [e["source_id"] for e in ev["ticket_solutions"]["entries"]]
    assert used == ["other", "prefix"]  # 95330 is a different ticket
    assert "self" not in ev["ticket_solutions"]["context"] and ev["ticket_solutions"]["candidates"] == 2
    assert ev["own_ticket_left_out"] == ["self-by-tag", "self-by-url"]
    assert [e["source_id"] for e in ev["linked_not_sent"]] == ["kept-linked"]
    assert [e["source_id"] for e in ev["knowledge"]["entries"]] == ["tech-note"]


def test_without_a_ticket_id_nothing_is_left_out():
    ev = asyncio.run(_kb().draft_evidence("q", "i", [], ticket_id=None))
    assert len(ev["ticket_solutions"]["entries"]) == 4 and ev["own_ticket_left_out"] == []
    assert asyncio.run(_kb().draft_evidence("q", "i", [], ticket_id="9533"))["own_ticket_left_out"]  # str ids too
