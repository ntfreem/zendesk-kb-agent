"""Spec 069: the model's output format (one classified list) and its conversion into the ticket account.
Offline. The real API's acceptance of the exact schema is checked by test_model_format_live.py."""
import asyncio
import copy
import json

import pytest

from ticket_agent import account, model_format, prompts
from ticket_agent.agent import TicketAnalysisAgent

from test_ticket_account import (ADDR, AGENT, TX, ScriptedLLM, bridgebot_note, comment, fact, issue, item, output,
                                 run_check, supplied, ticket, _build, _pass_outputs, CHUNK_TICKET)


def rich_account():
    """An account using every section and every field, with non-default values, several open issues and
    non-Latin text: what the conversion must carry both ways without loss."""
    return output(
        original_issue=issue("i1", "Login fails with error 403", ["c1"]),
        customer_objective={**item("Use the account and get the double charge refunded", ["c1", "c3"],
                                   issues=["i1", "i2"])},
        customer_requests=[{**item("Fix the login", ["c1"], issues=["i1"]), "status": "resolved"},
                           {**item("Refund invoice INV20261234", ["c1"], issues=["i2"]), "status": "open"},
                           {**item("Send a new card", ["c3"]), "status": "superseded"},
                           {**item("Confirm the refund date", ["c5"]), "status": "unclear"}],
        open_issues=[issue("i2", "Invoice INV20261234 charged twice", ["c1"]),
                     issue("i3", "Transfer 送金 not received", ["c5"], relevance="background",
                           said_by="other_end_user")],
        resolved_issues=[{**issue("i1", "Login fails with error 403", ["c1"]),
                          "resolution_basis": "customer_confirmed", "resolution_refs": ["c3"]}],
        current_issue={"text": "Invoice INV20261234 charged twice", "refs": ["c1"], "has_open_issue": True},
        unverified=[item("The bank says the charge was reversed", ["c5"], issues=["i2"])],
        key_facts=[fact("Password reset done", ["c2"], kind="action_taken", said_by="agent",
                        verification="reported_checked", issues=["i1"]),
                   fact(f"Transaction {TX}", ["c4"], kind="transaction_id", said_by="bridgebot_note",
                        verification="ai_note_only", issues=["i3"]),
                   fact("Сумма 12,5 ADA", ["c5"], kind="amount", verification="disputed")],
        provided_by_customer=[supplied(f"Address {ADDR}", ["c5"], verification="established", verified=True,
                                       issues=["i3"]),
                              supplied("Screenshot of the error", ["c1"], issues=["i1"])],
        conflicts=[item("Customer says 12,5 ADA; BridgeBot note says 12 ADA", ["c4", "c5"],
                        said_by="unknown", verification="disputed", issues=["i3"])],
        corrections=[{"text": "Invoice INV20261234, not INV20261243", "earlier_ref": "c1", "later_ref": "c3"}],
        missing_information=[{"text": "The date of the second charge", "why": "Billing needs it to refund",
                              "refs": ["c1"], "issues": ["i2"]}],
        kb_search_query="invoice charged twice refund",
        needs_destination_address=True)


def _validate(value, schema, path="$"):
    """A minimal JSON Schema check (object, array, string, boolean, enum): enough for ACCOUNT_SCHEMA."""
    t = schema.get("type")
    if t == "object":
        assert isinstance(value, dict), path
        assert set(value) == set(schema["properties"]), (path, set(value) ^ set(schema["properties"]))
        for k, sub in schema["properties"].items():
            _validate(value[k], sub, f"{path}.{k}")
    elif t == "array":
        assert isinstance(value, list), path
        for n, v in enumerate(value):
            _validate(v, schema["items"], f"{path}[{n}]")
    elif t == "string":
        assert isinstance(value, str), path
        if "enum" in schema:
            assert value in schema["enum"], (path, value)
    elif t == "boolean":
        assert isinstance(value, bool), path


# ── The schema stays within what the API compiles ──

def _walk(schema):
    yield schema
    for k in ("properties",):
        for v in schema.get(k, {}).values():
            yield from _walk(v)
    if "items" in schema:
        yield from _walk(schema["items"])


def test_output_schema_is_small_and_flat():
    """The API rejected one object type per account list ("compiled grammar is too large"); the classified list
    has three object types, no optional fields and no unions. Growing it needs a new live check."""
    nodes = list(_walk(model_format.OUTPUT_SCHEMA))
    objects = [n for n in nodes if n.get("type") == "object"]
    assert len(objects) == 3
    assert all(set(o["required"]) == set(o["properties"]) and o["additionalProperties"] is False for o in objects)
    assert not any("anyOf" in n or isinstance(n.get("type"), list) for n in nodes)
    assert len(json.dumps(model_format.OUTPUT_SCHEMA)) < 2500


