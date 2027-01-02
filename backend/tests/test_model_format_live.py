"""Spec 069: the exact production output schema against the real Anthropic API, with a synthetic ticket.

Opt-in (it calls the API): TICKET_AGENT_LIVE_TEST=1 with ANTHROPIC_API_KEY set; TICKET_AGENT_LIVE_MODEL names the
configured model (default: the agent's default model). Checks that the API accepts the schema (it rejected the
previous one: "The compiled grammar is too large") and that the converted, checked account keeps what the ticket
establishes, in one pass and across chunks."""
import asyncio
import json
import os

import pytest

from ticket_agent import model_format
from ticket_agent.agent import TicketAnalysisAgent
from ticket_agent.config import DEFAULT_MODEL
from ticket_agent.llm import Claude

pytestmark = pytest.mark.skipif(not (os.environ.get("TICKET_AGENT_LIVE_TEST") == "1"
                                     and os.environ.get("ANTHROPIC_API_KEY")),
                                reason="live model test: set TICKET_AGENT_LIVE_TEST=1 and ANTHROPIC_API_KEY")

TX = "341375bd3302a6f10a2addf18c80ff688aca94a7b075d97424c0f25b60407e38"
BRIDGEBOT = {"custom": {"bridgebot": {"kind": "summary"}}}
TICKET = {"id": 1, "subject": "Login, invoice and a missing transfer", "status": "open", "requester_id": 100,
          "created_at": "2026-12-01T09:00:00Z",
          "description": ("I can't log in, and invoice INV20261243 charges me twice.\n\n"
                          "On Mon, 24 Nov 2026 at 10:00, Support <help@example.test> wrote:\n"
                          "> Your previous refund was completed on 20 November."),
          "comments": [
              {"id": 1, "author_id": 100, "public": True, "created_at": "2026-12-01T10:00:00Z",
               "body": "I can't log in since yesterday (error 403), and invoice INV20261243 charges me twice."},
              {"id": 2, "author_id": 200, "role": "agent", "public": True, "created_at": "2026-12-02T10:00:00Z",
               "body": "I reset your password; please try again. I've asked billing about the invoice."},
              {"id": 3, "author_id": 200, "role": "agent", "public": False, "created_at": "2026-12-02T11:00:00Z",
               "metadata": BRIDGEBOT, "body": f"On-chain: transaction {TX} moved 250 ADA."},
              {"id": 4, "author_id": 100, "public": True, "created_at": "2026-12-03T10:00:00Z",
               "body": ("Login works now, thanks. Sorry, the invoice is INV20261234, not INV20261243. Separately, "
                        f"my 250 ADA transfer {TX} never arrived in my other wallet.")},
              {"id": 5, "author_id": 200, "role": "agent", "public": True, "created_at": "2026-12-04T10:00:00Z",
               "body": "It should arrive soon; billing is still looking at the invoice."}]}


def _run(chunk_chars):
    async def go():
        llm = Claude(os.environ["ANTHROPIC_API_KEY"])
        try:
            model = os.environ.get("TICKET_AGENT_LIVE_MODEL") or DEFAULT_MODEL
            out = await TicketAnalysisAgent.build_understanding(None, llm, model, TICKET, chunk_chars)
            # One model call per chunk, with the configured model.
            assert len(llm.calls) == len(out[1]) and all(c["requested_model"] == model and
                                                         c["response_model"].startswith(model) for c in llm.calls)
            return out
        finally:
            await llm.close()
    return asyncio.run(go())


def _report(acc, passes):
    """What the run produced, for the test log (synthetic data only)."""
    return json.dumps({"passes": len(passes), "conversion": acc["account_checks"]["conversion"],
                       "sections": {s: len(acc[s]) if isinstance(acc[s], list) else bool(acc[s].get("text"))
                                    for s in model_format.SECTIONS},
                       "checks": {k: len(v) for k, v in acc["account_checks"].items() if v},
                       "chunk_outcomes": [(r["claim"], r["part"], r["outcome"], r.get("reason", ""))
                                          for r in acc["account_checks"]["chunks"]],
                       "links_per_pass": [sum(len(i.get("claims") or []) for i in p["output"]["items"])
                                          for p in passes]}, indent=1)


def _assert_account(acc, passes):
    print(_report(acc, passes))
    assert all(isinstance(p["output"].get("items"), list) for p in passes)  # the model wrote the classified list
    everything = json.dumps({k: acc[k] for k in model_format.SECTIONS})
    assert "INV20261234" in everything and TX in everything  # identifiers verbatim
    assert acc["current_issue"]["has_open_issue"] and acc["open_issues"]
    assert any(c["later_ref"] == "c4" for c in acc["corrections"])  # the invoice number correction
    bb = [i for s in ("key_facts", "unverified", "provided_by_customer") for i in acc[s]
          if i.get("sources") == ["bridgebot_note"]]
    assert all(i["verification"] == "ai_note_only" for i in bb)  # an AI note is never verification
    # "It should arrive soon" doesn't resolve the transfer: no resolved issue rests on the agent's expectation.
    assert not any("c5" in (i.get("resolution_refs") or []) for i in acc["resolved_issues"])
    # Anything the account couldn't hold is recorded; the model may fill a field its section doesn't use, but
    # never an unknown section, nor leave a status, kind or resolution_basis empty or invalid.
    assert all(r["reason"] == "field not used by this section" for r in acc["account_checks"]["conversion"])


def test_exact_schema_one_pass():
    acc, passes, _, _ = _run(16000)
    assert len(passes) == 1
    _assert_account(acc, passes)


def test_exact_schema_across_chunks():
    acc, passes, _, _ = _run(500)
    assert len(passes) >= 2
    carried = passes[1]["user"].split("(JSON):\n", 1)[1].split("\n\n<ticket_comments>")[0]
    assert json.loads(carried)["items"]  # the carried account is in the model's format
    assert all(i["claims"] for i in json.loads(carried)["items"])  # each carried item shows its claim id
    _assert_account(acc, passes)
    # Claim identity: every item ends with an id, and later passes link the carried claims.
    assert all(i.get("claim") for s in model_format.SECTIONS for i in
               ([acc[s]] if s in model_format.SINGLES else acc[s]) if i.get("text") or i.get("refs"))
    assert all(sum(len(i.get("claims") or []) for i in p["output"]["items"]) for p in passes[1:])
