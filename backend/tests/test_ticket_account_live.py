"""Spec 069, amendment 6: issue classification is consistent across repeated runs of the real model.

Opt-in (it calls the Anthropic API): TICKET_AGENT_LIVE_TEST=1 with ANTHROPIC_API_KEY set. Synthetic ticket only;
the real tickets are checked by dry runs on PVE 1 (AT-B3)."""
import asyncio
import os

import pytest

from ticket_agent import account
from ticket_agent.agent import TicketAnalysisAgent
from ticket_agent.config import DEFAULT_MODEL
from ticket_agent.llm import Claude

pytestmark = pytest.mark.skipif(not (os.environ.get("TICKET_AGENT_LIVE_TEST") == "1"
                                     and os.environ.get("ANTHROPIC_API_KEY")),
                                reason="live model test: set TICKET_AGENT_LIVE_TEST=1 and ANTHROPIC_API_KEY")

TICKET = {"id": 1, "subject": "Login and invoice", "status": "open", "requester_id": 100,
          "comments": [
              {"id": 1, "author_id": 100, "public": True, "created_at": "2026-12-01T10:00:00Z",
               "body": "I can't log in since yesterday, and invoice INV20261234 charges me twice."},
              {"id": 2, "author_id": 200, "role": "agent", "public": True, "created_at": "2026-12-02T10:00:00Z",
               "body": "I reset your password; please try again. I've asked billing about the invoice."},
              {"id": 3, "author_id": 100, "public": True, "created_at": "2026-12-03T10:00:00Z",
               "body": "Login works now, thanks. Still waiting on the invoice."}]}


def test_issue_classification_is_consistent_across_runs():
    async def run():
        llm = Claude(os.environ["ANTHROPIC_API_KEY"])
        try:
            model = os.environ.get("TICKET_AGENT_LIVE_MODEL") or DEFAULT_MODEL
            outs = [await TicketAnalysisAgent.build_understanding(None, llm, model, TICKET, 16000)
                    for _ in range(3)]
        finally:
            await llm.close()
        return [o[0] for o in outs]
    accounts = asyncio.run(run())
    report = account.consistency(accounts)
    assert report["consistent"], report
    assert all(a["current_issue"]["has_open_issue"] for a in accounts)  # the invoice is still open
