"""Tech Notes shown in the summary, and the missing destination-address warning (offline, stand-in models)."""
import asyncio
import json

from ticket_agent import AgentConfig, TicketAnalysisAgent, highlights, onchain, prompts
from ticket_agent import llm as llm_mod
from ticket_agent.thread import normalize_comments

ADDR = "addr1q8w9krzpnttrpm5atqfqf6j2wuchnurqexg2atvhh3mrtyehtv6dk3uy8m8rldzx024u40rupq7l8gfctrrdqxj6e3lqy3u3x6"
TEST_ADDR = ("addr_test1qz2fxv2umyhttkxyxp8x0dlpdt3k6cwng5pxj3jhsydzer3n0d3vllmyqwsx5wktcd8cc3sq835lu7drv2xwl2wy"
             "wfgs68faae")
SENT = [{"source_id": "faq1", "title": "What is a redemption?", "kind": "faq"},
        {"source_id": "tn1", "title": "NIGHT redemption — wallet shows an outstanding allocation", "kind": "tech_note"},
        {"source_id": "tn2", "title": "Lost destination address or recovery phrase", "kind": "tech_note"}]
TEXTS = {"tn1": {"title": SENT[1]["title"], "content": "Skipped thaws can be redeemed later.\n\nSteps: 1. Check."},
         "tn2": {"title": SENT[2]["title"], "content": "If the address is lost, support can't recover it."}}


def test_tech_notes_the_solution_used_are_picked_by_title():
    solution = {"status": "supported", "tech_notes_used": [
        "Tech Note: lost destination address or recovery phrase", "What is a redemption?", "Invented note",
        SENT[2]["title"]]}
    picked = highlights.pick_tech_notes(solution, SENT)
    assert picked == [{"source_id": "tn2", "title": SENT[2]["title"], "why": "used"}]  # FAQs, unknowns, repeats out
    assert highlights.pick_tech_notes({"status": "supported", "tech_notes_used": []}, SENT) == []
    assert highlights.tech_note_section(picked, TEXTS) == (
        f"**Tech Note used by the suggested solution: {SENT[2]['title']}**\n"
        "If the address is lost, support can't recover it.")


def test_needs_review_shows_no_tech_note_just_because_it_ranked_first():
    assert highlights.pick_tech_notes({"status": "needs_agent_review"}, SENT) == []
    assert highlights.pick_tech_notes({"status": "needs_agent_review", "tech_notes_matching": []}, SENT) == []


def test_needs_review_shows_only_tech_notes_the_model_says_match():
    picked = highlights.pick_tech_notes({"status": "needs_agent_review",
                                         "tech_notes_matching": [f"Tech Note: {SENT[2]['title']}", "Not sent"]}, SENT)
    assert picked == [{"source_id": "tn2", "title": SENT[2]["title"], "why": "matching"}]
    assert highlights.tech_note_section(picked, TEXTS).startswith(
        "**Tech Note that matches this ticket's issue (no full solution was suggested): Lost destination")
    assert highlights.tech_note_section(picked, {}) == ""  # text not found (e.g. deactivated): nothing shown


def test_a_part_label_names_its_tech_note():
    picked = highlights.pick_tech_notes({"status": "needs_agent_review",
                                         "tech_notes_matching": [f"{SENT[2]['title']} — part 1 of 2"]}, SENT)
    assert [p["source_id"] for p in picked] == ["tn2"]


def test_a_supported_solution_shows_only_the_tech_notes_it_used():
    picked = highlights.pick_tech_notes({"status": "supported", "tech_notes_used": [],
                                         "tech_notes_matching": [SENT[2]["title"]]}, SENT)
    assert picked == []


def _comments(*bodies, chat=None):
    comments = [{"id": i, "author_id": 1, "body": b} for i, b in enumerate(bodies, 1)]
    comments.append({"id": 99, "author_id": 2, "role": "agent", "body": f"Our example address: {ADDR}"})
    if chat:
        comments += [{"id": 50, "author_id": 1, "body": "Conversation with Jo Bloggs"},
                     {"id": 51, "author_id": -1, "body": chat}]
    return normalize_comments({"requester_id": 1, "comments": comments})


