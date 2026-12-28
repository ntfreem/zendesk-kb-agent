"""Offline checks for the GridScan on-chain lookups (no network, no database; a stand-in GridScan agent answers
the direct tool calls, and no model is involved in the NIGHT check)."""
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
LINE = f"Latest NIGHT receipt: 46,832.755610 NIGHT on 2026-08-24 18:57 UTC (tx {TX})"
OTHER_TX = "9f0e8d7c6b5a49382716051f4e3d2c1b0a9f8e7d6c5b4a39281706f5e4d3c2b1"
TIMES = {TX: 1787597825, MID_TX: 1779456132, OLD_TX: 1771692553, OTHER_TX: 1790000000}
RECEIPTS, NONE = "receipts", "none"  # the two address histories the tests use


def _out(address, night=None):
    amount = [{"unit": "lovelace", "quantity": "1176630"}] + (
        [{"unit": onchain.NIGHT_UNIT, "quantity": str(night)}] if night is not None else [])
    return {"address": address, "amount": amount}


def _history(kind=RECEIPTS, latest=None):
    """(transaction list newest first, UTxOs by hash). RECEIPTS: three NIGHT receipts (the latest is TX) and a newer
    transaction that sent NIGHT elsewhere; NONE: two transactions, neither paying NIGHT to the address."""
    if kind == NONE:
        utxos = {OTHER_TX: {"hash": OTHER_TX, "inputs": [], "outputs": [_out(ADDR2, 5), _out(ADDR)]},
                 OLD_TX: {"hash": OLD_TX, "inputs": [], "outputs": [_out(ADDR)]}}
    else:
        utxos = {OTHER_TX: {"hash": OTHER_TX, "inputs": [_out(ADDR, 7)], "outputs": [_out(ADDR2, 7)]},
                 TX: latest or {"hash": TX, "inputs": [], "outputs": [_out(ADDR, 46832755610)]},
                 MID_TX: {"hash": MID_TX, "inputs": [], "outputs": [_out(ADDR, 46832755610)]},
                 OLD_TX: {"hash": OLD_TX, "inputs": [], "outputs": [_out(ADDR, 20000000000), _out(ADDR, 26832755610)]}}
    txs = sorted(utxos, key=lambda h: -TIMES[h])
    return [{"tx_hash": h, "block_time": TIMES[h], "fee": "1"} for h in txs], utxos


def _gridscan(kind=RECEIPTS, list_status=200, list_data=None, utxo_status=None, latest=None, http_status=200,
              http_body=None, thaw_status=200, thaw_body=None):
    """A stand-in GridScan agent: the two direct tool calls, and the redemption API (thaws.example)."""
    txs, utxos = _history(kind, latest)
    seen = []

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.host == "thaws.example":
            seen.append(("thaws", str(request.url)))
            return httpx.Response(thaw_status, json=thaw_body if thaw_body is not None else THAWS)
        assert request.url.path.startswith("/api/tools/"), request.url.path  # never /api/chat: no model
        tool, args = request.url.path.split("/")[3], json.loads(request.content)["arguments"]
        seen.append((tool, args))
        if http_status != 200:
            return httpx.Response(http_status, json=http_body or {})
        if tool == onchain.ADDRESS_TXS_TOOL:
            return httpx.Response(200, json={"status_code": list_status, "success": list_status == 200,
                                             "endpoint": f"GET /api/addresses/{args['address']}/transactions",
                                             "data": txs if list_data is None else list_data})
        status = (utxo_status or {}).get(args["hash"], 200)
        return httpx.Response(200, json={"status_code": status, "success": status == 200,
                                         "endpoint": f"GET /api/txs/{args['hash']}/utxos",
                                         "data": utxos.get(args["hash"]) if status == 200 else {"error": "x"}})
    return handler, seen


def _lookup(thaw_url="", **kw):
    handler, seen = _gridscan(**kw)

    async def run():
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            return await onchain.lookup("http://gridscan", ADDR, client, thaw_url)
    return asyncio.run(run()), seen


