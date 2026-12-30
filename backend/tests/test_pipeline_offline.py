"""Offline pipeline test: replaces the Anthropic call with canned outputs (no API key needed)."""
import asyncio
import json
import os

from ticket_agent import AgentConfig, TicketAnalysisAgent
from ticket_agent import llm as llm_mod
from ticket_agent.samples import SAMPLE_TICKETS

CALLS = []


async def fake_complete(self, model, system, user, schema=None):
    CALLS.append({"system": system[:60], "user_len": len(user), "schema": bool(schema)})
    if schema and "current_issue" in json.dumps(schema):
        data = {"customer_requests": [], "resolved_issues": [{"text": "NIGHT redemption succeeded", "refs": ["c103"]}],
                "current_issue": {"text": "250 ADA or NIGHT sent to Kraken not received", "refs": ["c104", "c108"],
                                  "has_open_issue": True},
                "unverified": [{"text": "Which asset was sent", "refs": ["c108"]}], "key_facts": [],
                "provided_by_customer": [{"item": "tx id", "refs": ["c106"], "verified": False}],
                "corrections": [], "conflicts": [], "kb_search_query": "transfer exchange Kraken not received NIGHT ADA"}
        return {"text": json.dumps(data), "data": data, "usage": {"input_tokens": 10, "output_tokens": 5}}
    if schema:
        bad = "CODE CHECK FAILED" not in system
        draft = ("Look up the transaction on both explorers. Please ask the customer to share the transaction ID."
                 if bad else "Look up the transaction ID the customer already supplied on both explorers.")
        data = {"status": "supported", "draft": draft, "reason": "Tech note covers it."}
        return {"text": json.dumps(data), "data": data, "usage": {"input_tokens": 10, "output_tokens": 5}}
    return {"text": "Summary text", "data": None, "usage": {"input_tokens": 10, "output_tokens": 5}}


async def main():
    agent = TicketAnalysisAgent(AgentConfig(database_url=os.environ["DATABASE_URL"]))
    await agent.initialize()
    sample = SAMPLE_TICKETS[0]
    result = await agent.analyze({"instance_id": "demo", "ticket": sample["ticket"], "api_key": "fake",
                                  "chunk_chars": sample["chunk_chars"], "linked_source_ids": sample["linked_source_ids"]})
    passes = result["debug"]["understanding_passes"]
    print("passes", len(passes), "chunked", result["debug"]["chunked"])
    assert len(passes) > 1
    assert '"current_issue"' in passes[1]["user"], "carried account must be sent to later chunks"
    print("solution", result["solution"]["status"])
    print("sources", {g: [e["title"] for e in result["sources"][g]] for g in result["sources"]})
    assert [e["source_id"] for e in result["sources"]["linked_not_sent"]] == ["kb-web-holidays"]
    check = result["debug"]["draft_prompt"]["id_check"]
    print("id_check", result["solution"]["id_check"], [x["kind"] for x in check["supplied_identifiers"]])
    assert check["retried"] and check["passed"] and "share the transaction ID" not in result["solution"]["draft"]
    print("warnings", [w["code"] for w in result["warnings"]])
    fallback = {"bm25_fallback"} if agent.kb.bm25_mode == "fulltext" else set()  # plain Postgres only
    assert {"sample_data"} | fallback <= {w["code"] for w in result["warnings"]}
    assert result["provenance"]["llm"]["stand_in"] is False
    dry = await agent.analyze({"instance_id": "demo", "ticket": sample["ticket"], "api_key": "fake", "dry_run": True})
    assert dry["saved"] is False and await agent.runs.get(dry["run_id"]) is None
    stored = await agent.runs.get(result["run_id"])
    assert "api_key" not in stored["request"]
    nokb = await agent.analyze({"instance_id": "empty-instance", "query": "anything", "api_key": "fake"})
    assert nokb["solution"]["draft"] == "Needs agent review" and not nokb["debug"]["draft_prompt"]["sent"]
    print("OK", len(CALLS), "calls")
    await agent.close()


def test_offline_pipeline(monkeypatch):
    monkeypatch.setattr(llm_mod.Claude, "complete", fake_complete)
    asyncio.run(main())


if __name__ == "__main__":
    from pathlib import Path
    from dotenv import load_dotenv
    load_dotenv(Path(__file__).resolve().parent.parent / ".env")
    llm_mod.Claude.complete = fake_complete
    asyncio.run(main())
