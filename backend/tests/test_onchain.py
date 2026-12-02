"""Offline checks for the GridScan on-chain lookups (no network, no database, stand-in model answers)."""
import asyncio
import json

import httpx

from ticket_agent import AgentConfig, TicketAnalysisAgent
from ticket_agent import llm as llm_mod
from ticket_agent import onchain
from ticket_agent.thread import normalize_comments

ADDR = "addr1q8w9krzpnttrpm5atqfqf6j2wuchnurqexg2atvhh3mrtyehtv6dk3uy8m8rldzx024u40rupq7l8gfctrrdqxj6e3lqy3u3x6"
ADDR2 = "addr1qx2fxv2umyhttkxyxp8x0dlpdt3k6cwng5pxj3jhsydzer3n0d3vllmyqwsx5wktcd8cc3sq835lu7drv2xwl2wywfgse35a3x"
ADDR3 = "addr1vx2fxv2umyhttkxyxp8x0dlpdt3k6cwng5pxj3jhsydzers66hrl8"
TEST_ADDR = ("addr_test1qz2fxv2umyhttkxyxp8x0dlpdt3k6cwng5pxj3jhsydzer3n0d3vllmyqwsx5wktcd8cc3sq835lu7drv2xwl2wy"
             "wfgs68faae")
REPORT = "ADA balance: 3.53 ADA, 3 UTxOs. NIGHT received in tx ab02a656...: 46,832,755,610."


def test_only_valid_mainnet_customer_addresses_are_checked():
    comments = normalize_comments({"requester_id": 1, "comments": [
        {"id": 1, "author_id": 1, "body": f"mine: {ADDR} and old {ADDR[:-4]} and test {TEST_ADDR}"},
        {"id": 2, "author_id": 2, "role": "agent", "body": f"send to our address {ADDR3}"},
        {"id": 3, "author_id": 1, "body": f"again {ADDR}, and {ADDR2}, and {ADDR3}"}]})
    assert onchain.addresses_to_check(comments) == [ADDR, ADDR2]  # MAX_ADDRESSES = 2, first seen first


def test_lookup_sends_one_fresh_question_and_keeps_the_report():
    seen = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(json.loads(request.content))
        return httpx.Response(200, json={"reply": REPORT, "session_id": "s", "tokens_used": {"input": 5},
                                         "tool_calls": [{"endpoint": "GET /api/addresses/x", "status_code": 200,
                                                         "success": True, "duration_ms": 4, "arguments": {}}]})

    async def run():
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            return await onchain.lookup("http://gridscan", ADDR, client)
    result = asyncio.run(run())
    assert result["ok"] and result["reply"] == REPORT and result["error"] is None
    assert result["api_calls"] == [{"endpoint": "GET /api/addresses/x", "status_code": 200, "success": True,
                                    "duration_ms": 4}]
    assert ADDR in seen[0]["message"] and "received NIGHT" in seen[0]["message"]
    assert seen[0]["session_id"].startswith("ticket-agent-")


def test_lookup_failure_is_reported_not_raised():
    async def run(status):
        transport = httpx.MockTransport(lambda r: httpx.Response(status, json={"detail": "x"}))
        async with httpx.AsyncClient(transport=transport) as client:
            return await onchain.lookup("http://gridscan", ADDR, client)
    failed = asyncio.run(run(500))
    assert not failed["ok"] and failed["error"] == "GridScan agent returned HTTP 500"
    assert "Lookup failed: GridScan agent returned HTTP 500." in onchain.summary_section([failed])
    assert onchain.draft_context([failed])[0]["lookup_failed"] == "GridScan agent returned HTTP 500"


def test_lookups_off_without_url():
    assert asyncio.run(onchain.lookups("", [ADDR])) == []


UNDERSTANDING = {"customer_requests": [], "resolved_issues": [],
                 "current_issue": {"text": "NIGHT not received", "refs": ["c1"], "has_open_issue": True},
                 "unverified": [], "key_facts": [], "provided_by_customer": [], "corrections": [],
                 "conflicts": [], "kb_search_query": "NIGHT not received"}


def test_report_is_appended_to_summary_and_given_to_the_draft(monkeypatch):
    draft_users, summary_users = [], []

    async def fake(self, model, system, user, schema=None):
        if schema and "current_issue" in json.dumps(schema):
            return {"text": "", "data": UNDERSTANDING, "usage": {"input_tokens": 1, "output_tokens": 1}}
        if schema:
            draft_users.append(json.loads(user))
            return {"text": "", "data": {"status": "supported", "draft": "Chain shows NIGHT received.",
                                         "reason": "r"}, "usage": {"input_tokens": 1, "output_tokens": 1}}
        summary_users.append(json.loads(user))
        return {"text": "Model summary.", "data": None, "usage": {"input_tokens": 1, "output_tokens": 1}}
    monkeypatch.setattr(llm_mod.Claude, "complete", fake)

    asked = []

    async def fake_lookup(url, address, client):
        asked.append((url, address))
        return {"address": address, "ok": True, "reply": REPORT, "error": None, "api_calls": [],
                "checked_at": "2026-12-02 09:00 UTC", "ms": 1}
    monkeypatch.setattr(onchain, "lookup", fake_lookup)

    agent = TicketAnalysisAgent(AgentConfig(database_url="postgresql://x:y@127.0.0.1:1/none",
                                            anthropic_api_key="sk-test", gridscan_agent_url="http://gridscan"))
    evidence = {g: {"context": "kb", "entries": [{"source_id": "s"}], "candidates": 1, "ranked": []}
                for g in ("knowledge", "ticket_solutions", "urls", "documents")} | {"linked_not_sent": []}

    async def draft_evidence(*a, **k):
        return evidence

    async def warnings(*a, **k):
        return []
    agent.kb.draft_evidence, agent.warnings = draft_evidence, warnings
    request = {"instance_id": "demo", "dry_run": True, "ticket": {"requester_id": 1, "comments": [
        {"id": 1, "author_id": 1, "body": f"My NIGHT never arrived at {ADDR}"}]}}
    result = asyncio.run(agent.analyze(request))

    assert asked == [("http://gridscan", ADDR)]
    assert result["summary"] == ("Model summary.\n\nOn-chain check (GridScan agent, live at 2026-12-02 09:00 UTC) "
                                 f"for {ADDR}:\n{REPORT}")
    assert draft_users[0]["onchain_checks"] == [{"address": ADDR, "checked_at": "2026-12-02 09:00 UTC",
                                                 "report": REPORT}]
    assert summary_users[0]["onchain_checks"] == draft_users[0]["onchain_checks"]  # summary sees it too
    assert result["onchain"] == [{"address": ADDR, "ok": True, "checked_at": "2026-12-02 09:00 UTC", "error": None}]
    assert result["debug"]["onchain_lookups"][0]["reply"] == REPORT


def test_block_times_are_converted_in_code():
    reply = "1. block_time=1787597825 | +46 NIGHT\n2. block_time: `1755805473`\nheight 12345678901234 stays"
    assert onchain.with_dates(reply) == ("1. 2026-08-24 18:57 UTC | +46 NIGHT\n2. 2025-08-21 19:44 UTC\n"
                                         "height 12345678901234 stays")
