"""Spec 069, claim identity across chunks (AT21-AT31, amendments A1 and A2). Offline: the model's output is scripted.

A carried claim is continued, changed or lost by its claim id; a shared comment reference proves nothing."""
import copy
import json

from ticket_agent import account, model_format

from test_ticket_account import (AGENT, CHUNK_TICKET, ScriptedLLM, _build, _pass_outputs, comment, fact, issue,
                                 item, output, run_check, supplied, ticket)

VALID = {"c1", "c2", "c3", "c4", "c5", "c6"}


def carried(**parts):
    """An account as a previous chunk leaves it: normalised, with claim ids k1, k2, ... assigned."""
    acc = account.normalize_shape(output(**parts))
    account.assign_claims(acc)
    return acc


def step(prev, **parts):
    """The next chunk's output (items link carried claims with claims=[...]), through preserve()."""
    return account.preserve(copy.deepcopy(prev), output(**parts), VALID)


def linked(x, *claims):
    return {**x, "claims": list(claims)}


def outcomes(records):
    return {(r["claim"], r["outcome"]) for r in records}


# ── AT21: two claims from one comment; the next chunk keeps one ──

def test_at21_second_claim_from_the_same_comment_is_restored():
    prev = carried(unverified=[item("The bank reversed the charge", ["c1"]), item("The card expired in May", ["c1"])])
    assert [u["claim"] for u in prev["unverified"]] == ["k1", "k2"]
    new, records = step(prev, unverified=[linked(item("The bank reversed the charge", ["c1"]), "k1")])
    assert [u["text"] for u in new["unverified"]] == ["The bank reversed the charge", "The card expired in May"]
    assert new["unverified"][1]["restored"] is True and new["unverified"][1]["claim"] == "k2"
    assert outcomes(records) == {("k2", "lost")}


def test_at21_without_links_a_shared_comment_keeps_nothing():
    prev = carried(key_facts=[fact("Paid 12 ADA", ["c1"]), fact("Paid on 3 May", ["c1"])])
    new, records = step(prev, key_facts=[fact("A payment was made", ["c1"])])  # new text, no links
    assert outcomes(records) == {("k1", "lost"), ("k2", "lost")}
    assert [f["fact"] for f in new["key_facts"]] == ["A payment was made", "Paid 12 ADA", "Paid on 3 May"]


# ── AT22: reworded under its kept id ──

def test_at22_reworded_claim_is_continued_not_duplicated():
    prev = carried(key_facts=[fact("Customer paid 12 ADA", ["c1"])])
    new, records = step(prev, key_facts=[linked(fact("The customer sent 12 ADA", ["c1"]), "k1")])
    assert len(new["key_facts"]) == 1 and new["key_facts"][0]["claim"] == "k1"
    assert not new["key_facts"][0].get("restored")
    assert outcomes(records) == {("k1", "kept")}


# ── AT23: two claims combined into one item ──

def test_at23_combined_claims_are_both_continued():
    prev = carried(key_facts=[fact("Paid 12 ADA", ["c1"]), fact("Paid on 3 May", ["c2"])])
    new, records = step(prev, key_facts=[linked(fact("Paid 12 ADA on 3 May", ["c1"]), "k1", "k2")])
    f = new["key_facts"]
    assert len(f) == 1 and f[0]["claim"] == "k1" and f[0]["refs"] == ["c1", "c2"]  # refs united
    assert ("k2", "consolidated") in outcomes(records) and ("k2", "refs_restored") in outcomes(records)
    assert [p["claim"] for p in f[0]["previous"]] == ["k1", "k2"]


# ── AT24: corrections ──

def test_at24_correction_listing_a_claim_changes_it():
    prev = carried(key_facts=[fact("Size S requested", ["c4"])])
    new, records = step(prev, corrections=[linked({"text": "Size L, not S", "earlier_ref": "c4", "later_ref": "c6"},
                                                  "k1")])
    assert not new["key_facts"] and outcomes(records) == {("k1", "changed")}
    assert new["corrections"][0]["previous"] == [{"claim": "k1", "part": "key_facts", "text": "Size S requested",
                                                  "refs": ["c4"]}]


