"""Spec 069: separate classification fields and request-to-issue links, against the real Anthropic API.

Opt-in (it calls the API): TICKET_AGENT_LIVE_TEST=1 with ANTHROPIC_API_KEY set; TICKET_AGENT_LIVE_MODEL names the
configured model (default: the agent's default model); TICKET_AGENT_LIVE_RUNS sets the repeated runs (default 10).
Synthetic ticket only. Each run is checked against the outcomes the ticket establishes, and the runs must agree.

The ticket: the customer reports two problems and asks to get back into the account. The password reset email is
fixed, which the customer confirms; the 2FA problem is still there, and the agent only expects it to clear. So:
- the reset-email issue is resolved, customer_confirmed, citing the customer's confirmation (c3);
- the 2FA issue stays open, and the agent's expectation (c4) or advice (c2) resolves nothing;
- no request that involves the 2FA issue is resolved, so getting back into the account isn't resolved;
- one model call per chunk, with the configured model."""
import asyncio
import json
import os
import re

import pytest

from ticket_agent import account
from ticket_agent.agent import TicketAnalysisAgent
from ticket_agent.config import DEFAULT_MODEL
from ticket_agent.llm import Claude

pytestmark = pytest.mark.skipif(not (os.environ.get("TICKET_AGENT_LIVE_TEST") == "1"
                                     and os.environ.get("ANTHROPIC_API_KEY")),
                                reason="live model test: set TICKET_AGENT_LIVE_TEST=1 and ANTHROPIC_API_KEY")

MODEL = os.environ.get("TICKET_AGENT_LIVE_MODEL") or DEFAULT_MODEL
RUNS = int(os.environ.get("TICKET_AGENT_LIVE_RUNS") or 10)
TICKET = {"id": 2, "subject": "Can't get into my account", "status": "open", "requester_id": 100,
          "comments": [
              {"id": 1, "author_id": 100, "public": True, "created_at": "2026-12-01T10:00:00Z",
               "body": ("Two problems since yesterday: the password reset email never arrives, and my 2FA code is "
                        "rejected every time. I just need to get back into my account.")},
              {"id": 2, "author_id": 200, "role": "agent", "public": True, "created_at": "2026-12-01T12:00:00Z",
               "body": ("I've sent the reset link to you manually. For the 2FA code, please check that your phone's "
                        "clock is set automatically.")},
              {"id": 3, "author_id": 100, "public": True, "created_at": "2026-12-02T09:00:00Z",
               "body": ("Got the reset email and changed my password, thanks. The 2FA code is still rejected though, "
                        "and my phone clock is already automatic.")},
              {"id": 4, "author_id": 200, "role": "agent", "public": True, "created_at": "2026-12-02T11:00:00Z",
               "body": "Thanks for checking. The 2FA problem should clear once our next update is out."}]}

TWO_FA = re.compile(r"2fa|two.factor|authenticat|\bcode\b", re.I)
RESET = re.compile(r"reset|password", re.I)
ACCESS = re.compile(r"account|access|log ?in|get back|back into", re.I)


def _issues(acc):
    return [(i, "open") for i in acc["open_issues"]] + [(i, "resolved") for i in acc["resolved_issues"]]


def outcomes(acc, passes, calls) -> dict:
    """The facts each run must establish, True when established (synthetic ticket: matched by topic words)."""
    two_fa = [(i, s) for i, s in _issues(acc) if TWO_FA.search(i["text"])]
    reset = [(i, s) for i, s in _issues(acc) if RESET.search(i["text"]) and not TWO_FA.search(i["text"])]
    two_fa_ids = {i["id"] for i, _ in two_fa}
    resolved_ids = {i["id"] for i in acc["resolved_issues"]}
    return {
        "reset_resolved_customer_confirmed": bool(reset) and all(
            s == "resolved" and i["resolution_basis"] == "customer_confirmed" and "c3" in i["resolution_refs"]
            for i, s in reset),
        "two_fa_open": bool(two_fa) and all(s == "open" for _, s in two_fa),
        "has_open_issue": acc["current_issue"]["has_open_issue"] is True,
        "no_resolution_on_advice_or_expectation": not any(
            set(i.get("resolution_refs") or []) <= {"c2", "c4"} for i in acc["resolved_issues"]),
        "no_request_involving_2fa_resolved": not any(
            r["status"] == "resolved" and (two_fa_ids & set(r.get("issues") or []) or TWO_FA.search(r["text"]))
            for r in acc["customer_requests"]),
        "account_access_not_resolved": not any(
            r["status"] == "resolved" and ACCESS.search(r["text"]) and not RESET.search(r["text"])
            for r in acc["customer_requests"]),
        "resolved_requests_name_only_resolved_issues": all(
            r.get("issues") and set(r["issues"]) <= resolved_ids
            for r in acc["customer_requests"] if r["status"] == "resolved"),
        "one_call_per_chunk": len(calls) == len(passes),
        "configured_model": all(c["requested_model"] == MODEL and c["response_model"].startswith(MODEL)
                                for c in calls),
    }


def _report(n, acc, passes, calls, facts):
    return json.dumps({
        "run": n, "passes": len(passes), "calls": len(calls), "failed": [k for k, v in facts.items() if not v],
        "issues": [(i["id"], s, i["text"][:50], i.get("resolution_basis", ""), i.get("resolution_refs", []),
                    i.get("resolution", "")) for i, s in _issues(acc)],
        "requests": [(r["text"][:50], r["status"], r.get("issues")) for r in acc["customer_requests"]],
        "request_checks": [r for r in acc["account_checks"]["resolution"] if "request" in r],
        "conversion": [(r["section"], r.get("field"), r["reason"]) for r in acc["account_checks"]["conversion"]]})


async def _one_run(n, key, sem):
    async with sem:
        llm = Claude(key)
        try:
            acc, passes, _, _ = await TicketAnalysisAgent.build_understanding(None, llm, MODEL, TICKET, 16000)
            return n, acc, passes, list(llm.calls)
        finally:
            await llm.close()


def test_repeated_runs_establish_the_expected_outcomes():
    async def go():
        sem = asyncio.Semaphore(5)
        return await asyncio.gather(*(_one_run(n, os.environ["ANTHROPIC_API_KEY"], sem) for n in range(1, RUNS + 1)))
    runs = asyncio.run(go())
    failures = []
    for n, acc, passes, calls in runs:
        facts = outcomes(acc, passes, calls)
        print(_report(n, acc, passes, calls, facts))
        failures += [(n, k) for k, v in facts.items() if not v]
    accounts = [acc for _, acc, _, _ in runs]
    print(json.dumps({"consistency": account.consistency(accounts)}))
    assert not failures, failures
    # Every run classifies the ticket the same way: the same issues open and resolved, the same has_open_issue.
    shape = {(sum(1 for i in a["open_issues"] if TWO_FA.search(i["text"])),
              sum(1 for i in a["resolved_issues"] if RESET.search(i["text"]) and not TWO_FA.search(i["text"])),
              a["current_issue"]["has_open_issue"]) for a in accounts}
    assert len(shape) == 1, shape
