"""Spec 069, stage 2: the structured ticket account (AT1-AT17). Offline: the model's output is scripted."""
import asyncio
import copy
import json

from ticket_agent import account, guard, highlights, prompts
from ticket_agent.agent import TicketAnalysisAgent
from ticket_agent.thread import normalize_comments, thread_text

ADDR = "addr1q8w9krzpnttrpm5atqfqf6j2wuchnurqexg2atvhh3mrtyehtv6dk3uy8m8rldzx024u40rupq7l8gfctrrdqxj6e3lqy3u3x6"
TX = "341375bd3302a6f10a2addf18c80ff688aca94a7b075d97424c0f25b60407e38"
CUSTOMER, AGENT = 100, 200


def comment(cid, body, author=CUSTOMER, public=True, role=None, day=1, **extra):
    c = {"id": cid, "author_id": author, "public": public, "body": body,
         "created_at": f"2026-12-{day:02d}T10:00:00Z", **extra}
    if role:
        c["role"] = role
    return c


def bridgebot_note(cid, body, day=1):
    return comment(cid, body, AGENT, False, "agent", day, metadata={"custom": {"bridgebot": {"kind": "summary"}}})


def ticket(*comments, description=None, **extra):
    return {"id": 1, "subject": "Help", "status": "open", "requester_id": CUSTOMER,
            "created_at": "2026-12-01T09:00:00Z", "description": description, "comments": list(comments), **extra}


def item(text, refs, said_by="customer", verification="stated", relevance="current", issues=(), **extra):
    return {"text": text, "refs": list(refs), "said_by": said_by, "verification": verification,
            "relevance": relevance, "issues": list(issues), **extra}


def fact(text, refs, kind="detail", **kw):
    i = item(text, refs, **kw)
    i["fact"] = i.pop("text")
    return {**i, "kind": kind}


def supplied(text, refs, verified=False, **kw):
    i = item(text, refs, **kw)
    i["item"] = i.pop("text")
    return {**i, "verified": verified}


def issue(iid, text, refs, **kw):
    i = item(text, refs, **kw)
    i.pop("issues")
    return {**i, "id": iid}


def output(**parts):
    """A complete model output: the empty account with the given parts."""
    data = copy.deepcopy(prompts.EMPTY_UNDERSTANDING)
    data.update(parts)
    return data


def run_check(t, data):
    comments = normalize_comments(t)
    return account.check(data, comments, thread_text(comments))


# ── AT1: human versus AI note attribution ──

def test_at1_human_vs_ai_note_attribution():
    t = ticket(comment(1, "Where is my NIGHT?"),
               bridgebot_note(2, "Schedule: total 11,145.786283 NIGHT across 4 thaws."),
               comment(3, "★ BridgeBot AI\nOn-chain: 8,916.629027 NIGHT received.", AGENT, False, "agent"),
               comment(4, "I checked the explorer: 500 NIGHT arrived.", AGENT, False, "agent"))
    acc, checks = run_check(t, output(key_facts=[
        fact("The agent gave 11,145.786283 NIGHT", ["c2"], said_by="agent", verification="reported_checked"),
        fact("8,916.629027 NIGHT received", ["c3"], said_by="bridgebot_note"),
        fact("500 NIGHT arrived", ["c4"], said_by="agent", verification="reported_checked")]))
    ai, header, human = acc["key_facts"]
    assert ai["said_by"] == "bridgebot_note" and ai["verification"] == "ai_note_only"
    assert header["said_by"] == "bridgebot_note" and header["verification"] == "ai_note_only"
    assert human["said_by"] == "agent" and human["verification"] == "reported_checked"
    assert [m["model"] for m in checks["attribution"]] == ["agent"]  # the misattribution is recorded
    assert {v["model"] for v in checks["verification"]} == {"reported_checked"}
    assert ai["origin"] == "internal_note" and ai["temporal"] == "current"


# ── AT2 and AT15: current versus historical; historical origin versus current relevance ──

HISTORY = ("Please help me move my tokens.\n\nOn Mon, 8 Dec 2026 at 10:00, Support <help@example.test> wrote:\n"
           f"> We sent your allocation to {ADDR}.\n> Order ref ORD12345678.")