def test_sections_cover_the_account():
    assert set(model_format.SECTIONS) | {"current_issue", "kb_search_query", "needs_destination_address"} \
        == set(prompts.ACCOUNT_SCHEMA["properties"])
    for section, fields in model_format.FIELDS.items():
        props = prompts.ACCOUNT_SCHEMA["properties"][section]
        props = props["items"]["properties"] if props["type"] == "array" else props["properties"]
        mapped = {model_format.LABEL_FIELD.get(section) if f == "label" else
                  model_format.TEXT_FIELD.get(section, "text") if f == "text" else f for f in fields}
        assert mapped | ({"verified"} if section == "provided_by_customer" else set()) == set(props), section
        if section in model_format.LABEL_FIELD:
            assert set(model_format.LABELS[section]) == set(props[model_format.LABEL_FIELD[section]]["enum"])


# ── The conversion preserves all required information ──

def test_round_trip_preserves_every_field():
    acc = rich_account()
    model_out = model_format.from_account(acc)
    _validate(model_out, model_format.OUTPUT_SCHEMA)
    back, records = model_format.to_account(model_out)
    assert records == []
    assert back == acc
    _validate(back, prompts.ACCOUNT_SCHEMA)
    assert model_format.from_account(back) == model_out  # stable both ways


def test_order_within_each_section_is_kept():
    acc = rich_account()
    back, _ = model_format.to_account(model_format.from_account(acc))
    assert [r["text"] for r in back["customer_requests"]] == [r["text"] for r in acc["customer_requests"]]
    assert [i["id"] for i in back["open_issues"]] == ["i2", "i3"]
    # Sections can come in any order in the model's list; each keeps its items' own order.
    out = model_format.from_account(acc)
    out["items"] = [i for i in out["items"] if i["section"] == "key_facts"] + \
        [i for i in out["items"][::-1] if i["section"] == "missing_information"] + \
        [i for i in out["items"] if i["section"] not in ("key_facts", "missing_information")]
    moved, _ = model_format.to_account(out)
    assert moved == acc
    out["items"].reverse()  # reversing the whole list reverses each section, and nothing else
    reversed_, _ = model_format.to_account(out)
    assert all(reversed_[p] == acc[p][::-1] for p in model_format.LISTS)


def test_checked_account_is_the_same_from_either_format():
    """account.check() sees the same account whether the model wrote the classified list or the account itself."""
    t = ticket(comment(1, "Login fails with error 403 and invoice INV20261234 is charged twice."),
               comment(2, "I reset your password.", AGENT, role="agent"),
               comment(3, "Login works now. It's INV20261234, not INV20261243."),
               bridgebot_note(4, f"Transaction {TX}: 12 ADA."),
               comment(5, f"The bank says it was reversed; 12,5 ADA to {ADDR}. 送金 Сумма"))
    direct, direct_checks = run_check(t, copy.deepcopy(rich_account()))
    converted, records = model_format.to_account(model_format.from_account(rich_account()))
    via, via_checks = run_check(t, converted)
    assert records == [] and via == direct and via_checks == direct_checks


# ── Nothing unknown, invalid or unsupported is discarded silently ──

def _one(section, **fields):
    base = {"section": section, **copy.deepcopy(model_format._EMPTY), **model_format.ATTR_DEFAULT,
            "text": "something", "refs": ["c1"]}
    base.update(fields)
    return {"items": [base], "current_issue": {"text": "", "refs": [], "has_open_issue": False},
            "kb_search_query": "", "needs_destination_address": False}


def test_enum_capitalisation_is_accepted():
    acc, records = model_format.to_account(_one("Open_Issues", id="i1", said_by="Customer",
                                                verification="Stated", relevance="Current"))
    assert records == [] and acc["open_issues"][0]["said_by"] == "customer"
    acc, records = model_format.to_account(_one("customer_requests", label="Open"))
    assert records == [] and acc["customer_requests"][0]["status"] == "open"


def test_unknown_section_is_kept_as_unsupported_and_recorded():
    acc, records = model_format.to_account(_one("next_steps", text="Call the bank"))
    assert acc["unverified"][0]["text"] == "Call the bank" and acc["unverified"][0]["verification"] == "unsupported"
    assert records[0]["reason"].startswith("unknown section") and records[0]["section"] == "next_steps"


def test_invalid_labels_claim_nothing_and_are_recorded():
    acc, records = model_format.to_account(_one("customer_requests", label="date"))
    assert acc["customer_requests"][0]["status"] == "unclear" and records[0]["field"] == "status"
    acc, records = model_format.to_account(_one("key_facts", label="open"))
    assert acc["key_facts"][0]["kind"] == "detail" and records[0]["field"] == "kind"
    # A resolution with no valid basis stays open as unconfirmed once checked.
    acc, records = model_format.to_account(_one("resolved_issues", id="i1", label="", resolution_refs=["c2"]))
    assert acc["resolved_issues"][0]["resolution_basis"] == "" and records[0]["field"] == "resolution_basis"
    t = ticket(comment(1, "It fails."), comment(2, "Fixed it.", AGENT, role="agent"))
    checked, checks = run_check(t, acc)
    assert not checked["resolved_issues"] and checked["open_issues"][0]["resolution"] == "unconfirmed"