def test_at24_correction_of_one_claim_leaves_the_others_of_its_comment():
    prev = carried(key_facts=[fact("Size S requested", ["c4"]), fact("Colour blue requested", ["c4"])])
    new, records = step(prev, corrections=[linked({"text": "Size L, not S", "earlier_ref": "c4", "later_ref": "c6"},
                                                  "k1")])
    assert outcomes(records) == {("k1", "changed"), ("k2", "lost")}
    assert [f["fact"] for f in new["key_facts"]] == ["Colour blue requested"]
    assert new["key_facts"][0]["relevance"] == "current"  # A2: not background because c4 was corrected


def test_at24_correction_citing_the_comment_without_the_id_restores_unchanged():
    prev = carried(key_facts=[fact("Size S requested", ["c4"])])
    new, records = step(prev, corrections=[{"text": "Size L, not S", "earlier_ref": "c4", "later_ref": "c6"}])
    f = new["key_facts"][0]
    assert f["restored"] and f["relevance"] == "current" and f["verification"] == "stated"
    assert "isn't established" in f["restored_note"] and "correction" in f["restored_note"]
    assert outcomes(records) == {("k1", "lost")}


# ── AT25: superseded and resolved keep their id and never come back as open ──

def test_at25_superseded_request_and_resolved_issue_keep_their_ids():
    prev = carried(customer_requests=[{**item("Change size to S", ["c4"]), "status": "open"}],
                   open_issues=[issue("i1", "Order not delivered", ["c1"])])
    new, records = step(prev,
                        customer_requests=[linked({**item("Change size to S", ["c4", "c6"]), "status": "superseded"},
                                                  "k1")],
                        resolved_issues=[linked({**issue("i1", "Order not delivered", ["c1"]),
                                                 "resolution_basis": "customer_confirmed",
                                                 "resolution_refs": ["c6"]}, "k2")])
    assert new["customer_requests"][0]["status"] == "superseded" and new["customer_requests"][0]["claim"] == "k1"
    assert new["resolved_issues"][0]["claim"] == "k2" and not new["open_issues"]
    assert records == []


# ── AT26: evidence ──

def test_at26_dropped_refs_of_a_continued_claim_come_back():
    prev = carried(provided_by_customer=[supplied("Screenshot of the error", ["c1", "c3"])])
    new, records = step(prev, provided_by_customer=[linked(supplied("Screenshot of the error", ["c3"]), "k1")])
    assert new["provided_by_customer"][0]["refs"] == ["c3", "c1"]
    assert records == [{"part": "provided_by_customer", "outcome": "refs_restored", "claim": "k1", "refs": ["c1"],
                        "text": "Screenshot of the error"}]


# ── AT27: unknown ids; the text fallback ──

def test_at27_unknown_claim_id_is_recorded_and_ignored():
    prev = carried(unverified=[item("The bank reversed the charge", ["c1"])])
    new, records = step(prev, unverified=[linked(item("The bank reversed the charge", ["c1"]), "k1"),
                                          linked(item("A refund is on its way", ["c2"]), "k9")])
    assert {(r["claim"], r["outcome"]) for r in records} == {("k9", "unknown_claim")}
    assert "claims" not in new["unverified"][1] and not new["unverified"][1].get("claim")


def test_at27_identical_text_without_the_id_is_matched_not_duplicated():
    prev = carried(unverified=[item("The bank reversed the charge", ["c1"])])
    new, records = step(prev, unverified=[item("the bank  reversed the charge", ["c1"])])
    assert len(new["unverified"]) == 1 and new["unverified"][0]["claim"] == "k1"
    assert records[0]["reason"] == "matched by text"
    # Similar but different text never matches.
    new, records = step(prev, unverified=[item("The bank reversed the charges", ["c1"])])
    assert outcomes(records) == {("k1", "lost")} and len(new["unverified"]) == 2


def test_at27_unknown_ids_reach_the_conversion_records():
    outs = [model_format.from_account(o) for o in _pass_outputs()]
    outs[1]["items"][0]["claims"].append("k77")
    acc, passes, _, _ = _build(ScriptedLLM(outs), CHUNK_TICKET, 700)
    conv = acc["account_checks"]["conversion"]
    assert [(r["chunk"], r["claim"], r["outcome"]) for r in conv] == [(2, "k77", "unknown_claim")]
    assert all(r["outcome"] != "unknown_claim" for r in acc["account_checks"]["chunks"])


