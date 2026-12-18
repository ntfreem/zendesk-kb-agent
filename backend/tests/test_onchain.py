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
TX = "c1df20f8e4bd65e8c6e47cc7255b08a71c7555aeb5b71403a0c5284c98a1f6a0"
OLD_TX = "ab02a65611ed62bdbc393c2bc44f061c9e36499e2cb80d12f45a46d45c0c452a"
MID_TX = "7a56adb171ba85b4064d22483f0d3a6eac0a3a9690cb1aa7a4c4d28f341fa30d"
# Oldest first, as the model listed them in a live run (it then called the oldest one "latest").
REPLY = (f"NIGHT receipt: block_time=1771692553 | 46,832.755610 NIGHT | {OLD_TX}\n"
         f"NIGHT receipt: block_time=1787597825 | 46,832.755610 NIGHT | `{TX}`\n"
         f"- NIGHT receipt: 2026-05-22 13:22:12 UTC | 46,832.755610 NIGHT | {MID_TX}")
LINE = f"Latest NIGHT receipt: 46,832.755610 NIGHT on 2026-08-24 18:57 UTC (tx {TX})"


def test_only_valid_mainnet_customer_addresses_are_checked():
    comments = normalize_comments({"requester_id": 1, "comments": [
        {"id": 1, "author_id": 1, "body": f"mine: {ADDR} and old {ADDR[:-4]} and test {TEST_ADDR}"},
        {"id": 2, "author_id": 2, "role": "agent", "body": f"send to our address {ADDR3}"},
        {"id": 3, "author_id": 1, "body": f"again {ADDR}, and {ADDR2}, and {ADDR3}"}]})
    assert onchain.addresses_to_check(comments) == [ADDR, ADDR2]  # MAX_ADDRESSES = 2, first seen first


OK_CALL = {"endpoint": "GET /api/addresses/x", "status_code": 200, "success": True, "duration_ms": 4, "arguments": {}}


def _lookup(reply=None, status=200, tool_calls=None, body=None):
    seen = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(json.loads(request.content))
        return httpx.Response(status, json=body if body is not None else {
            "reply": reply, "session_id": "s", "tokens_used": {"input": 5},
            "tool_calls": [OK_CALL] if tool_calls is None else tool_calls})

    async def run():
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            return await onchain.lookup("http://gridscan", ADDR, client)
    return asyncio.run(run()), seen


def test_lookup_asks_only_about_night_receipts_and_code_picks_the_latest():
    result, seen = _lookup(REPLY)
    assert result["ok"] and result["error"] is None
    assert result["night"] == {"received": True, "date": "2026-08-24 18:57 UTC", "amount": "46,832.755610 NIGHT",
                               "tx": TX, "receipts": 3}
    assert onchain.night_line(result) == LINE
    assert result["api_calls"] == [{"endpoint": "GET /api/addresses/x", "status_code": 200, "success": True,
                                    "duration_ms": 4}]
    question = seen[0]["message"]
    assert ADDR in question and onchain.NIGHT_UNIT in question and "every transaction" in question
    assert "20 most recent" in question and "order=desc and count=20" in question and "one single round" in question
    assert "balance" not in question.lower()
    assert seen[0]["session_id"].startswith("zendesk-ticket-agent:")


def test_no_night_received():
    result, _ = _lookup("None of the 4 transactions show NIGHT.\n\nNIGHT receipts: none")
    assert result["ok"] and result["night"] == {"received": False}
    assert onchain.night_line(result) == "No NIGHT received (in its last 20 transactions)"
    assert onchain.section([result]) == (f"On-chain check (GridScan agent, live at {result['checked_at']}) for "
                                         f"{ADDR}: No NIGHT received (in its last 20 transactions).")