NEEDED = {"needs_destination_address": True}


def test_destination_address_warning():
    missing = highlights.destination_address(NEEDED, _comments("My redemption failed."))
    assert missing["warning"] == (
        "**⚠ Destination address needed:** the customer hasn't given a Cardano destination address in this ticket. "
        "Ask the customer for their full Cardano mainnet destination address (addr1…).")  # the agent's doesn't count
    bad = highlights.destination_address(NEEDED, _comments(f"It's {ADDR[:-5]} and {TEST_ADDR}"))
    assert bad["warning"] == (
        "**⚠ Destination address needed:** the Cardano addresses the customer gave aren't valid mainnet addresses: "
        "addr1q8w9krz…xj6e3lqy (checksum fails: the address is truncated, has extra characters or is mistyped); "
        "addr_test1qz…gs68faae (a testnet address, not mainnet). "
        "Ask the customer for their full Cardano mainnet destination address (addr1…).")
    assert bad["failed"] == [ADDR[:-5], TEST_ADDR]
    one = highlights.destination_address(NEEDED, _comments(f"It's {ADDR[:-5]}"))["warning"]
    assert "the Cardano address the customer gave isn't a valid mainnet address: addr1q8w9krz…xj6e3lqy" in one
    ok = highlights.destination_address(NEEDED, _comments(f"broken {ADDR[:-5]}, full one {ADDR}"))
    assert ok["warning"] is None and ok["valid"] == [ADDR]
    chat = highlights.destination_address(NEEDED, _comments("hi", chat=f"(10:00:00) Jo Bloggs: wallet {ADDR}"))
    assert chat["warning"] is None
    assert highlights.destination_address({"needs_destination_address": False}, _comments("hi"))["warning"] is None


UNDERSTANDING = {"customer_requests": [], "resolved_issues": [],
                 "current_issue": {"text": "Redemption failed", "refs": ["c1"], "has_open_issue": True},
                 "unverified": [], "key_facts": [], "provided_by_customer": [], "corrections": [],
                 "conflicts": [], "kb_search_query": "redemption failed", "needs_destination_address": True}


def _run(monkeypatch, draft, operator_url="", dry_run=True):
    async def fake(self, model, system, user, schema=None):
        usage = {"input_tokens": 1, "output_tokens": 1}
        if schema and "current_issue" in json.dumps(schema):
            return {"text": "", "data": UNDERSTANDING, "usage": usage}
        if schema:
            return {"text": "", "data": draft, "usage": usage}
        return {"text": "**Overview:** Redemption failed.", "data": None, "usage": usage}
    monkeypatch.setattr(llm_mod.Claude, "complete", fake)
    agent = TicketAnalysisAgent(AgentConfig(database_url="postgresql://x:y@127.0.0.1:1/none", anthropic_api_key="k",
                                            operator_url=operator_url))
    evidence = {g: {"context": "kb", "entries": [], "candidates": 0, "ranked": []}
                for g in ("knowledge", "ticket_solutions", "urls", "documents")} | {"linked_not_sent": []}
    evidence["knowledge"]["entries"] = SENT

    async def draft_evidence(*a, **k):
        return evidence

    async def warnings(*a, **k):
        return []

    async def source_texts(instance_id, ids):
        return {i: TEXTS[i] for i in ids}
    agent.kb.draft_evidence, agent.warnings, agent.kb.source_texts = draft_evidence, warnings, source_texts
    return asyncio.run(agent.analyze({"instance_id": "demo", "dry_run": dry_run, "ticket": {
        "requester_id": 1, "comments": [{"id": 1, "author_id": 1, "body": "My redemption failed."}]}}))


