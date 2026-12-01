# Guard unit tests: supplied identifiers + violation detection + strip (no DB, no network)
from ticket_agent import guard

TX = "a" * 64
COMMENTS = [
    {"ref": "c1", "role": "Customer", "body": f"My tx is {TX}, sent to addr1qxyzabcdefghijklmnopqrstuv"},
    {"ref": "c2", "role": "Agent", "body": f"agent text {'b' * 64}"},
]
UNDERSTANDING = {"provided_by_customer": [{"item": "tx id", "refs": ["c1"]}]}


def supplied():
    return guard.supplied_identifiers(COMMENTS, UNDERSTANDING)


def test_supplied_from_customer_comments_only():
    s = supplied()
    values = [x["value"] for x in s if x["value"]]
    assert TX in values
    assert "b" * 64 not in values  # agent comments ignored
    assert any(x["kind"] == "transaction_id" and x["value"] is None and x["refs"] == ["c1"] for x in s)


def test_supplied_from_provided_by_customer_only():
    s = guard.supplied_identifiers([], UNDERSTANDING)
    assert [x["kind"] for x in s] == ["transaction_id"]


def test_flags_asks():
    s = supplied()
    for sentence in ["Could you please provide the transaction hash?", "Ask the customer for their tx id."]:
        assert guard.violations(sentence, s), sentence


def test_does_not_flag():
    s = supplied()
    for sentence in ["Verify the transaction ID on cardanoscan.",
                     "The customer already provided the transaction ID; please confirm it on the explorer.",
                     "Ask the customer which wallet they used."]:
        assert not guard.violations(sentence, s), sentence


def test_strip_removes_only_violations():
    s = supplied()
    draft = "Verify the transaction ID on cardanoscan. Could you please provide the transaction hash? Thanks."
    v = guard.violations(draft, s)
    out = guard.strip_violations(draft, v)
    assert "provide the transaction hash" not in out and "cardanoscan" in out and "Thanks." in out


def test_value_match_and_no_supplied():
    s = supplied()
    assert guard.violations(f"Please confirm {TX} is correct.", s)
    assert not guard.violations("Could you please provide the transaction hash?", [])


def test_edge_phrasings():
    s = supplied()
    # report-only probes: print results for review
    probes = ["Please send us the hash of the transfer.", "Kindly share your transaction ID.",
              "Can you send the TXID again?", "We need the transaction hash from you.",
              "Please provide your email so we can follow up.", "Ask them to resend the screenshot."]
    for p in probes:
        print("PROBE", bool(guard.violations(p, s)), p)