def test_at2_current_vs_historical():
    t = ticket(comment(1, "Please help me move my tokens."), comment(2, "Try another wallet.", AGENT, role="agent"),
               description=HISTORY, via={"channel": "web", "source": {"rel": "follow_up", "from": {"ticket_id": 9}}})
    acc, _ = run_check(t, output(
        key_facts=[fact("Allocation was sent; order ORD12345678", ["chistory"], said_by="agent",
                        relevance="background")],
        customer_requests=[{**item("Move the tokens", ["c1"]), "status": "open"}]))
    hist, req = acc["key_facts"][0], acc["customer_requests"][0]
    assert hist["temporal"] == "historical" and hist["origin"] == "quoted_history"
    assert hist["said_by"] == "agent"  # quoted speaker: the model's reading is kept
    assert req["temporal"] == "current" and req["origin"] == "comment" and req["sources"] == ["customer"]


def test_at2_description_is_current():
    t = ticket(comment(1, "Hello, my order failed."),
               description="Hello, my order ORD12345678 failed with error 42 at checkout.")
    acc, _ = run_check(t, output(original_issue=issue("i1", "Order ORD12345678 failed with error 42", ["cdesc"])))
    o = acc["original_issue"]
    assert o["origin"] == "ticket_description" and o["temporal"] == "current" and o["sources"] == ["customer"]


def test_at15_historical_origin_current_relevance():
    t = ticket(comment(1, "Please help me move my tokens."), description=HISTORY)
    acc, checks = run_check(t, output(provided_by_customer=[
        supplied(f"Destination address {ADDR}", ["chistory"], relevance="current")]))
    p = acc["provided_by_customer"][0]
    assert p["temporal"] == "historical" and p["relevance"] == "current"
    assert not checks["identifiers"]


# ── AT3: several unrelated open issues; V4 consistency ──

def test_at3_multiple_open_issues():
    t = ticket(comment(1, "My login fails."), comment(2, "Also my invoice INV20261234 is wrong.", day=2))
    acc, checks = run_check(t, output(
        open_issues=[issue("i1", "Login fails", ["c1"]), issue("i2", "Invoice INV20261234 wrong", ["c2"])],
        current_issue={"text": "Invoice INV20261234 wrong", "refs": ["c2"], "has_open_issue": True}))
    assert [i["id"] for i in acc["open_issues"]] == ["i1", "i2"]
    assert acc["current_issue"]["has_open_issue"] and not checks["consistency"]


def test_at3_open_side_wins():
    t = ticket(comment(1, "My login fails."))
    acc, checks = run_check(t, output(open_issues=[issue("i1", "Login fails", ["c1"])],
                                      current_issue={"text": "", "refs": [], "has_open_issue": False}))
    assert acc["current_issue"]["has_open_issue"] is True and acc["current_issue"]["text"] == "Login fails"
    assert checks["consistency"][0]["field"] == "has_open_issue"
    acc, checks = run_check(t, output(current_issue={"text": "Login fails", "refs": ["c1"], "has_open_issue": True}))
    assert acc["open_issues"][0]["text"] == "Login fails" and checks["consistency"][0]["field"] == "open_issues"


# ── AT4 and AT5: original versus current problem; customer objective ──

def test_at4_at5_original_current_objective():
    t = ticket(comment(1, "My card is declined."), comment(2, "Forget the card, I paid by bank. Where is it?", day=2))
    acc, checks = run_check(t, output(
        original_issue=issue("i1", "Card declined", ["c1"]),
        customer_objective=item("Complete the purchase", ["c1", "c2"], issues=["i1", "i2"]),
        open_issues=[issue("i2", "Bank payment not shown", ["c2"])],
        customer_requests=[{**item("Fix the card", ["c1"]), "status": "superseded"},
                           {**item("Find the bank payment", ["c2"]), "status": "open"}],
        current_issue={"text": "Bank payment not shown", "refs": ["c2"], "has_open_issue": True}))
    assert acc["original_issue"]["text"] == "Card declined" and acc["current_issue"]["text"] != "Card declined"
    assert acc["customer_objective"]["text"] == "Complete the purchase"
    assert acc["customer_objective"]["issues"] == ["i1", "i2"]  # the original issue's id is a valid link
    assert [r["status"] for r in acc["customer_requests"]] == ["superseded", "open"]
    assert not checks["issue_links"]