# ── AT28: ids are deterministic, stable and internal ──

def test_at28_ids_are_deterministic_and_never_reused():
    a = carried(key_facts=[fact("One", ["c1"]), fact("Two", ["c2"])])
    b = carried(key_facts=[fact("One", ["c1"]), fact("Two", ["c2"])])
    assert a == b
    new, _ = step(a, corrections=[linked({"text": "Two, not one", "earlier_ref": "c1", "later_ref": "c2"}, "k1")],
                  key_facts=[linked(fact("Two", ["c2"]), "k2"), fact("Three", ["c3"])])
    account.assign_claims(new)
    # k1 now lives under the correction's previous, so the new items continue from k3, never reusing k1.
    assert new["key_facts"][1]["claim"] == "k3" and new["corrections"][0]["claim"] == "k4"


def test_at28_claim_ids_stay_out_of_the_summary_and_the_draft():
    acc, _, _, _ = _build(ScriptedLLM(_pass_outputs()), CHUNK_TICKET, 700)
    assert "claim" in json.dumps(acc) and "previous" in json.dumps(acc)
    for view in (account.summary_view(acc),
                 account.legacy_view(acc, ("current_issue", "unverified", "provided_by_customer", "conflicts",
                                           "corrections", "key_facts", "resolved_issues"))):
        text = json.dumps(view)
        assert '"claim"' not in text and '"previous"' not in text and "account_checks" not in text


def test_at28_claim_id_written_in_text_is_flagged():
    t = ticket(comment(1, "It failed."))
    _, checks = run_check(t, output(unverified=[item("As k3 says, it failed", ["c1"])]))
    assert [(r["token"], r["kind"], r["text"].strip()) for r in checks["pseudo_refs"]] == [
        ("k3", "claim id", "As k3 says, it failed")]


# ── AT29: the model format carries the links; the schema stays within its limits ──

def test_at29_links_round_trip_through_the_model_format():
    prev = carried(key_facts=[fact("One", ["c1"])])
    out = model_format.from_account(account.model_view(prev))
    assert out["items"][0]["claims"] == ["k1"]
    back, records = model_format.to_account(out)
    assert records == [] and back["key_facts"][0]["claims"] == ["k1"]
    assert "claims" in model_format.OUTPUT_SCHEMA["properties"]["items"]["items"]["required"]


# ── AT30 (A1): a kept id is not proof that the information survived ──

def test_at30_reworded_and_combined_claims_keep_their_content():
    prev = carried(key_facts=[fact("Paid 12 ADA to addr1 wallet", ["c1"]), fact("Paid on 3 May", ["c2"])])
    new, records = step(prev, key_facts=[linked(fact("A payment was made", ["c1"]), "k1", "k2")])
    prev_entries = new["key_facts"][0]["previous"]
    assert [(p["claim"], p["text"], p["refs"]) for p in prev_entries] == [
        ("k1", "Paid 12 ADA to addr1 wallet", ["c1"]), ("k2", "Paid on 3 May", ["c2"])]
    assert ("k1", "kept") in outcomes(records)


def test_at30_identifier_dropped_by_rewording_is_restored():
    prev = carried(open_issues=[issue("i1", "Order ORD12345678 not delivered", ["c1"])])
    new, records = step(prev, open_issues=[linked(issue("i1", "Order not delivered", ["c1"]), "k1")])
    assert any(f.get("restored") and "ORD12345678" in f["fact"] for f in new["key_facts"])
    assert next(r for r in records if r.get("restored_as"))["claim"] == "k1"
    assert new["open_issues"][0]["previous"][0]["text"] == "Order ORD12345678 not delivered"


def test_at30_previous_is_never_sent_back_or_presented_as_current():
    acc, _, _, _ = _build(ScriptedLLM(_pass_outputs()), CHUNK_TICKET, 700)
    assert acc["corrections"][0]["previous"]
    assert "previous" not in json.dumps(account.model_view(acc))
    assert "previous" not in json.dumps(model_format.from_account(account.model_view(acc)))