def test_night_receipts_are_read_in_code_and_the_latest_picked():
    result, seen = _lookup()
    assert result["ok"] and result["error"] is None
    night = dict(result["night"])
    assert len(night.pop("all_receipts")) == 3 and night.pop("complete") is True  # 4 transactions read: all of them
    assert night == {"received": True, "date": "2026-08-24 18:57 UTC", "amount": "46,832.755610 NIGHT",
                     "tx": TX, "receipts": 3}
    assert onchain.night_line(result) == LINE
    # The list first (newest first, 20), then every transaction's UTxOs; no chat call anywhere.
    assert seen[0] == (onchain.ADDRESS_TXS_TOOL, {"address": ADDR, "order": "desc", "count": 20})
    assert sorted(a["hash"] for t, a in seen[1:]) == sorted([TX, MID_TX, OLD_TX, OTHER_TX])
    assert onchain.txs_read(result) == (4, True)
    assert result["api_calls"][0] == {"endpoint": f"GET /api/addresses/{ADDR}/transactions", "status_code": 200,
                                      "success": True, "duration_ms": None}


def test_amounts_add_up_per_transaction_and_only_outputs_to_the_address_count():
    assert onchain.night_received({"outputs": [_out(ADDR, 1), _out(ADDR, 2), _out(ADDR2, 40), _out(ADDR)]}, ADDR) == 3
    assert onchain.night_received({"outputs": [_out(ADDR2, 40)]}, ADDR) == 0
    for bad in (None, {}, {"outputs": "x"}, {"outputs": [{"address": ADDR}]},
                {"outputs": [{"address": ADDR, "amount": [{"unit": onchain.NIGHT_UNIT, "quantity": "1e9"}]}]}):
        assert onchain.night_received(bad, ADDR) is None


def test_no_night_received():
    result, _ = _lookup(kind=NONE)
    assert result["ok"] and result["night"] == {"received": False, "complete": True}
    assert onchain.night_line(result) == "No NIGHT received (in its last 20 transactions)"
    assert onchain.section([result]) == (f"On-chain check (GridScan agent, live at {result['checked_at']}) for "
                                         f"{ADDR}: No NIGHT received (in its last 20 transactions).")


def test_gridscan_data_that_cant_be_read_is_not_used():
    for data in ([{"tx_hash": "c1df20f8…", "block_time": 1}], [{"tx_hash": TX, "block_time": "yesterday"}],
                 [{"tx_hash": TX}], "nope", {"error": "x"}):
        result, _ = _lookup(list_data=data)
        assert not result["ok"] and result["error"] == "GridScan's transaction list wasn't in the expected form"
        assert onchain.night_line(result).startswith("NIGHT not checked (")
    odd = {"hash": TX, "inputs": [], "outputs": [{"address": ADDR, "amount": [{"unit": onchain.NIGHT_UNIT,
                                                                               "quantity": "lots"}]}]}
    result, _ = _lookup(latest=odd)
    assert result["error"] == "a transaction's details from GridScan weren't in the expected form"


def test_gridscan_errors_are_named(monkeypatch):
    monkeypatch.setattr(onchain, "RETRY_DELAY", 0)
    denied, _ = _lookup(list_status=401)
    assert denied["error"] == ("the GridScan API rejected the GridScan agent's credentials (HTTP 401); "
                               "check its project ID")
    down, _ = _lookup(list_status=503)
    assert down["error"] == "the GridScan API returned HTTP 503 for the transaction list"
    unreachable, _ = _lookup(list_status=0)
    assert unreachable["error"] == ("the GridScan API isn't reachable for the transaction list "
                                    "(through the GridScan agent)")
    one_failed, _ = _lookup(utxo_status={MID_TX: 500})
    assert not one_failed["ok"] and one_failed["error"] == "the GridScan API returned HTTP 500 for the transaction details"
    assert onchain.txs_read(one_failed) == (3, False)