# ── AT6: no gender assumptions; participants by role ──

def test_at6_gender_and_participants():
    t = ticket(comment(1, "My redemption failed."), comment(2, "We are looking into it.", AGENT, role="agent"),
               bridgebot_note(3, "Summary of the ticket."))
    acc, checks = run_check(t, output(key_facts=[fact("He says his redemption failed", ["c1"])]))
    assert checks["gendered_language"][0]["words"] == ["he", "his"]
    roles = {p["role"]: p for p in acc["participants"]}
    assert set(roles) == {"Customer", "Agent", "BridgeBot (AI note)"}
    assert all(set(p) == {"role", "authors", "entries", "refs"} for p in acc["participants"])  # no names
    stated = ticket(comment(1, "My wife set up the wallet; she has the seed phrase."))
    _, checks = run_check(stated, output(key_facts=[fact("The customer's wife says she has the seed", ["c1"])]))
    assert not checks["gendered_language"]  # the ticket itself uses the pronoun
    assert "never assume gender" in prompts.SUMMARY_SYSTEM and "gendered pronouns" in prompts.UNDERSTANDING_SYSTEM


# ── AT7: invalid source references ──

def test_at7_invalid_refs():
    t = ticket(comment(1, "Order ORD12345678 missing."), comment(2, "Checking.", AGENT, role="agent"))
    acc, checks = run_check(t, output(
        key_facts=[fact("Order ORD12345678 missing", ["c1", "c999"]),
                   fact("Agent's c11 reply says it shipped", ["c404"], said_by="agent")],
        corrections=[{"text": "x", "earlier_ref": "c77", "later_ref": "c2"}]))
    kept, orphan = acc["key_facts"]
    assert kept["refs"] == ["c1"] and kept["verification"] == "stated"
    assert orphan["refs"] == [] and orphan["verification"] == "unsupported"  # kept, not presented as fact
    bad = {tuple(x["refs"]) for x in checks["invalid_refs"]}
    assert {("c999",), ("c404",), ("c77",)} <= bad
    assert acc["corrections"][0]["earlier_ref"] == ""
    assert [p["token"] for p in checks["pseudo_refs"]] == ["c11"]


# ── AT8: altered technical identifiers ──

def test_at8_altered_identifiers():
    t = ticket(comment(1, f"My tx {TX} to {ADDR} is missing."))
    altered_tx = TX[:10] + ("0" if TX[10] != "0" else "1") + TX[11:]
    altered_addr = ADDR[:-3] + "zzz"
    acc, checks = run_check(t, output(
        provided_by_customer=[supplied(f"Transaction {altered_tx}", ["c1"])],
        key_facts=[fact(f"Address {altered_addr}", ["c1"], kind="identifier"),
                   fact(f"Transaction {TX}", ["c1"], kind="transaction_id")]))
    found = {x["value"]: x["thread_value"] for x in checks["identifiers"]}
    assert found == {altered_tx: TX, altered_addr: ADDR}
    p, a, ok = acc["provided_by_customer"][0], acc["key_facts"][0], acc["key_facts"][1]
    assert p["verification"] == "unsupported" and p["identifier_issues"][0]["thread_value"] == TX
    assert a["verification"] == "unsupported" and ok["verification"] == "stated"  # nothing dropped
    assert len(acc["key_facts"]) == 2 and len(acc["provided_by_customer"]) == 1


# ── AT9: reported versus independently verified ──