def test_unknown_attribute_values_are_defaulted_and_recorded():
    acc, records = model_format.to_account(_one("key_facts", label="detail", said_by="the bank"))
    assert acc["key_facts"][0]["said_by"] == "unknown"
    assert records == [{"item": 0, "section": "key_facts", "field": "said_by", "value": "the bank",
                        "reason": "unknown value, set to unknown", "text": "something"}]


def test_fields_a_section_does_not_use_are_recorded():
    acc, records = model_format.to_account(_one("key_facts", label="detail", why="because", id="i9",
                                                resolution_refs=["c2"], earlier_ref="c1"))
    assert {r["field"] for r in records} == {"why", "id", "resolution_refs", "earlier_ref"}
    assert all(r["reason"] == "field not used by this section" for r in records)
    # A correction's refs that repeat its earlier_ref and later_ref are not a loss; others are recorded.
    acc, records = model_format.to_account(_one("corrections", earlier_ref="c1", later_ref="c2", refs=["c1", "c2"]))
    assert records == [] and acc["corrections"][0] == {"text": "something", "earlier_ref": "c1", "later_ref": "c2"}
    acc, records = model_format.to_account(_one("corrections", earlier_ref="c1", later_ref="c2", refs=["c3"]))
    assert records[0]["field"] == "refs" and records[0]["value"] == "['c3']"


def test_second_single_is_recorded_not_dropped():
    out = _one("original_issue", id="i1", text="First problem")
    out["items"].append({**out["items"][0], "text": "Another first problem", "refs": ["c2"]})
    acc, records = model_format.to_account(out)
    assert acc["original_issue"]["text"] == "First problem"
    assert records == [{"item": 1, "section": "original_issue", "reason": "second item for a single section",
                        "text": "Another first problem", "refs": ["c2"]}]


def test_non_object_item_is_recorded():
    out = _one("unverified")
    out["items"].append("a bare string")
    _, records = model_format.to_account(out)
    assert records == [{"item": 1, "reason": "not an object", "value": "a bare string"}]


def test_account_shaped_output_passes_through():
    acc = rich_account()
    back, records = model_format.to_account(copy.deepcopy(acc))
    assert back == acc and records == []


# ── In the agent: one call per chunk, records in account_checks ──

class FormatLLM(ScriptedLLM):
    """The scripted outputs, written in the model format as the real model writes them."""

    async def complete(self, model, system, user, schema=None):
        assert schema is model_format.OUTPUT_SCHEMA
        out = await super().complete(model, system, user, schema)
        out["data"] = model_format.from_account(out["data"])
        return out


def test_chunked_build_in_model_format_matches_account_format():
    by_format, passes, _, _ = _build(FormatLLM(_pass_outputs()), CHUNK_TICKET, 700)
    by_account, _, _, _ = _build(ScriptedLLM(_pass_outputs()), CHUNK_TICKET, 700)
    assert len(passes) == 3  # one model call per chunk
    assert by_format == by_account
    assert by_format["account_checks"]["conversion"] == []
    carried = passes[1]["user"].split("(JSON):\n", 1)[1].split("\n\n<ticket_comments>")[0]
    assert json.loads(carried)["items"] and '"sources"' not in carried  # carried in the model's own format


def test_conversion_records_from_every_chunk_reach_account_checks():
    outs = [model_format.from_account(o) for o in _pass_outputs()]
    outs[0]["items"].append(_one("next_steps", text="Chase billing")["items"][0])
    outs[2]["items"] = [i for i in outs[2]["items"] if i["section"] != "original_issue"] + \
        [_one("original_issue", id="i1", text=t)["items"][0] for t in ("Origin", "Duplicate origin")]
    acc, passes, _, _ = _build(ScriptedLLM(outs), CHUNK_TICKET, 700)
    conv = acc["account_checks"]["conversion"]
    assert [(r["chunk"], r["reason"][:14]) for r in conv] == [(1, "unknown sectio"), (3, "second item fo")]


@pytest.mark.xfail(strict=True, reason="Known gap in account.preserve (spec 069, reported for approval): a carried "
                   "item counts as kept when any later item cites the same comment, so a second claim from that "
                   "comment can be dropped by a later chunk without being restored or recorded.")
def test_claim_sharing_a_comment_is_not_lost_between_chunks():
    prev = output(unverified=[item("The bank reversed the charge", ["c1"]), item("The card expired in May", ["c1"])])
    new = output(unverified=[item("The bank reversed the charge", ["c1"])])
    data, changes = account.preserve(account.normalize_shape(prev), new, {"c1", "c2"})
    assert any(u["text"] == "The card expired in May" for u in data["unverified"]) and changes


def test_prompt_describes_the_format():
    for word in ("items", "section", "label", "resolution_refs", "earlier_ref", "missing_information"):
        assert word in prompts.UNDERSTANDING_SYSTEM
    assert "verified is true only" not in prompts.UNDERSTANDING_SYSTEM  # derived in code now