def test_a_busy_gridscan_is_asked_once_more(monkeypatch):
    monkeypatch.setattr(onchain, "RETRY_DELAY", 0)
    handler, seen = _gridscan()
    answers = iter([503, 200])

    def flaky(request):
        response = handler(request)
        if request.url.path.endswith(f"{onchain.ADDRESS_TXS_TOOL}/call"):
            body = response.json()
            status = next(answers, 503)
            return httpx.Response(200, json={**body, "status_code": status})
        return response

    async def run():
        async with httpx.AsyncClient(transport=httpx.MockTransport(flaky)) as client:
            return await onchain.lookup("http://gridscan", ADDR, client)
    result = asyncio.run(run())
    assert result["ok"] and [t for t, _ in seen].count(onchain.ADDRESS_TXS_TOOL) == 2
    down, seen = _lookup(list_status=503)  # still busy on the second try: reported
    assert down["error"] == "the GridScan API returned HTTP 503 for the transaction list"
    assert [t for t, _ in seen].count(onchain.ADDRESS_TXS_TOOL) == 2


def test_http_error_detail_is_shown():
    failed, _ = _lookup(http_status=503, http_body={"detail": "GRIDSCAN_PROJECT_ID is not set"})
    assert failed["error"] == "GridScan agent returned HTTP 503: GRIDSCAN_PROJECT_ID is not set"


def test_lookup_failure_is_reported_not_raised():
    failed, _ = _lookup(http_status=500)
    assert not failed["ok"] and failed["error"] == "GridScan agent returned HTTP 500"
    assert onchain.section([failed]).endswith(": NIGHT not checked (GridScan agent returned HTTP 500).")
    assert onchain.draft_context([failed])[0]["night"] == "NIGHT not checked (GridScan agent returned HTTP 500)"