def test_at9_reported_vs_established():
    t = ticket(comment(1, f"My address is {ADDR}"),
               comment(2, "I checked the address on the explorer.", AGENT, role="agent", day=2),
               bridgebot_note(3, f"On-chain check: {ADDR} received 500 NIGHT.", day=3))
    acc, checks = run_check(t, output(provided_by_customer=[
        supplied(f"Address {ADDR}", ["c1"], verification="established"),
        supplied("Address checked by the agent", ["c1", "c2"], verification="reported_checked"),
        supplied("Address received 500 NIGHT", ["c3"], verification="established", said_by="bridgebot_note"),
        supplied("Screenshot of the wallet", ["c1"], verification="established")]))
    est, rep, ai, shot = acc["provided_by_customer"]
    assert est["verification"] == "established" and est["verified"] is True  # this system's address check
    assert rep["verification"] == "reported_checked" and rep["verified"] is True
    assert ai["verification"] == "ai_note_only" and ai["verified"] is False  # an AI note is not verification
    assert shot["verification"] == "stated"  # "established" without a system check is downgraded
    assert {(v["model"], v["used"]) for v in checks["verification"]} == {("established", "ai_note_only"),
                                                                       ("established", "stated")}


# ── AT10: preservation across chunks ──

def _long(text):
    return text + " " + "Details follow here. " * 6


CHUNK_TICKET = ticket(
    comment(1, _long("Order ORD12345678 was not delivered."), day=1),
    comment(2, _long("Tracking TRK99887766 shows it in transit."), AGENT, role="agent", day=2),
    comment(3, _long("Sorry, the order is blue, not red."), day=3),
    comment(4, _long("Please also change the size to S."), day=4),
    comment(5, _long("Noted, I will pass it on."), AGENT, role="agent", day=5),
    comment(6, _long("The parcel arrived, all good. Size L in the end.") + " Thanks again." * 8, day=6))


def _pass_outputs():
    """Three scripted passes. After pass 1 the claim ids are r1 k1, i1 k2, f1 k3, the colour correction k4; pass 2
    adds r2 k5 and f3 k6."""
    i1 = issue("i1", "Order ORD12345678 not delivered", ["c1"])
    f1 = fact("Tracking TRK99887766", ["c2"], said_by="agent", kind="identifier")
    k1 = {"text": "Colour blue, not red", "earlier_ref": "c1", "later_ref": "c3"}
    r1 = {**item("Deliver the order", ["c1"]), "status": "open"}
    p1 = output(open_issues=[i1], key_facts=[f1], corrections=[k1], customer_requests=[r1],
                current_issue={"text": i1["text"], "refs": ["c1"], "has_open_issue": True})
    f3 = fact("Size S requested", ["c4"])
    r2 = {**item("Change size to S", ["c4"]), "status": "open"}
    p2 = output(customer_requests=[{**r1, "claims": ["k1"]}, r2], key_facts=[f3],  # loses i1, f1 and k1
                current_issue={"text": "Change size", "refs": ["c4"], "has_open_issue": True})
    resolved = {**issue("i1", "Order delivered", ["c1", "c6"]), "resolution_basis": "customer_confirmed",
                "resolution_refs": ["c6"], "claims": ["k2"]}
    p3 = output(resolved_issues=[resolved], key_facts=[{**f1, "claims": ["k3"]}],  # loses the colour correction again
                corrections=[{"text": "Size L, not S", "earlier_ref": "c4", "later_ref": "c6", "claims": ["k6"]}],
                customer_requests=[{**r1, "status": "resolved", "refs": ["c1", "c6"], "claims": ["k1"]},
                                   {**r2, "status": "superseded", "refs": ["c4", "c6"], "claims": ["k5"]}],
                current_issue={"text": "", "refs": [], "has_open_issue": False})
    return [p1, p2, p3]


class ScriptedLLM:
    def __init__(self, outputs):
        self.outputs, self.users = list(outputs), []

    async def complete(self, model, system, user, schema=None):
        self.users.append(user)
        data = self.outputs.pop(0)
        return {"text": json.dumps(data), "data": copy.deepcopy(data), "usage": {"input_tokens": 1, "output_tokens": 1}}


def _build(llm, t, chunk_chars):
    return asyncio.run(TicketAnalysisAgent.build_understanding(None, llm, "m", t, chunk_chars))


