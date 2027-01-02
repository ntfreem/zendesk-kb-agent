"""Spec 069: the model's output format, kept apart from the ticket account.

The ticket account (prompts.ACCOUNT_SCHEMA, account.py) is the internal structure every consumer reads. The model
doesn't write it directly: a schema with one object type per account list compiles into a grammar larger than the
API accepts (HTTP 400 "The compiled grammar is too large"). So the model writes one classified list, every item
tagged with the account section it belongs to, and this module converts it deterministically:

- to_account(): model output -> account structure (ACCOUNT_SCHEMA), before account.check();
- from_account(): account -> model format, for the account carried into the next chunk of a long thread.

Each section's classification has its own field, with only its own values: a request's status, a fact's kind, a
resolved issue's resolution_basis. Each is checked on its own; a value is never moved from one field to another.

Nothing is dropped silently: a value the account can't hold (an unknown section, an empty or unknown
classification, a field the section doesn't use, a second original issue) is recorded in the conversion records, which the agent keeps in
account_checks["conversion"]. Item order within each section is kept, so the thread's chronology is too.
"""
import copy

from . import prompts

S = {"type": "string"}
REFS = {"type": "array", "items": S}

# The account sections, in the order the model lists them. Names are the account's own field names.
SINGLES = ("original_issue", "customer_objective")
LISTS = ("customer_requests", "open_issues", "resolved_issues", "key_facts", "provided_by_customer", "unverified",
         "conflicts", "corrections", "missing_information")
SECTIONS = SINGLES + LISTS

# The three classifications, each its own field with its own values (spec 069, separate fields), used by one section.
CLASS_FIELDS = {"status": ("resolved", "open", "superseded", "unclear"),
                "kind": ("transaction_id", "identifier", "asset", "amount", "date", "error", "action_taken", "outcome",
                         "correction", "detail"),
                "resolution_basis": ("customer_confirmed", "agent_reported_done")}
CLASS_SECTION = {"status": "customer_requests", "kind": "key_facts", "resolution_basis": "resolved_issues"}
# An empty or unknown value becomes one that claims nothing: an unclear request, a plain detail, or a resolution
# with no basis (which account.check() then keeps open as "resolution unconfirmed").
CLASS_DEFAULT = {"status": "unclear", "kind": "detail", "resolution_basis": ""}
ATTR_VALUES = {"said_by": tuple(prompts.SOURCES), "verification": tuple(prompts.VERIFICATION),
               "relevance": ("current", "background")}
ATTR_DEFAULT = {"said_by": "unknown", "verification": "stated", "relevance": "current"}

# Which item fields each section keeps in the account (text is renamed where the account names it differently).
TEXT_FIELD = {"key_facts": "fact", "provided_by_customer": "item"}
_ATTRS = tuple(ATTR_VALUES)
FIELDS = {
    "original_issue": ("id", "text", "refs") + _ATTRS,
    "customer_objective": ("text", "refs", "issues") + _ATTRS,
    "customer_requests": ("text", "refs", "issues", "status") + _ATTRS,
    "open_issues": ("id", "text", "refs") + _ATTRS,
    "resolved_issues": ("id", "text", "refs", "resolution_basis", "resolution_refs") + _ATTRS,
    "key_facts": ("text", "refs", "issues", "kind") + _ATTRS,
    "provided_by_customer": ("text", "refs", "issues") + _ATTRS,
    "unverified": ("text", "refs", "issues") + _ATTRS,
    "conflicts": ("text", "refs", "issues") + _ATTRS,
    "corrections": ("text", "earlier_ref", "later_ref"),
    "missing_information": ("text", "why", "refs", "issues"),
}
# Every item in the model format has every field; a field its section doesn't use is empty.
# claims: the carried claim ids an item continues, corrects or disputes (spec 069, claim identity); every section.
ITEM_FIELDS = ("section", "claims", "id", "text", "refs", "issues", "status", "kind", "resolution_basis",
               "resolution_refs", "why", "earlier_ref", "later_ref") + _ATTRS
_EMPTY = {"claims": [], "id": "", "text": "", "refs": [], "issues": [], "status": "", "kind": "", "resolution_basis": "",
          "resolution_refs": [], "why": "", "earlier_ref": "", "later_ref": ""}


def _obj(props: dict) -> dict:
    return {"type": "object", "additionalProperties": False, "required": list(props), "properties": props}


OUTPUT_SCHEMA = _obj({
    "items": {"type": "array", "items": _obj({
        "section": {"type": "string", "enum": list(SECTIONS)},
        "claims": REFS,
        "id": S, "text": S, "refs": REFS, "issues": REFS,
        **{k: {"type": "string", "enum": [""] + list(v)} for k, v in CLASS_FIELDS.items()},
        "resolution_refs": REFS, "why": S, "earlier_ref": S, "later_ref": S,
        **{k: {"type": "string", "enum": list(v)} for k, v in ATTR_VALUES.items()},
    })},
    "current_issue": _obj({"text": S, "refs": REFS, "has_open_issue": {"type": "boolean"}}),
    "kb_search_query": S,
    "needs_destination_address": {"type": "boolean"},
})


def is_model_format(data) -> bool:
    return isinstance(data, dict) and isinstance(data.get("items"), list)