def test_answers_that_cant_be_trusted_are_not_used():
    good = f"NIGHT receipt: block_time=1787597825 | 46,832.755610 NIGHT | {TX}\n"
    for reply in ("The address got some NIGHT recently.",                                  # no fixed line
                  "NIGHT receipt: block_time=1787597825 | 46,832.755610 NIGHT | c1df20f8…",  # short hash
                  f"NIGHT receipt: last summer | 46,832.755610 NIGHT | {TX}",           # no real date
                  f"NIGHT receipt: block_time=1787597825 | 46,832.755610 ADA | {TX}",   # not NIGHT
                  good + f"NIGHT receipt: block_time=1771692553 | 46,832.755610 NIGHT | ab02a656…",  # one bad line
                  good + "NIGHT receipts: none"):                                       # both answers
        result, _ = _lookup(reply)
        assert not result["ok"] and result["error"].startswith("GridScan agent's answer wasn't in the expected form: \"")
        assert onchain.night_line(result).startswith("NIGHT not checked (")
    rounds, _ = _lookup("I made several API calls but couldn't complete the analysis. Try a more specific question.")
    assert rounds["error"] == "GridScan agent ran out of API-call rounds"
    problem, _ = _lookup("Lookup problem: address transactions endpoint returned 500")
    assert problem["error"] == "GridScan agent couldn't check: address transactions endpoint returned 500"


MISSING_KEY = ("LLM error: litellm.AuthenticationError: Missing Anthropic API Key - A call is being made to anthropic "
               "but no key is set either in the environment variables or via params. Please set `ANTHROPIC_API_KEY`")


def test_gridscan_errors_are_named_not_called_malformed():
    no_key, _ = _lookup(MISSING_KEY, tool_calls=[])
    assert no_key["error"] == "GridScan agent has no Anthropic API key set"
    assert onchain.night_line(no_key) == "NIGHT not checked (GridScan agent has no Anthropic API key set)"
    bad_key, _ = _lookup("LLM error: litellm.AuthenticationError: AnthropicException - invalid x-api-key", tool_calls=[])
    assert bad_key["error"] == "GridScan agent's Anthropic API key was rejected"
    other, _ = _lookup("LLM error: litellm.RateLimitError: AnthropicException - overloaded\ntraceback...", tool_calls=[])
    assert other["error"] == "GridScan agent's model call failed: RateLimitError: AnthropicException - overloaded"

    rejected = [{**OK_CALL, "status_code": 401, "success": False}, {**OK_CALL, "status_code": 401, "success": False}]
    denied, _ = _lookup("I couldn't retrieve the transactions for this address.", tool_calls=rejected)
    assert denied["error"] == ("the GridScan API rejected the GridScan agent's credentials (HTTP 401); "
                               "check its project ID")
    down, _ = _lookup("The API is not responding.", tool_calls=[{**OK_CALL, "status_code": 503, "success": False}])
    assert down["error"] == "every GridScan API call failed (HTTP 503)"
    # One call working is not an API failure; a valid answer still wins over earlier failed calls.
    mixed, _ = _lookup("NIGHT receipts: none", tool_calls=[rejected[0], OK_CALL])
    assert mixed["ok"] and mixed["night"] == {"received": False}

    empty, _ = _lookup("   ")
    assert empty["error"] == "GridScan agent sent an empty answer"
    long_reply = "word " * 100
    odd, _ = _lookup(long_reply)
    assert odd["error"].endswith("…\"") and len(odd["error"]) < 170


def test_http_error_detail_is_shown():
    failed, _ = _lookup(status=503, body={"detail": "GRIDSCAN_PROJECT_ID is not set"})
    assert failed["error"] == "GridScan agent returned HTTP 503: GRIDSCAN_PROJECT_ID is not set"