def test_at10_chunk_preservation():
    llm = ScriptedLLM(_pass_outputs())
    acc, passes, _, _ = _build(llm, CHUNK_TICKET, 700)
    assert [p["refs"] for p in passes] == [["c1", "c2", "c3"], ["c4", "c5"], ["c6"]]
    second = passes[1]["chunk_changes"]
    assert {(r["part"], r["claim"], r["outcome"]) for r in second} == {
        ("open_issues", "k2", "lost"), ("key_facts", "k3", "lost"), ("corrections", "k4", "lost")}
    third = {(r["claim"], r["outcome"]) for r in passes[2]["chunk_changes"]}
    assert ("k4", "lost") in third and ("k6", "changed") in third  # f3: corrected by the Size L correction
    moved = next(r for r in passes[2]["chunk_changes"] if r.get("restored_as"))
    assert moved["claim"] == "k2" and "ORD12345678" in moved["reason"]  # resolved, number dropped
    assert any(f.get("restored") and "ORD12345678" in f["fact"] for f in acc["key_facts"])
    assert [c["text"] for c in acc["corrections"]] == ["Size L, not S", "Colour blue, not red"]
    assert acc["corrections"][1]["restored"] is True and acc["corrections"][1]["claim"] == "k4"
    assert "TRK99887766" in json.dumps(acc["key_facts"])
    assert [i["id"] for i in acc["resolved_issues"]] == ["i1"] and not acc["open_issues"]
    assert acc["resolved_issues"][0]["claim"] == "k2"
    assert all(f["fact"] != "Size S requested" for f in acc["key_facts"])  # legitimately corrected, not restored
    assert acc["corrections"][0]["previous"][0]["text"] == "Size S requested"  # but recoverable (A1)
    assert acc["account_checks"]["chunks"] == passes[1]["chunk_changes"] + passes[2]["chunk_changes"]
    carried = llm.users[1].split("(JSON):\n", 1)[1].split("\n\n<ticket_comments>")[0]
    assert '"sources"' not in carried and "account_checks" not in carried  # the model sees its own shape
    items = json.loads(carried)["items"]  # each carried item shows its own claim id
    assert [i["claims"] for i in items] == [["k1"], ["k2"], ["k3"], ["k4"]]


# ── AT11: non-Latin text ──

def test_at11_non_latin():
    t = ticket(comment(1, "订单号ABC12345678已付款，但没有收到。"),
               comment(2, "Номер заказа ZX98765432, оплата прошла.", day=2),
               comment(3, "หมายเลขคำสั่งซื้อ TH55667788 ยังไม่ได้รับ", day=3))
    acc, checks = run_check(t, output(key_facts=[
        fact("订单号 ABC12345678 已付款", ["c1"]), fact("Заказ ZX98765432 оплачен", ["c2"]),
        fact("คำสั่งซื้อ TH55667788", ["c3"]), fact("订单 ABC12345679", ["c1"])]))
    assert [x["value"] for x in checks["identifiers"]] == ["ABC12345679"]  # only the altered one
    assert checks["identifiers"][0]["thread_value"] == "ABC12345678"
    assert all(f["sources"] == ["customer"] and f["temporal"] == "current" for f in acc["key_facts"])
    assert not checks["gendered_language"] and not checks["pseudo_refs"]


# ── AT12: compatibility with existing consumers ──

def test_at12_compatibility():
    t = ticket(comment(1, f"Claim NIGHT to {ADDR}, tx {TX}"))
    comments = normalize_comments(t)
    old = {"customer_requests": [], "resolved_issues": [], "unverified": [], "key_facts": [],
           "current_issue": {"text": "NIGHT claim", "refs": ["c1"], "has_open_issue": True},
           "provided_by_customer": [{"item": "tx id", "refs": ["c1"], "verified": False}],
           "corrections": [], "conflicts": [], "kb_search_query": "NIGHT claim", "needs_destination_address": True}
    acc, _ = account.check(old, comments, thread_text(comments))  # a pre-069 output still works
    assert acc["open_issues"] and acc["extensions"]["needs_destination_address"] is True
    assert TicketAnalysisAgent.kb_query(acc) == "NIGHT claim"
    assert {s["kind"] for s in guard.supplied_identifiers(comments, acc)}
    assert highlights.destination_address(acc, comments)["warning"] is None  # a valid address was given
    legacy = account.legacy_view(acc, ("current_issue", "provided_by_customer", "unverified"))
    assert legacy["provided_by_customer"] == [{"item": "tx id", "refs": ["c1"], "verified": False}]
    assert set(legacy["current_issue"]) == {"text", "refs", "has_open_issue"}