def test_summary_gets_the_warning_on_top_and_the_tech_note_in_full(monkeypatch):
    result = _run(monkeypatch, {"status": "supported", "draft": "Do the check.", "reason": "r",
                                "tech_notes_used": [SENT[1]["title"]]})
    summary = result["summary"]
    assert summary.startswith("**⚠ Destination address needed:** the customer hasn't given")
    assert summary.endswith(f"**Overview:** Redemption failed.\n\n**Tech Note used by the suggested solution: "
                            f"{SENT[1]['title']}**\n{TEXTS['tn1']['content']}")
    assert result["solution"]["draft"] == "Do the check."  # the solution itself is unchanged
    assert result["tech_notes"] == [{"source_id": "tn1", "title": SENT[1]["title"], "why": "used"}]
    assert result["destination_address"]["needed"] and result["destination_address"]["valid"] == []


def test_needs_review_run_shows_no_unmatched_tech_note(monkeypatch):
    result = _run(monkeypatch, {"status": "needs_agent_review", "draft": "x", "reason": "r", "tech_notes_used": [],
                                "tech_notes_matching": []})
    assert "Tech Note" not in result["summary"] and result["tech_notes"] == []


def test_needs_review_run_shows_a_matching_tech_note(monkeypatch):
    result = _run(monkeypatch, {"status": "needs_agent_review", "draft": "x", "reason": "r", "tech_notes_used": [],
                                "tech_notes_matching": [SENT[1]["title"]]})
    assert "**Tech Note that matches this ticket's issue (no full solution was suggested): NIGHT" in result["summary"]


def test_spam_banner():
    assert highlights.spam_flag({}) is None and highlights.spam_flag({"spam": {"state": "clear"}}) is None
    flag = highlights.spam_flag({"spam": {"state": "suspected", "reason": "SEO **offer**\n with a link."}})
    assert flag == {"state": "suspected", "reason": "SEO offer with a link."}
    assert highlights.spam_banner(flag) == (
        "**⚠⚠ SUSPECTED SPAM ⚠⚠**\n**BridgeBot's spam check flagged this ticket as suspected spam. Reason: SEO offer "
        "with a link. Review it and update the ticket before replying; if it is spam, don't answer it.**")
    confirmed = highlights.spam_banner(highlights.spam_flag({"spam": {"state": "spam", "reason": ""}}))
    assert confirmed.startswith("**⚠⚠ MARKED AS SPAM ⚠⚠**\n**An operator marked this ticket as spam in BridgeBot. "
                                "Review it")


def test_spam_ticket_gets_the_banner_and_one_line_only(monkeypatch):
    systems = []

    async def fake(self, model, system, user, schema=None):
        usage = {"input_tokens": 1, "output_tokens": 1}
        if schema and "current_issue" in json.dumps(schema):
            return {"text": "", "data": UNDERSTANDING, "usage": usage}
        if schema:
            return {"text": "", "data": {"status": "needs_agent_review", "draft": "x", "reason": "r",
                                         "tech_notes_used": []}, "usage": usage}
        systems.append(system)
        return {"text": "**Unsolicited** offer of\n  backlinks.\n\nSecond paragraph.", "data": None, "usage": usage}
    monkeypatch.setattr(llm_mod.Claude, "complete", fake)
    looked_up = []

    async def lookups(url, addresses, thaw_url=""):
        looked_up.append(addresses)
        return []
    monkeypatch.setattr(onchain, "lookups", lookups)
    agent = TicketAnalysisAgent(AgentConfig(database_url="postgresql://x:y@127.0.0.1:1/none", anthropic_api_key="k",
                                            gridscan_agent_url="http://gridscan"))
    empty = {g: {"context": "", "entries": [], "candidates": 0, "ranked": []}
             for g in ("knowledge", "ticket_solutions", "urls", "documents")} | {"linked_not_sent": []}

    async def draft_evidence(*a, **k):
        return empty

    async def warnings(*a, **k):
        return []
    agent.kb.draft_evidence, agent.warnings = draft_evidence, warnings
    from ticket_agent.api import AnalyzeRequest  # the field survives the API's request model
    request = AnalyzeRequest(instance_id="demo", dry_run=True, spam={"state": "suspected", "reason": "SEO offer"},
                             ticket={"requester_id": 1, "comments": [{"id": 1, "author_id": 1,
                                                                      "body": f"Buy backlinks {ADDR}"}]}).model_dump()
    result = asyncio.run(agent.analyze(request))
    banner = highlights.spam_banner(highlights.spam_flag(request))
    assert result["summary"] == f"{banner}\n\nUnsolicited offer of"  # first line only, no formatting
    assert systems == [prompts.SPAM_SUMMARY_SYSTEM] and looked_up == [[]]  # short prompt; no GridScan lookups
    assert result["destination_address"]["warning"] is None and result["tech_notes"] == []
    assert result["spam"] == {"state": "suspected", "reason": "SEO offer"}