def test_only_valid_mainnet_customer_addresses_are_checked():
    comments = normalize_comments({"requester_id": 1, "comments": [
        {"id": 1, "author_id": 1, "body": f"mine: {ADDR} and old {ADDR[:-4]} and test {TEST_ADDR}"},
        {"id": 2, "author_id": 2, "role": "agent", "body": f"send to our address {ADDR3}"},
        {"id": 3, "author_id": 1, "body": f"again {ADDR}, and {ADDR2}, and {ADDR3}"}]})
    assert onchain.addresses_to_check(comments) == [ADDR, ADDR2]  # MAX_ADDRESSES = 2, first seen first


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
        night = {"received": True, "date": "2026-08-24 18:57 UTC", "amount": "46,832.755610 NIGHT", "tx": TX,
                 "receipts": 3}
        return {"address": address, "ok": True, "night": night, "error": None, "api_calls": [],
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
    assert result["debug"]["onchain_lookups"][0]["night"]["tx"] == TX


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


def _lookup_with_thaws(kind=RECEIPTS, thaw_status=200, thaw_body=THAWS, source=PAYOUT):
    """The latest receipt (TX) is the source transaction; it always pays NIGHT to the address."""
    latest = {**source, "outputs": source.get("outputs") or [_utxo(ADDR, 46832755610)]}
    result, seen = _lookup(THAW_URL, kind=kind, latest=latest, thaw_status=thaw_status, thaw_body=thaw_body)
    return result, [s for s in seen if s[0] == "thaws"]


def test_night_received_adds_the_redemption_schedule():
    result, seen = _lookup_with_thaws(RECEIPTS)
    assert seen == [("thaws", f"https://thaws.example/thaws/{ADDR}/schedule")]
    assert onchain.thaw_lines(result) == [
        "Redemption schedule (Midnight redemption API):",
        "- 2026-02-19: 2,858.868785 NIGHT, skipped (not redeemed separately: rolled into the 2026-08-18 thaw, "
        "whose amount includes it)",
        f"- 2026-08-18: 46,832.755610 NIGHT, confirmed (tx {TX}, the latest NIGHT receipt)",  # matches GridScan
        f"- 2026-11-16: 5,717.737570 NIGHT, pending (tx {MID_TX})"]
    assert onchain.section([result]) == "\n".join([
        f"On-chain check (GridScan agent, live at {result['checked_at']}) for {ADDR}: {LINE}.",
        *onchain.thaw_lines(result), *onchain.source_lines(result)])
    assert onchain.draft_context([result])[0]["redemption_schedule"] == onchain.thaw_lines(result)


def test_schedule_lookup_even_without_night_and_failures_are_shown():
    none, seen = _lookup_with_thaws(NONE)      # no NIGHT received: the schedule is still checked
    assert len(seen) == 1 and onchain.thaw_lines(none)[0].startswith("Redemption schedule (Midnight redemption API)")
    assert "redemption_schedule" in onchain.draft_context([none])[0]
    assert "Midnight redemption API" in onchain.finding_lines(none)[0]
    blocked, _ = _lookup_with_thaws(RECEIPTS, thaw_status=403)
    assert blocked["ok"] and onchain.thaw_lines(blocked) == [
        "Redemption schedule not checked (redemption API returned HTTP 403)."]
    for body in ({"thaws": [{"amount": "1", "status": "confirmed", "thawing_period_start": "2026-01-01"}]},
                 {"thaws": [{"amount": 1, "status": "<b>x</b>", "thawing_period_start": "2026-01-01"}]},
                 {"thaws": [{"amount": 1, "status": "ok", "thawing_period_start": "2026-01-01", "transaction_id": "x"}]},
                 {"error": "nope"}):
        odd, _ = _lookup_with_thaws(RECEIPTS, thaw_body=body)
        assert onchain.thaw_lines(odd) == ["Redemption schedule not checked (redemption API's answer wasn't in the "
                                           "expected form)."]
    # Ticket 9541: an address that received NIGHT by transfer has no thaws; the API answers HTTP 400.
    none_found, _ = _lookup_with_thaws(RECEIPTS, thaw_status=400, thaw_body={
        "info": "Nothing found for the provided address: CheckNotFound", "type": "no_redeemable_thaws"})
    assert onchain.thaw_lines(none_found) == [
        "Redemption schedule (Midnight redemption API): nothing found for this address (no redeemable thaws)."]
    other, _ = _lookup_with_thaws(RECEIPTS, thaw_status=400, thaw_body={"info": "bad", "type": "invalid_address"})
    assert onchain.thaw_lines(other) == [
        "Redemption schedule not checked (redemption API returned HTTP 400, invalid_address)."]
    odd, _ = _lookup_with_thaws(RECEIPTS, thaw_status=400, thaw_body={"type": "<script>"})
    assert onchain.thaw_lines(odd) == ["Redemption schedule not checked (redemption API returned HTTP 400)."]
    empty, _ = _lookup_with_thaws(RECEIPTS, thaw_body={"thaws": []})
    assert onchain.thaw_lines(empty) == ["Redemption schedule (Midnight redemption API): no thaws listed."]


def test_receipt_from_a_script_address_is_a_redemption_payout():
    result, _ = _lookup_with_thaws(RECEIPTS)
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
    result, _ = _lookup_with_thaws(RECEIPTS, thaw_status=400, source=transfer,
                                   thaw_body={"info": "Nothing found", "type": "no_redeemable_thaws"})
    assert onchain.source_lines(result) == [
        f"Source of the latest NIGHT receipt (tx c1df20f8…f6a0): the NIGHT came from an ordinary wallet address, "
        f"{ADDR2}, as 2 UTxOs of 37,141.127238 NIGHT each. That looks like a plain wallet-to-wallet transfer, not a "
        "redemption payout. That fits the redemption API having nothing for this address: it doesn't appear to have "
        "redeemed anything itself. If the customer has an allocation, it's probably registered to another address, "
        "possibly the sending address. This is an inference from the chain data, so confirm it with the customer."]
    listed, _ = _lookup_with_thaws(RECEIPTS, source=transfer)  # the schedule has thaws, but not this tx
    assert onchain.source_lines(listed)[0].endswith(
        "not a redemption payout. Yet the redemption schedule lists this tx as the confirmed thaw of 2026-08-18, "
        "so check the two against each other.")


def test_receipt_source_edge_cases():
    own = {"hash": TX, "inputs": [_utxo(ADDR, 10**6)], "outputs": []}
    assert onchain.source_lines(_lookup_with_thaws(RECEIPTS, source=own)[0]) == [
        "Source of the latest NIGHT receipt (tx c1df20f8…f6a0): the NIGHT came from this same address (moved "
        "between its own UTxOs), not from elsewhere."]
    mixed = {"hash": TX, "inputs": [_utxo(SCRIPT, 1), _utxo(ADDR2, 2), _utxo(ADDR2, 3)]}
    line = onchain.source_lines(_lookup_with_thaws(RECEIPTS, source=mixed)[0])[0]
    assert "2 UTxOs totalling 0.000005 NIGHT" in line and line.endswith("isn't clearly a redemption payout or a transfer.")
    for bad in ({"hash": TX, "inputs": [{"address": "<b>x</b>", "amount": []}]},
                {"hash": TX, "inputs": [_utxo(ADDR2, "1e9")]},
                {"hash": OLD_TX, "inputs": []}):
        assert "wasn't in the expected form" in onchain.source_lines(_lookup_with_thaws(RECEIPTS, source=bad)[0])[0]
    assert onchain.source_from(None, ADDR, TX)["error"] == "the transaction wasn't fetched"
    none, _ = _lookup_with_thaws(NONE)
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
    assert ("lists 3 thaws for this address. 1 skipped thaw was not redeemed separately: skipped NIGHT rolls "
            "into the next thaw and is included in its amount, so it is not extra NIGHT. "
            "Allocation: 52,550.493180 NIGHT in all: 1 confirmed (46,832.755610 NIGHT), "
            "1 pending (5,717.737570 NIGHT).") in text
    assert "Nothing is left to redeem" not in text  # the pending thaw isn't redeemed yet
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


# Ticket 9670: three skipped thaws rolled into the fourth, which paid the whole allocation in one transaction.
# The API reports each skipped thaw's NIGHT again in the next thaw's amount (1x, 2x, 3x, 4x of 22,942 NIGHT).
THAWS_9670 = [{"date": "2026-02-26", "amount": "22,942.156802 NIGHT", "status": "skipped", "tx": None},
              {"date": "2026-05-27", "amount": "45,884.313604 NIGHT", "status": "skipped", "tx": None},
              {"date": "2026-08-25", "amount": "68,826.470406 NIGHT", "status": "skipped", "tx": None},
              {"date": "2026-11-23", "amount": "91,768.627209 NIGHT", "status": "confirmed", "tx": TX}]


def test_skipped_thaws_are_not_added_again_and_a_fully_redeemed_schedule_says_so():
    night = {"received": True, "date": "2026-11-29 19:04 UTC", "amount": "91,768.627209 NIGHT", "tx": TX,
             "receipts": 1}
    result = _result(night, _calls(1), thaw_schedule={"ok": True, "thaws": THAWS_9670})
    text = onchain.finding_lines(result, today="2026-12-27")[0]
    assert "229,421" not in text and "137,652" not in text  # never the skipped amounts added up
    assert "3 skipped thaws were not redeemed separately" in text
    assert "Allocation: 91,768.627209 NIGHT in all: 1 confirmed (91,768.627209 NIGHT)." in text
    assert "Nothing is left to redeem: every thaw was redeemed or rolled into a redeemed thaw." in text
    lines = onchain.thaw_lines(result)
    assert lines[1] == ("- 2026-02-26: 22,942.156802 NIGHT, skipped (not redeemed separately: rolled into the "
                        "2026-05-27 thaw, whose amount includes it)")
    assert lines[3].startswith("- 2026-08-25: 68,826.470406 NIGHT, skipped (not redeemed separately: rolled into "
                               "the 2026-11-23 thaw")
    assert lines[4] == f"- 2026-11-23: 91,768.627209 NIGHT, confirmed (tx {TX}, the latest NIGHT receipt)"
    given = onchain.draft_context([result], today="2026-12-27")[0]["redemption_summary"]  # what the models see
    assert "Allocation: 91,768.627209 NIGHT" in given and "Nothing is left to redeem" in given


def test_a_last_skipped_thaw_still_counts():
    thaws = [{"date": "2026-08-25", "amount": "10.000000 NIGHT", "status": "confirmed", "tx": TX},
             {"date": "2026-11-23", "amount": "10.000000 NIGHT", "status": "skipped", "tx": None}]
    result = _result({"received": True, "date": "2026-08-30 10:00 UTC", "amount": "10.000000 NIGHT", "tx": TX,
                      "receipts": 1}, _calls(1), thaw_schedule={"ok": True, "thaws": thaws})
    text = onchain.finding_lines(result, today="2026-12-27")[0]
    assert "lists 2 thaws for this address, 20.000000 NIGHT in all" in text
    assert "Nothing is left to redeem" not in text
    assert onchain.thaw_lines(result)[2].endswith("skipped (no later thaw listed)")


# Known portal issue: a thaw shown as redeemable that was already redeemed (the manual redemption then fails).
def _redeemable(thaws, payouts, complete=True):
    night = {"received": True, "date": "2026-11-29 19:04 UTC", "amount": "10.000000 NIGHT", "tx": TX,
             "receipts": len(payouts), "complete": complete}
    return _result(night, _calls(5), thaw_schedule={"ok": True, "thaws": thaws}, payouts=payouts)


def _pay(tx, units, date="2026-11-29 19:04 UTC"):
    return {"tx": tx, "raw": units, "date": date}


def test_a_redeemable_thaw_already_paid_out_is_the_known_portal_issue():
    thaws = [{"date": "2026-08-25", "amount": "10.000000 NIGHT", "status": "confirmed", "tx": TX},
             {"date": "2026-11-23", "amount": "10.000000 NIGHT", "status": "redeemable", "tx": None}]
    check = onchain.redeemable_check(_redeemable(thaws, [_pay(TX, 10**7), _pay(MID_TX, 10**7)]))
    assert check["state"] == "already_redeemed"
    assert "the portal shows 10.000000 NIGHT as redeemable (2026-11-23)" in check["text"]
    assert f"10.000000 NIGHT on 2026-11-29 19:04 UTC (tx {MID_TX})" in check["text"]  # the payout the schedule lacks
    assert "the whole allocation of 20.000000 NIGHT" in check["text"] and "known portal issue" in check["text"]
    assert "manual redemption will fail and isn't needed" in check["text"]
    lines = onchain.thaw_lines(_redeemable(thaws, [_pay(TX, 10**7), _pay(MID_TX, 10**7)]))
    assert lines[-1] == check["text"]
    summary = onchain.draft_context([_redeemable(thaws, [_pay(TX, 10**7), _pay(MID_TX, 10**7)])])[0]["redemption_summary"]
    assert "Redeemable thaw check" in summary  # the models see it too


def test_an_unlisted_payout_covering_the_redeemable_thaw_counts_even_with_more_to_come():
    thaws = [{"date": "2026-05-27", "amount": "10.000000 NIGHT", "status": "confirmed", "tx": TX},
             {"date": "2026-08-25", "amount": "10.000000 NIGHT", "status": "redeemable", "tx": None},
             {"date": "2027-02-21", "amount": "10.000000 NIGHT", "status": "upcoming", "tx": None}]
    check = onchain.redeemable_check(_redeemable(thaws, [_pay(TX, 10**7), _pay(MID_TX, 10**7)]))
    assert check["state"] == "already_redeemed" and "covers the redeemable amount" in check["text"]


def test_a_redeemable_thaw_not_paid_out_gets_the_manual_steps():
    thaws = [{"date": "2026-08-25", "amount": "10.000000 NIGHT", "status": "confirmed", "tx": TX},
             {"date": "2026-11-23", "amount": "10.000000 NIGHT", "status": "redeemable", "tx": None}]
    check = onchain.redeemable_check(_redeemable(thaws, [_pay(TX, 10**7)]))
    assert check["state"] == "not_paid_out"
    assert "received in all of its transactions: 10.000000 NIGHT" in check["text"]
    assert "the manual redemption steps apply" in check["text"]
    partial = onchain.redeemable_check(_redeemable(thaws, [_pay(TX, 10**7)], complete=False))
    assert "its 20 most recent transactions (older ones weren't read)" in partial["text"]
    nothing = onchain.redeemable_check(_redeemable(thaws, []))
    assert nothing["state"] == "not_paid_out" and "0.000000 NIGHT" in nothing["text"]


def test_no_redeemable_thaw_no_check():
    thaws = [{"date": "2026-11-23", "amount": "10.000000 NIGHT", "status": "confirmed", "tx": TX}]
    assert onchain.redeemable_check(_redeemable(thaws, [_pay(TX, 10**7)])) is None
    assert onchain.redeemable_check(_result({"received": False}, _calls(3))) is None


def test_only_script_paid_receipts_are_redemption_payouts():
    night = {"all_receipts": [_pay(TX, 46832755610), _pay(MID_TX, 5)]}
    details = {TX: PAYOUT,
               MID_TX: {"hash": MID_TX, "inputs": [_utxo(ADDR3, 5)], "outputs": [_utxo(ADDR, 5)]}}
    assert [p["tx"] for p in onchain.redemption_payouts(night, details, ADDR)] == [TX]


def test_a_skipped_thaw_that_a_payout_matches_is_shown_as_redeemed():
    # Ticket 9665: the portal says 2026-06-21 was skipped, but exactly that amount arrived on 2026-06-29.
    thaws = [{"date": "2026-03-23", "amount": "2,229.157256 NIGHT", "status": "confirmed", "tx": TX},
             {"date": "2026-06-21", "amount": "2,229.157256 NIGHT", "status": "skipped", "tx": None},
             {"date": "2026-09-19", "amount": "4,458.314515 NIGHT", "status": "redeemable", "tx": None}]
    result = _redeemable(thaws, [_pay(TX, 2229157256), _pay(MID_TX, 2229157256, "2026-06-29 23:53 UTC"),
                                 _pay(OLD_TX, 2229157259, "2026-09-19 00:00 UTC")])
    lines = onchain.thaw_lines(result)
    assert lines[2] == ("- 2026-06-21: 2,229.157256 NIGHT, skipped (but the chain shows it redeemed: a redemption payout "
                        f"of the same amount on 2026-06-29 23:53 UTC, tx {MID_TX}, which the schedule doesn't list)")
    check = onchain.redeemable_check(result)
    assert check["state"] == "already_redeemed"
    assert "already received 6,687.471771 NIGHT in 3 redemption payouts" in check["text"]
    assert "including 2 payouts the schedule does not list" in check["text"]
    described = onchain.schedule_description(result, "2026-12-28")
    assert "not redeemed separately" not in described  # the chain shows that skipped thaw paid, not rolled over
    assert "lists 3 thaws for this address, 6,687.471771 NIGHT in all" in described
    earlier = _redeemable(thaws, [_pay(MID_TX, 2229157256, "2026-06-01 10:00 UTC")])  # before the thaw: no match
    assert onchain.paid_skipped(earlier) == {}