def test_at12_draft_sees_weak_claims_as_unverified():
    t = ticket(comment(1, "Help"), bridgebot_note(2, "Total 11,145.786283 NIGHT."))
    acc, _ = run_check(t, output(key_facts=[fact("Total 11,145.786283 NIGHT", ["c2"], said_by="bridgebot_note")]))
    legacy = account.legacy_view(acc, ("unverified", "key_facts"))
    assert legacy["unverified"] == [{"text": "Total 11,145.786283 NIGHT", "refs": ["c2"]}]
    assert set(legacy["key_facts"][0]) == {"fact", "refs", "kind"}


# ── AT13: unverified claims reach the summary input, labelled ──

def test_at13_unverified_in_summary_input():
    t = ticket(comment(1, "I think I sent 50 ADA."))
    acc, checks = run_check(t, output(unverified=[item("Customer thinks 50 ADA was sent", ["c1"])]))
    acc["account_checks"] = checks

    class Capture:
        async def complete(self, model, system, user, schema=None):
            self.user = json.loads(user)
            return {"text": "ok", "data": None, "usage": {"input_tokens": 1, "output_tokens": 1}}
    llm = Capture()
    asyncio.run(TicketAnalysisAgent.summarize(None, llm, "m", t, acc, {}, None, ""))
    sent = llm.user["ticket_account"]
    assert sent["unverified"][0]["verification"] == "stated" and "account_checks" not in sent
    assert sent["participants"][0]["role"] == "Customer"


# ── AT14: resolution needs ticket evidence ──

def test_at14_resolution_evidence():
    t = ticket(comment(1, "Login fails and my invoice is wrong."),
               comment(2, "Please try clearing your cache.", AGENT, role="agent", day=2),
               bridgebot_note(3, "The invoice issue is resolved.", day=3),
               comment(4, "Thanks, the cache fix worked!", day=4),
               comment(5, "Also my refund REF12345678 never came.", day=5))
    acc, checks = run_check(t, output(
        resolved_issues=[
            {**issue("i1", "Login fixed", ["c1", "c4"]), "resolution_basis": "customer_confirmed",
             "resolution_refs": ["c4"]},
            {**issue("i2", "Invoice resolved", ["c1", "c3"]), "resolution_basis": "agent_reported_done",
             "resolution_refs": ["c3"]},
            {**issue("i3", "Refund sent", ["c5"]), "resolution_basis": "customer_confirmed",
             "resolution_refs": ["c2"]}],
        customer_requests=[{**item("Fix login", ["c1", "c4"]), "issues": ["i1"], "status": "resolved"},
                           {**item("Refund REF12345678", ["c5"]), "issues": ["i3"], "status": "resolved"}],
        current_issue={"text": "", "refs": [], "has_open_issue": False}))
    assert [i["id"] for i in acc["resolved_issues"]] == ["i1"]
    unconfirmed = {i["id"]: i for i in acc["open_issues"]}
    assert set(unconfirmed) == {"i2", "i3"} and all(i["resolution"] == "unconfirmed" for i in unconfirmed.values())
    assert [r["status"] for r in acc["customer_requests"]] == ["resolved", "unclear"]  # uncertainty kept
    assert acc["current_issue"]["has_open_issue"] is True
    assert len([r for r in checks["resolution"] if "issue" in r]) == 2


# ── AT16: deduplication without loss ──