def test_one_line():
    assert highlights.one_line("\n\n**SEO** offer with a `link`.\nMore.") == "SEO offer with a link."
    assert highlights.one_line("x" * 400).endswith("…") and len(highlights.one_line("x" * 400)) == 300


def test_comment_refs_become_readable_labels():
    ticket = {"requester_id": 7, "comments": [
        {"id": 111, "author_id": 7, "public": True, "body": "Help", "created_at": "2026-12-04T09:06:00Z"},
        {"id": 222, "author_id": 9, "public": True, "body": "Looking", "created_at": "2026-12-05T10:00:00Z"},
        {"id": 333, "author_id": 9, "public": False, "body": "Note", "created_at": "2026-12-06T11:00:00Z"}]}
    comments = normalize_comments(ticket)
    text = ("Customer sent an address [c111]. Agent replied (c222). Checked [c222, c333] and [c111; c111]. "
            "See c333. Unknown [c999] stays; customer wording stays.")
    assert highlights.readable_refs(text, comments) == (
        "Customer sent an address [#1, customer, 4 Dec]. Agent replied [#2, agent, 5 Dec]. "
        "Checked [#2, agent, 5 Dec; #3, internal note, 6 Dec] and [#1, customer, 4 Dec]. "
        "See [#3, internal note, 6 Dec]. Unknown [c999] stays; customer wording stays.")


def test_comment_ref_without_timestamp_has_no_date():
    comments = normalize_comments({"requester_id": 7, "comments": [{"id": 5, "author_id": 7, "body": "x"}]})
    assert highlights.readable_refs("[c5]", comments) == "[#1, customer]"


def test_adjacent_refs_merge_and_chat_transcripts_are_labelled():
    ticket = {"requester_id": 7, "comments": [
        {"id": 1, "author_id": 7, "public": True, "body": "Hi", "created_at": "2026-12-02T08:00:00Z"},
        {"id": 2, "author_id": -1, "public": True, "body": "(10:00:01) Anis: my address",
         "created_at": "2026-12-02T10:00:00Z"}]}
    comments = normalize_comments(ticket)
    assert highlights.readable_refs("Sent [c1][c2] and (c2) [c1]", comments) == (
        "Sent [#1, customer, 2 Dec; #2, chat transcript, 2 Dec] and "
        "[#2, chat transcript, 2 Dec; #1, customer, 2 Dec]")


def test_replay_link_only_for_saved_runs_with_an_operator_url():
    assert highlights.replay_link("http://localhost:3001", "abc", dry_run=False) == \
        "Replay this analysis: http://localhost:3001/?run=abc"
    assert highlights.replay_link("http://localhost:3001", "abc", dry_run=True) is None
    assert highlights.replay_link("", "abc", dry_run=False) is None


def test_saved_run_summary_ends_with_the_replay_link(monkeypatch):
    monkeypatch.setattr(TicketAnalysisAgent, "_log", lambda *a, **k: asyncio.sleep(0))
    result = _run(monkeypatch, {"status": "needs_agent_review", "draft": "x", "reason": "r", "tech_notes_used": []},
                  operator_url="http://localhost:3001", dry_run=False)
    assert result["summary"].endswith(f"\n\nReplay this analysis: http://localhost:3001/?run={result['run_id']}")