def test_lookup_failure_is_reported_not_raised():
    failed, _ = _lookup("x", status=500)
    assert not failed["ok"] and failed["error"] == "GridScan agent returned HTTP 500"
    assert onchain.section([failed]).endswith(": NIGHT not checked (GridScan agent returned HTTP 500).")
    assert onchain.draft_context([failed])[0]["night"] == "NIGHT not checked (GridScan agent returned HTTP 500)"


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

    async def fake_lookup(url, address, client, thaw_url=""):
        asked.append((url, address))
        night, error = onchain.parse_receipt(onchain.with_dates(REPLY))
        return {"address": address, "ok": True, "reply": REPLY, "night": night, "error": error, "api_calls": [],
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
    section = f"On-chain check (GridScan agent, live at 2026-12-02 09:00 UTC) for {ADDR}: {LINE}."
    # The summary adds a plain-words description; the solution keeps the fixed lines only.
    assert result["summary"] == f"Model summary.\n\n{section}\n" + onchain.finding_lines(result["onchain"][0])[0]
    assert result["solution"]["draft"] == f"Chain shows NIGHT received.\n\n{section}"
    assert draft_users[0]["onchain_checks"] == [{"address": ADDR, "checked_at": "2026-12-02 09:00 UTC",
                                                 "night": LINE}]
    assert summary_users[0]["onchain_checks"] == draft_users[0]["onchain_checks"]  # summary sees it too
    assert result["onchain"][0]["line"] == LINE and result["onchain"][0]["night"]["tx"] == TX
    assert result["debug"]["onchain_lookups"][0]["reply"] == REPLY


def test_block_times_are_converted_in_code():
    reply = "1. block_time=1787597825 | +46 NIGHT\n2. block_time: `1755805473`\nheight 12345678901234 stays"
    assert onchain.with_dates(reply) == ("1. 2026-08-24 18:57 UTC | +46 NIGHT\n2. 2025-08-21 19:44 UTC\n"
                                         "height 12345678901234 stays")


def _chat_ticket(first="Conversation with Jo Bloggs", **extra):
    """Shaped like ticket 9505: chat transcripts are comments by Zendesk's system user (author -1)."""
    return {"requester_id": 7, **extra, "comments": [
        {"id": 1, "author_id": 7, "public": False, "body": first},
        {"id": 2, "author_id": -1, "body": "(11:54:54) Glacier Drop Support: Welcome! Example: " + ADDR3},
        {"id": 3, "author_id": -1, "body": f"(13:52:24) Sam Agent: Please share the FULL address, e.g. {ADDR2}"},
        {"id": 4, "author_id": -1, "body": f"(13:54:04) Jo Bloggs: Hi \n\n(13:54:08) jo bloggs: my redemption "
                                           f"keeps failing.\n\n my wallet\n {ADDR}\n\n(13:55:00) Sam Agent: thanks"},
        {"id": 5, "author_id": 9, "role": "admin", "public": False, "body": f"internal: {ADDR2}"}]}


def test_customer_lines_of_chat_transcripts_are_checked():
    comments = normalize_comments(_chat_ticket())
    assert comments[3]["role"] != "Customer" and comments[3]["customer_chat_addresses"] == [ADDR]
    assert onchain.addresses_to_check(comments) == [ADDR]  # not the bot's or the agent's addresses


def test_chat_customer_name_from_the_request_and_unknown_names():
    named = normalize_comments(_chat_ticket(first="Hello", requester={"name": "Jo Bloggs"}))
    assert onchain.addresses_to_check(named) == [ADDR]
    assert onchain.addresses_to_check(normalize_comments(_chat_ticket(first="Hello"))) == []  # who's the customer?


# Shaped like the redemption API's answer for ticket 9533's address (raw amounts, 6 decimals).
THAWS = {"numberOfClaimedAllocations": 0, "thaws": [
    {"amount": 46832755610, "status": "confirmed", "thawing_period_start": "2026-08-18T00:00:00Z", "transaction_id": TX},
    {"amount": 2858868785, "status": "skipped", "thawing_period_start": "2026-02-19T00:00:00Z", "transaction_id": None},
    {"amount": 5717737570, "status": "Pending", "thawing_period_start": "2026-11-16T00:00:00Z", "transaction_id": MID_TX}]}
THAW_URL = "https://thaws.example/thaws/{address}/schedule"


SCRIPT = "addr1z9vcd07vpjluvr0v3hu8w9wvjhgrs9a2cwrtp6wn8ksrkwdupxn4zhk8hgglw7dke837q6xtuxs03eatv5d8jz9hfh6q78w299"


def _utxo(address, night=None, **extra):
    amount = [{"unit": "lovelace", "quantity": "1176630"}] + (
        [{"unit": onchain.NIGHT_UNIT, "quantity": str(night)}] if night is not None else [])
    return {"address": address, "amount": amount, **extra}


# Shaped like ticket 9533's receipt: NIGHT paid out from a script address.
PAYOUT = {"hash": TX, "inputs": [_utxo(SCRIPT, 46832755610), _utxo(ADDR3)], "outputs": [_utxo(ADDR, 46832755610)]}


def _lookup_with_thaws(reply, thaw_status=200, thaw_body=THAWS, source=PAYOUT, source_endpoint=None):
    seen = []

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.host == "thaws.example":
            seen.append(request)
            return httpx.Response(thaw_status, json=thaw_body)
        message = json.loads(request.content)["message"]
        if message.startswith("/raw"):
            assert f"GET /api/txs/{TX}/utxos" in message
            endpoint = source_endpoint or f"GET /api/txs/{TX}/utxos"
            return httpx.Response(200, json={"reply": "done", "tool_calls": [],
                                             "raw_json": [{"endpoint": endpoint, "data": source}]})
        return httpx.Response(200, json={"reply": reply, "tool_calls": []})

    async def run():
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            return await onchain.lookup("http://gridscan", ADDR, client, THAW_URL)
    return asyncio.run(run()), seen


def test_night_received_adds_the_redemption_schedule():
    result, seen = _lookup_with_thaws(REPLY)
    assert [str(r.url) for r in seen] == [f"https://thaws.example/thaws/{ADDR}/schedule"]
    assert seen[0].headers["origin"] == "https://redeem.midnight.gd"
    assert onchain.thaw_lines(result) == [
        "Redemption schedule (Midnight redemption API):",
        "- 2026-02-19: 2,858.868785 NIGHT, skipped",
        f"- 2026-08-18: 46,832.755610 NIGHT, confirmed (tx {TX}, the latest NIGHT receipt)",  # matches GridScan
        f"- 2026-11-16: 5,717.737570 NIGHT, pending (tx {MID_TX})"]
    assert onchain.section([result]) == "\n".join([
        f"On-chain check (GridScan agent, live at {result['checked_at']}) for {ADDR}: {LINE}.",
        *onchain.thaw_lines(result), *onchain.source_lines(result)])
    assert onchain.draft_context([result])[0]["redemption_schedule"] == onchain.thaw_lines(result)


def test_schedule_lookup_even_without_night_and_failures_are_shown():
    none, seen = _lookup_with_thaws("NIGHT receipts: none")      # no NIGHT received: the schedule is still checked
    assert len(seen) == 1 and onchain.thaw_lines(none)[0].startswith("Redemption schedule (Midnight redemption API)")
    assert "redemption_schedule" in onchain.draft_context([none])[0]
    assert "Midnight redemption API" in onchain.finding_lines(none)[0]
    blocked, _ = _lookup_with_thaws(REPLY, thaw_status=403)
    assert blocked["ok"] and onchain.thaw_lines(blocked) == [
        "Redemption schedule not checked (redemption API returned HTTP 403)."]
    for body in ({"thaws": [{"amount": "1", "status": "confirmed", "thawing_period_start": "2026-01-01"}]},
                 {"thaws": [{"amount": 1, "status": "<b>x</b>", "thawing_period_start": "2026-01-01"}]},
                 {"thaws": [{"amount": 1, "status": "ok", "thawing_period_start": "2026-01-01", "transaction_id": "x"}]},
                 {"error": "nope"}):
        odd, _ = _lookup_with_thaws(REPLY, thaw_body=body)
        assert onchain.thaw_lines(odd) == ["Redemption schedule not checked (redemption API's answer wasn't in the "
                                           "expected form)."]
    # Ticket 9541: an address that received NIGHT by transfer has no thaws; the API answers HTTP 400.
    none_found, _ = _lookup_with_thaws(REPLY, thaw_status=400, thaw_body={
        "info": "Nothing found for the provided address: CheckNotFound", "type": "no_redeemable_thaws"})
    assert onchain.thaw_lines(none_found) == [
        "Redemption schedule (Midnight redemption API): nothing found for this address (no redeemable thaws)."]
    other, _ = _lookup_with_thaws(REPLY, thaw_status=400, thaw_body={"info": "bad", "type": "invalid_address"})
    assert onchain.thaw_lines(other) == [
        "Redemption schedule not checked (redemption API returned HTTP 400, invalid_address)."]
    odd, _ = _lookup_with_thaws(REPLY, thaw_status=400, thaw_body={"type": "<script>"})
    assert onchain.thaw_lines(odd) == ["Redemption schedule not checked (redemption API returned HTTP 400)."]
    empty, _ = _lookup_with_thaws(REPLY, thaw_body={"thaws": []})
    assert onchain.thaw_lines(empty) == ["Redemption schedule (Midnight redemption API): no thaws listed."]


def test_receipt_from_a_script_address_is_a_redemption_payout():
    result, _ = _lookup_with_thaws(REPLY)
    assert onchain.source_lines(result) == [
        f"Source of the latest NIGHT receipt (tx c1df20f8…f6a0): the NIGHT came from a script (smart contract) "
        f"address, {SCRIPT}, as 1 UTxO of 46,832.755610 NIGHT. That is what a redemption payout looks like. "
        f"It matches the confirmed thaw of 2026-08-18 in the redemption schedule."]
    assert onchain.draft_context([result])[0]["latest_receipt_source"] == onchain.source_lines(result)


def test_receipt_from_a_wallet_with_no_thaws_is_explained():
    """Ticket 9541: two UTxOs from an ordinary wallet, and the redemption API has nothing for the address."""
    transfer = {"hash": TX, "inputs": [_utxo(ADDR2, 37141127238), _utxo(ADDR3), _utxo(ADDR2, 37141127238),
                                       _utxo(SCRIPT, 5, collateral=True)],
                "outputs": [_utxo(ADDR, 74282254476)]}
    result, _ = _lookup_with_thaws(REPLY, thaw_status=400, source=transfer,
                                   thaw_body={"info": "Nothing found", "type": "no_redeemable_thaws"})
    assert onchain.source_lines(result) == [
        f"Source of the latest NIGHT receipt (tx c1df20f8…f6a0): the NIGHT came from an ordinary wallet address, "
        f"{ADDR2}, as 2 UTxOs of 37,141.127238 NIGHT each. That looks like a plain wallet-to-wallet transfer, not a "
        "redemption payout. That fits the redemption API having nothing for this address: it doesn't appear to have "
        "redeemed anything itself. If the customer has an allocation, it's probably registered to another address, "
        "possibly the sending address. This is an inference from the chain data, so confirm it with the customer."]
    listed, _ = _lookup_with_thaws(REPLY, source=transfer)  # the schedule has thaws, but not this tx
    assert onchain.source_lines(listed)[0].endswith(
        "not a redemption payout. Yet the redemption schedule lists this tx as the confirmed thaw of 2026-08-18, "
        "so check the two against each other.")


def test_receipt_source_edge_cases():
    own = {"hash": TX, "inputs": [_utxo(ADDR, 10**6)], "outputs": []}
    assert onchain.source_lines(_lookup_with_thaws(REPLY, source=own)[0]) == [
        "Source of the latest NIGHT receipt (tx c1df20f8…f6a0): the NIGHT came from this same address (moved "
        "between its own UTxOs), not from elsewhere."]
    mixed = {"hash": TX, "inputs": [_utxo(SCRIPT, 1), _utxo(ADDR2, 2), _utxo(ADDR2, 3)]}
    line = onchain.source_lines(_lookup_with_thaws(REPLY, source=mixed)[0])[0]
    assert "2 UTxOs totalling 0.000005 NIGHT" in line and line.endswith("isn't clearly a redemption payout or a transfer.")
    for bad, why in (({"hash": TX, "inputs": [{"address": "<b>x</b>", "amount": []}]}, "wasn't in the expected form"),
                     ({"hash": TX, "inputs": [_utxo(ADDR2, "1e9")]}, "wasn't in the expected form"),
                     ({"hash": OLD_TX, "inputs": []}, "wasn't in the expected form")):
        assert why in onchain.source_lines(_lookup_with_thaws(REPLY, source=bad)[0])[0]
    other_call, _ = _lookup_with_thaws(REPLY, source_endpoint=f"GET /api/txs/{OLD_TX}/utxos")
    assert onchain.source_lines(other_call) == [
        "Source of the latest NIGHT receipt (tx c1df20f8…f6a0) not checked (GridScan agent didn't return the "
        "transaction)."]
    none, _ = _lookup_with_thaws("NIGHT receipts: none")
    assert "receipt_source" not in none and onchain.source_lines(none) == []


# The summary describes each address's findings in plain words, worked out in code.
def _calls(n, ok=True, listed=True):
    calls = [{"endpoint": f"GET /api/addresses/{ADDR}/transactions", "success": True}] if listed else []
    return calls + [{"endpoint": f"GET /api/txs/{i:064x}/utxos", "success": ok} for i in range(n)]


def _result(night, calls, **extra):
    return {"address": ADDR, "ok": True, "error": None, "checked_at": "2026-12-11 09:00 UTC",
            "night": night, "api_calls": calls, **extra}


def test_findings_for_no_night_say_how_much_was_read():
    none = {"received": False}
    assert "has only 4 transactions in total and GridScan read all of them" in \
        onchain.finding_lines(_result(none, _calls(4)))[0]
    assert "never received anything on chain" in onchain.finding_lines(_result(none, _calls(0)))[0]
    window = onchain.finding_lines(_result(none, _calls(20)))[0]
    assert "20 most recent transactions" in window and "isn't ruled out" in window
    # A failed call or no call list: no claim that the whole history was read.
    assert "isn't ruled out" in onchain.finding_lines(_result(none, _calls(4, ok=False)))[0]
    assert "isn't ruled out" in onchain.finding_lines(_result(none, []))[0]
    assert "wasn't checked" in window  # the schedule is only looked up after a receipt


def test_findings_for_night_received_count_receipts_and_describe_the_schedule():
    night = {"received": True, "date": "2026-08-24 18:57 UTC", "amount": "46,832.755610 NIGHT", "tx": TX,
             "receipts": 3}
    thaws = [{"date": "2026-02-19", "amount": "2,858.868785 NIGHT", "status": "skipped", "tx": None},
             {"date": "2026-08-18", "amount": "46,832.755610 NIGHT", "status": "confirmed", "tx": TX},
             {"date": "2026-11-16", "amount": "5,717.737570 NIGHT", "status": "pending", "tx": MID_TX}]
    text = onchain.finding_lines(_result(night, _calls(20), thaw_schedule={"ok": True, "thaws": thaws}),
                                 today="2026-10-01")[0]
    assert "found 3 transactions in which it received NIGHT" in text and "the other 2 receipts" in text
    assert ("lists 3 thaws for this address, 55,409.361965 NIGHT in all: 1 skipped (2,858.868785 NIGHT), "
            "1 confirmed (46,832.755610 NIGHT), 1 pending (5,717.737570 NIGHT).") in text
    assert "The next thaw date is 2026-11-16 (5,717.737570 NIGHT, pending)." in text
    later = onchain.finding_lines(_result({**night, "receipts": 1}, _calls(7),
                                          thaw_schedule={"ok": True, "thaws": [], "none_found": True}),
                                  today="2026-12-11")[0]
    assert "read all 7 transactions this address has and found one NIGHT receipt" in later
    assert "no thaws registered" in later and "next thaw" not in later


def test_findings_when_the_check_failed():
    failed = {"address": ADDR, "ok": False, "error": "GridScan agent returned HTTP 500", "night": None,
              "checked_at": "2026-12-11 09:00 UTC"}
    assert onchain.finding_lines(failed)[0].startswith("What this shows: the NIGHT check didn't complete")
    assert onchain.summary_section([failed]) == onchain.section([failed]) + "\n" + onchain.finding_lines(failed)[0]