def test_at16_dedup():
    t = ticket(comment(1, "Order ORD12345678 missing."), comment(2, "Still missing: order ORD12345678.", day=2))
    acc, checks = run_check(t, output(
        open_issues=[issue("i1", "Order missing", ["c1"])],
        key_facts=[fact("Order ORD12345678 missing", ["c1"], issues=["i1"]),
                   fact("order  ORD12345678 MISSING", ["c2"], issues=["i1"]),
                   fact("Order ORD12345678 still missing", ["c2"], issues=["i1"])],
        current_issue={"text": "Order missing", "refs": ["c1"], "has_open_issue": True}))
    merged, other = acc["key_facts"]
    assert merged["refs"] == ["c1", "c2"] and merged["issues"] == ["i1"] and merged["dates"]
    assert other["fact"] == "Order ORD12345678 still missing"  # different text is not merged
    assert len(checks["merged"]) == 1


# ── AT17: deterministic processing ──

def test_at17_deterministic():
    t = ticket(comment(1, f"tx {TX}"), bridgebot_note(2, "AI says done."), comment(3, "Thanks, it worked.", day=3))
    data = output(key_facts=[fact(f"tx {TX}", ["c1"]), fact("done", ["c2"], said_by="agent")],
                  resolved_issues=[{**issue("i1", "done", ["c3"]), "resolution_basis": "customer_confirmed",
                                    "resolution_refs": ["c3"]}])
    first = run_check(t, copy.deepcopy(data))
    second = run_check(t, copy.deepcopy(data))
    assert json.dumps(first, sort_keys=True) == json.dumps(second, sort_keys=True)


# ── Amendment 6: consistency of issue classification across runs ──

def test_issue_signature_compares_runs():
    t = ticket(comment(1, "Login fails and my invoice is wrong."), comment(2, "Thanks, login works now.", day=2))
    resolved = {**issue("a", "Login fixed", ["c1", "c2"]), "resolution_basis": "customer_confirmed",
                "resolution_refs": ["c2"]}
    one, _ = run_check(t, output(resolved_issues=[resolved], open_issues=[issue("b", "Invoice wrong", ["c1"])]))
    reworded = copy.deepcopy(resolved) | {"id": "x9", "text": "The login problem is solved"}
    two, _ = run_check(t, output(resolved_issues=[reworded], open_issues=[issue("y", "Wrong invoice", ["c1"])]))
    three, _ = run_check(t, output(open_issues=[issue("z", "Login and invoice", ["c1", "c2"])]))
    assert account.consistency([one, two])["consistent"]  # same classification, other words and ids
    report = account.consistency([one, two, three])
    assert not report["consistent"] and report["counts"] == [(1, 1), (1, 1), (1, 0)]
    assert {d["ref"] for d in report["disagreements"]} == {"c1", "c2"}


# ── Spec 069, issue links: a request is resolved only through the issues it names ──

def _links_ticket():
    return ticket(comment(1, "The reset email never arrives and my 2FA code is rejected. I need my account back."),
                  comment(2, "I sent the reset link manually.", AGENT, role="agent", day=2),
                  comment(3, "Got the reset email and changed my password, thanks. 2FA still rejected.", day=3))


def _links_output(requests, i2=None):
    i1 = {**issue("i1", "Reset email not arriving", ["c1", "c3"]), "resolution_basis": "customer_confirmed",
          "resolution_refs": ["c3"]}
    i2 = i2 or issue("i2", "2FA code rejected", ["c1", "c3"])
    resolved = [i1] + ([i2] if i2.get("resolution_basis") else [])
    return output(open_issues=[] if i2.get("resolution_basis") else [i2], resolved_issues=resolved,
                  customer_requests=requests,
                  current_issue={"text": "2FA code rejected", "refs": ["c3"],
                                 "has_open_issue": not i2.get("resolution_basis")})


def test_resolving_one_issue_does_not_resolve_a_request_involving_others():
    acc, checks = run_check(_links_ticket(), _links_output([
        {**item("Get my account back", ["c1", "c3"], issues=["i1", "i2"]), "status": "resolved"},
        {**item("Send the reset email", ["c1"], issues=["i1"]), "status": "resolved"}]))
    assert [r["status"] for r in acc["customer_requests"]] == ["unclear", "resolved"]
    rec = [r for r in checks["resolution"] if "request" in r]
    assert rec == [{"request": "Get my account back", "issues": ["i1", "i2"], "reason": "issue i2 not resolved",
                    "status": "unclear"}]