# ── AT31 (A2): a shared comment never changes another claim's status ──

def test_at31_entries_citing_a_shared_comment_leave_an_unrelated_claim_alone():
    prev = carried(key_facts=[fact("The wallet is Lace", ["c1"])],
                   customer_requests=[{**item("Refund the fee", ["c1"]), "status": "open"}],
                   open_issues=[issue("i1", "Fee charged twice", ["c1"])])
    new, records = step(prev,
                        key_facts=[linked(fact("The wallet is Lace", ["c1"]), "k3")],
                        customer_requests=[linked({**item("Refund the fee", ["c1"]), "status": "open"}, "k1"),
                                           {**item("Cancel the order", ["c1", "c4"]), "status": "superseded"}],
                        resolved_issues=[{**issue("i2", "Login fixed", ["c1"]), "resolution_basis": "customer_confirmed",
                                          "resolution_refs": ["c4"]}],
                        open_issues=[linked(issue("i1", "Fee charged twice", ["c1"]), "k2")],
                        conflicts=[item("The date differs", ["c1", "c2"], said_by="unknown")],
                        corrections=[{"text": "Cardano, not Ethereum", "earlier_ref": "c1", "later_ref": "c4"}])
    assert records == []
    assert new["key_facts"][0]["relevance"] == "current" and new["customer_requests"][0]["status"] == "open"
    assert new["open_issues"][0]["id"] == "i1"
    t = ticket(comment(1, "My Lace wallet paid the fee twice; please refund. It's on Cardano."),
               comment(2, "Date?", AGENT, role="agent"), comment(3, "ok"), comment(4, "Login works, thanks."))
    checked, _ = run_check(t, new)
    assert checked["key_facts"][0]["temporal"] == "current"


def test_at31_dropped_claim_is_restored_unchanged_with_a_note():
    prev = carried(customer_requests=[{**item("Refund the fee", ["c1"]), "status": "open"}],
                   key_facts=[fact("The wallet is Lace", ["c1"], relevance="current")])
    new, _ = step(prev, customer_requests=[{**item("Cancel the order", ["c1", "c4"]), "status": "superseded"}],
                  resolved_issues=[{**issue("i2", "Login fixed", ["c1"]), "resolution_basis": "customer_confirmed",
                                    "resolution_refs": ["c4"]}])
    refund = next(r for r in new["customer_requests"] if r.get("claim") == "k1")
    wallet = new["key_facts"][0]
    assert refund["status"] == "open" and wallet["relevance"] == "current"
    assert "superseded or resolved request" in refund["restored_note"] and "resolved issue" in wallet["restored_note"]


def test_at31_status_change_needs_new_evidence_about_that_claim():
    prev = carried(customer_requests=[{**item("Change size to S", ["c4"]), "status": "open"}],
                   key_facts=[fact("Size S requested", ["c4"])])
    new, records = step(prev,
                        customer_requests=[linked({**item("Change size to S", ["c4"]), "status": "superseded"}, "k1")],
                        key_facts=[linked(fact("Size S requested", ["c4"], relevance="background"), "k2")])
    assert new["customer_requests"][0]["status"] == "open" and new["key_facts"][0]["relevance"] == "current"
    assert {(r["claim"], r["outcome"], r["field"]) for r in records} == {("k1", "uncertain", "status"),
                                                                        ("k2", "uncertain", "relevance")}
    # The same changes citing a new entry about the claim are accepted.
    new, records = step(prev,
                        customer_requests=[linked({**item("Change size to S", ["c4", "c6"]), "status": "superseded"},
                                                  "k1")],
                        key_facts=[linked(fact("Size S requested", ["c4", "c6"], relevance="background"), "k2")])
    assert new["customer_requests"][0]["status"] == "superseded" and new["key_facts"][0]["relevance"] == "background"
    assert records == []


def test_at31_unclear_records_uncertainty_without_new_evidence():
    prev = carried(customer_requests=[{**item("Refund the fee", ["c1"]), "status": "open"}])
    new, records = step(prev, customer_requests=[linked({**item("Refund the fee", ["c1"]), "status": "unclear"}, "k1")])
    assert new["customer_requests"][0]["status"] == "unclear" and records == []