def _pick(value, allowed: tuple):
    """The allowed value matching case-insensitively (enum capitalisation isn't guaranteed), or None."""
    if not isinstance(value, str):
        return None
    return next((a for a in allowed if a.lower() == value.strip().lower()), None)


def _strs(value) -> list:
    return [str(v) for v in value] if isinstance(value, list) else []


def _short(text) -> str:
    return str(text or "")[:160]


def to_account(data: dict) -> tuple[dict, list[dict]]:
    """The model's classified list as the account structure, and the records of anything the account couldn't hold.
    Output in the account structure already (older outputs, scripted tests) passes through unchanged."""
    if not is_model_format(data):
        return copy.deepcopy(data or {}), []
    records: list[dict] = []
    account = copy.deepcopy(prompts.EMPTY_UNDERSTANDING)
    for k in ("current_issue", "kb_search_query", "needs_destination_address"):
        if k in data:
            account[k] = copy.deepcopy(data[k])
    seen_single = set()
    for n, raw in enumerate(data["items"]):
        if not isinstance(raw, dict):
            records.append({"item": n, "reason": "not an object", "value": _short(raw)})
            continue
        given = raw.get("section")
        section = _pick(given, SECTIONS)
        if section is None:
            # Kept as an unverified claim rather than placed in a list it may not belong to.
            records.append({"item": n, "section": given, "reason": "unknown section, kept as unverified",
                            "text": _short(raw.get("text"))})
            section = "unverified"
            raw = {**raw, "verification": "unsupported"}
        item = {}
        for field in FIELDS[section]:
            value = raw.get(field, _EMPTY.get(field))
            if field in ATTR_VALUES:
                picked = _pick(value, ATTR_VALUES[field])
                if picked is None:
                    records.append({"item": n, "section": section, "field": field, "value": _short(value),
                                    "reason": f"unknown value, set to {ATTR_DEFAULT[field]}",
                                    "text": _short(raw.get("text"))})
                    picked = ATTR_DEFAULT[field]
                item[field] = picked
            elif field in CLASS_FIELDS:
                # Checked on its own field only: another classification field's value never stands in for it.
                picked = _pick(value, CLASS_FIELDS[field]) if value else None
                if picked is None:
                    picked = CLASS_DEFAULT[field]
                    records.append({"item": n, "section": section, "field": field, "value": _short(value),
                                    "reason": ("empty" if not value else f"not a {field}")
                                    + (f", set to {picked}" if picked else ", left empty"),
                                    "text": _short(raw.get("text"))})
                item[field] = picked
            elif field == "text":
                item[TEXT_FIELD.get(section, "text")] = str(value or "")
            elif field in ("refs", "issues", "resolution_refs"):
                item[field] = _strs(value)
            else:
                item[field] = str(value or "")
        # A value in a field this section doesn't use is recorded, not dropped unseen.
        for field in ITEM_FIELDS:
            if field in ("section", "claims") or field in FIELDS[section] or field in ATTR_VALUES:
                continue
            value = raw.get(field)
            if field == "refs" and section == "corrections":
                value = [r for r in _strs(value) if r not in (item["earlier_ref"], item["later_ref"])]
            if value:
                records.append({"item": n, "section": section, "field": field, "value": _short(value),
                                "reason": "field not used by this section", "text": _short(raw.get("text"))})
        # Links to carried claims, resolved by account.preserve(); the account itself keeps one claim id per item.
        if _strs(raw.get("claims")):
            item["claims"] = _strs(raw.get("claims"))
        if section == "provided_by_customer":
            item["verified"] = item["verification"] in ("reported_checked", "established")
        if section in SINGLES:
            if section in seen_single:
                records.append({"item": n, "section": section, "reason": "second item for a single section",
                                "text": _short(raw.get("text")), "refs": item["refs"]})
                continue
            seen_single.add(section)
            account[section] = item
        else:
            account[section].append(item)
    return account, records


def from_account(account: dict) -> dict:
    """An account (as account.model_view() gives it) in the model's format: the carried account of a long thread."""
    items = []
    for section in SECTIONS:
        parts = [account.get(section)] if section in SINGLES else account.get(section) or []
        for item in parts:
            if not isinstance(item, dict):
                continue
            if section in SINGLES and not (item.get("text") or item.get("refs")):
                continue  # an empty single is simply absent
            out = {"section": section, **copy.deepcopy(_EMPTY), **ATTR_DEFAULT,
                   "claims": list(item.get("claims") or ([item["claim"]] if item.get("claim") else []))}
            for field in FIELDS[section]:
                if field in CLASS_FIELDS:
                    out[field] = item.get(field) or ""
                elif field == "text":
                    out["text"] = item.get(TEXT_FIELD.get(section, "text")) or ""
                else:
                    out[field] = copy.deepcopy(item.get(field, out[field]))
            items.append({k: out[k] for k in ITEM_FIELDS})
    current = account.get("current_issue") or {}
    return {"items": items,
            "current_issue": {"text": current.get("text") or "", "refs": list(current.get("refs") or []),
                              "has_open_issue": bool(current.get("has_open_issue"))},
            "kb_search_query": account.get("kb_search_query") or "",
            "needs_destination_address": bool(account.get("needs_destination_address"))}