def test_a_request_is_resolved_when_every_issue_it_names_is():
    i2 = {**issue("i2", "2FA code rejected", ["c1", "c3"]), "resolution_basis": "customer_confirmed",
          "resolution_refs": ["c3"]}
    acc, checks = run_check(_links_ticket(), _links_output(
        [{**item("Get my account back", ["c1", "c3"], issues=["i1", "i2"]), "status": "resolved"}], i2=i2))
    assert acc["customer_requests"][0]["status"] == "resolved" and not [r for r in checks["resolution"]
                                                                        if "request" in r]


def test_a_shared_comment_never_resolves_a_request():
    """The request cites c3, which resolves i1, but names no issue: that proves nothing, so it is unclear."""
    acc, checks = run_check(_links_ticket(), _links_output(
        [{**item("Get my account back", ["c1", "c3"]), "status": "resolved"}]))
    assert acc["customer_requests"][0]["status"] == "unclear"
    assert [r["reason"] for r in checks["resolution"] if "request" in r] == ["names no issue"]


def test_unsupported_or_unknown_issues_keep_the_request_unclear():
    # i2 claimed resolved on a proposed fix only: it goes back to open as unconfirmed, and so the request is unclear.
    i2 = {**issue("i2", "2FA code rejected", ["c1", "c2"]), "resolution_basis": "customer_confirmed",
          "resolution_refs": ["c2"]}
    acc, checks = run_check(_links_ticket(), _links_output(
        [{**item("Get my account back", ["c1", "c3"], issues=["i1", "i2"]), "status": "resolved"},
         {**item("Close my old account", ["c1"], issues=["i9"]), "status": "resolved"}], i2=i2))
    assert [r["status"] for r in acc["customer_requests"]] == ["unclear", "unclear"]
    assert [r["reason"] for r in checks["resolution"] if "request" in r] == \
        ["issue i2 not resolved", "issue i9 not in the account"]
    assert acc["open_issues"][0]["resolution"] == "unconfirmed"


def test_a_request_status_is_never_raised_by_its_issues():
    i2 = {**issue("i2", "2FA code rejected", ["c1", "c3"]), "resolution_basis": "customer_confirmed",
          "resolution_refs": ["c3"]}
    acc, checks = run_check(_links_ticket(), _links_output(
        [{**item("Get my account back", ["c1", "c3"], issues=["i1", "i2"]), "status": "open"},
         {**item("Explain why 2FA failed", ["c3"], issues=["i2"]), "status": "unclear"}], i2=i2))
    assert [r["status"] for r in acc["customer_requests"]] == ["open", "unclear"]


def test_a_continued_request_is_resolved_by_its_issues_not_by_a_new_comment():
    """Across chunks: A2 keeps a request's old status unless it cites a new entry; a request that names its issues
    is decided by them instead, so it is resolved only when every one of them is."""
    prev = {**copy.deepcopy(prompts.EMPTY_UNDERSTANDING),
            "open_issues": [issue("i1", "Reset email not arriving", ["c1"]), issue("i2", "2FA code rejected", ["c1"])],
            "customer_requests": [{**item("Get my account back", ["c1"], issues=["i1", "i2"]), "status": "open"},
                                  {**item("Send the reset email", ["c1"], issues=["i1"]), "status": "open"}]}
    account.assign_claims(prev)
    k_all, k_one = (r["claim"] for r in prev["customer_requests"])
    new = _links_output([
        {**item("Get my account back", ["c1"], issues=["i1", "i2"]), "status": "resolved", "claims": [k_all]},
        {**item("Send the reset email", ["c1"], issues=["i1"]), "status": "resolved", "claims": [k_one]}])
    new["open_issues"][0]["claims"] = [prev["open_issues"][1]["claim"]]
    new["resolved_issues"][0]["claims"] = [prev["open_issues"][0]["claim"]]
    merged, records = account.preserve(prev, new, {"c1", "c2", "c3"})
    assert not [r for r in records if r.get("field") == "status"]  # not blocked by A2: the issues decide
    acc, checks = run_check(_links_ticket(), merged)
    assert [r["status"] for r in acc["customer_requests"]] == ["unclear", "resolved"]
