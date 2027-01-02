"""Spec 069, stage 2: the structured ticket account, checked and completed in code.

The account's structure is prompts.ACCOUNT_SCHEMA; the model's own output format is converted into it first
(model_format.py), so nothing here depends on how the model writes. This module then, deterministically:
- derives each item's origin, temporal context, dates and sources from stage 1's entry metadata, and the
  participants (roles only), instead of asking the model;
- checks the model's attribution and verification against that metadata (an AI note is never more than
  ai_note_only), and resolution against its evidence (a proposed solution or an AI note doesn't resolve an issue);
- validates refs, in-text pseudo-refs, issue links and technical identifiers;
- merges duplicate items without losing refs or links;
- after each chunk of a long thread, tells accidental loss (restored) from legitimate corrections and supersession.

Nothing is dropped silently: every change is recorded in account_checks.
"""
import copy
import re
from difflib import SequenceMatcher

from . import prompts
from .thread import BRIDGEBOT_NOTE_ROLE, OTHER_END_USER, SYSTEM_AUTHOR

LISTS = ("customer_requests", "open_issues", "resolved_issues", "key_facts", "provided_by_customer", "conflicts",
         "unverified", "missing_information")
SINGLES = ("original_issue", "customer_objective")
ISSUE_PARTS = ("original_issue", "open_issues", "resolved_issues")
TEXT_KEY = {"key_facts": "fact", "provided_by_customer": "item"}
# Added by code; stripped before the account goes back to the model (chunks) or to the unchanged draft step.
DERIVED = ("sources", "origin", "temporal", "dates", "identifier_issues", "restored", "resolution",
           "resolution_note", "previous", "restored_note")
# What each list held before spec 069: the suggested-solution draft keeps receiving exactly this shape.
LEGACY = {"customer_requests": ("text", "refs", "status"), "resolved_issues": ("text", "refs"),
          "unverified": ("text", "refs"), "key_facts": ("fact", "refs", "kind"),
          "provided_by_customer": ("item", "refs", "verified"), "conflicts": ("text", "refs"),
          "corrections": ("text", "earlier_ref", "later_ref")}

CUSTOMER_SOURCES = {"customer", "other_end_user"}
CHECKED = {"reported_checked", "established"}
# Where a carried item may legitimately move to in a later chunk.
SUCCESSORS = {"open_issues": ("open_issues", "resolved_issues"), "unverified": ("unverified", "key_facts",
              "provided_by_customer"), "key_facts": ("key_facts", "unverified", "provided_by_customer"),
              "customer_requests": ("customer_requests",), "resolved_issues": ("resolved_issues",),
              "provided_by_customer": ("provided_by_customer", "key_facts"), "conflicts": ("conflicts",),
              "corrections": ("corrections",)}

_PSEUDO_REF = re.compile(r"\bc\d{1,6}q?\b")
_IDENT = re.compile(r"[A-Za-z0-9](?:[A-Za-z0-9._:/@+\-…]*[A-Za-z0-9])?")
_NUMBERISH = re.compile(r"\d[\d.,:/\-]*\d")  # dates, times, amounts: not identifiers
_ISO_TIME = re.compile(r"\d{4}-\d{2}-\d{2}(?:T[\d:.]+Z?)?")
_REF_TOKEN = re.compile(r"c\d+q?")
_GENDERED = re.compile(r"\b(he|she|his|her|hers|him|himself|herself)\b", re.I)


def text_key(part: str) -> str:
    return TEXT_KEY.get(part, "text")


# ── Entry metadata (stage 1) ──

def entry_meta(c: dict) -> dict:
    """Who wrote an entry, where and when, from stage 1's labels. source None: the text mixes or quotes speakers
    (quoted correspondence, chat transcripts), so only the model can say who said it."""
    if c.get("history"):
        origin, source = "quoted_history", None
    elif c.get("quoted_in"):
        origin, source = "quoted_in_comment", None
    elif c.get("description"):
        origin, source = "ticket_description", "customer"
    else:
        origin = "comment" if c.get("public", True) else "internal_note"
        role = c.get("role") or ""
        if str(c.get("author_id")) == SYSTEM_AUTHOR:
            source = None
        elif role == "Customer":
            source = "customer"
        elif role == OTHER_END_USER:
            source = "other_end_user"
        elif role == BRIDGEBOT_NOTE_ROLE or c.get("bridgebot_header"):
            source = "bridgebot_note"
        elif role.startswith("Agent"):
            source = "agent"
        else:
            source = "unknown"
    return {"origin": origin, "source": source,
            "temporal": "historical" if origin in ("quoted_history", "quoted_in_comment") else "current",
            "date": c.get("created_at"), "lookup_role": c.get("lookup_role"),
            "checked": [a["address"] for a in c.get("address_checks") or [] if a.get("address")]}


def participants(comments: list[dict]) -> list[dict]:
    """The roles taking part, from the thread's own entries: no names, genders or relationships."""
    groups: dict[str, dict] = {}
    for c in comments:
        if c.get("history") or c.get("quoted_in") or c.get("description"):
            continue  # quoted text and the description copy aren't separate participants
        role = c.get("role") or "Unknown"
        if c.get("bridgebot_header"):
            role = "Internal note with a BridgeBot AI header (not confirmed)"
        g = groups.setdefault(role, {"role": role, "authors": set(), "entries": 0, "refs": []})
        g["authors"].add(str(c.get("author_id")))
        g["entries"] += 1
        g["refs"].append(c["ref"])
    return [{**g, "authors": len(g["authors"])} for g in groups.values()]


# ── Identifiers ──

def identifiers(text: str, refs: set) -> list[str]:
    """Technical identifiers in text: hashes, addresses, order and reference numbers, codes mixing letters and
    digits. Dates, times and amounts aren't identifiers; refs are checked separately. ASCII cores only, so text
    around them in any script doesn't count."""
    out = []
    for tok in _IDENT.findall(text or ""):
        if len(tok) < 8 or not any(ch.isdigit() for ch in tok):
            continue
        if _REF_TOKEN.fullmatch(tok) or tok in refs or _ISO_TIME.fullmatch(tok):
            continue
        if not tok.isdigit() and _NUMBERISH.fullmatch(tok):
            continue
        out.append(tok)
    return list(dict.fromkeys(out))


def _nearest(value: str, thread_tokens: set) -> str | None:
    best, score = None, 0.0
    for tok in thread_tokens:
        if abs(len(tok) - len(value)) > 3:
            continue
        r = SequenceMatcher(None, value, tok, autojunk=False).ratio()
        if r > score:
            best, score = tok, r
    return best if score >= 0.8 else None


# ── Shape ──

def _blank_item(part: str) -> dict:
    return copy.deepcopy(prompts.EMPTY_UNDERSTANDING[part])


def normalize_shape(data: dict) -> dict:
    """Every field present with its expected type (older or partial model outputs included)."""
    account = {**copy.deepcopy(prompts.EMPTY_UNDERSTANDING), **{k: v for k, v in (data or {}).items()}}
    for part in LISTS + ("corrections",):
        account[part] = [dict(x) for x in account.get(part) or [] if isinstance(x, dict)]
    for part in SINGLES:
        if not isinstance(account.get(part), dict):
            account[part] = _blank_item(part)
        account[part] = {**_blank_item(part), **account[part]}
    if not isinstance(account.get("current_issue"), dict):
        account["current_issue"] = _blank_item("current_issue")
    account["current_issue"] = {**_blank_item("current_issue"), **account["current_issue"]}
    for part in LISTS:
        for item in account[part]:
            item.setdefault(text_key(part), "")
            item["refs"] = [str(r) for r in item.get("refs") or []]
            if part != "missing_information":
                item.setdefault("said_by", "unknown")
                item.setdefault("verification", "stated")
                item.setdefault("relevance", "current")
            if part not in ("open_issues", "resolved_issues"):
                item["issues"] = [str(i) for i in item.get("issues") or []]
    return account


def model_view(account: dict) -> dict:
    """The account as the model writes it: code-derived fields and checks removed (carried to the next chunk)."""
    out = {k: copy.deepcopy(v) for k, v in account.items() if k not in ("participants", "account_checks",
                                                                         "extensions")}
    for part in LISTS + SINGLES + ("corrections",):
        items = [out[part]] if part in SINGLES else out[part]
        for item in items:
            for key in DERIVED:
                item.pop(key, None)
    return out


def summary_view(account: dict) -> dict:
    """The account as the summary reads it: no code checks, and no claim ids or earlier wording (spec 069, claim
    identity), so neither can appear in a customer-facing text or be presented as current."""
    out = {k: copy.deepcopy(v) for k, v in account.items() if k != "account_checks"}
    for part in LISTS + SINGLES + ("corrections",):
        items = [out.get(part) or {}] if part in SINGLES else out.get(part) or []
        for item in items:
            item.pop("claim", None)
            item.pop("previous", None)
    return out


WEAK = {"ai_note_only", "disputed", "unsupported"}


def legacy_view(account: dict, keys: tuple) -> dict:
    """The fields the suggested-solution draft read before spec 069, in their old shape. Claims the one-place rule
    now keeps in key_facts or provided_by_customer with a weak verification are listed under unverified as well,
    as the draft saw them before."""
    out = {}
    for k in keys:
        v = account.get(k)
        if k in LEGACY:
            out[k] = [{f: item.get(f) for f in LEGACY[k]} for item in v or []]
            if k == "unverified":
                out[k] += [{"text": item.get(text_key(p)) or "", "refs": item.get("refs") or []}
                           for p in ("key_facts", "provided_by_customer") for item in account.get(p) or []
                           if item.get("verification") in WEAK]
        elif k == "current_issue":
            out[k] = {f: (v or {}).get(f) for f in ("text", "refs", "has_open_issue")}
        else:
            out[k] = v
    return out


def _items(account: dict):
    """(part, item) for every item that carries refs and attributes."""
    for part in SINGLES:
        yield part, account[part]
    for part in LISTS:
        for item in account[part]:
            yield part, item


def _text(part: str, item: dict) -> str:
    return " ".join(str(item.get(k) or "") for k in (text_key(part), "why"))


# ── The checks ──

def check(data: dict, comments: list[dict], thread: str) -> tuple[dict, dict]:
    """The model's account, completed and checked. Returns (account, checks)."""
    account = normalize_shape(data)
    for _, item in _claim_items(account):
        item.pop("claims", None)  # links to carried claims are resolved by preserve()
    meta = {c["ref"]: entry_meta(c) for c in comments}
    valid = set(meta)
    checks = {k: [] for k in ("invalid_refs", "pseudo_refs", "identifiers", "attribution", "verification",
                              "resolution", "consistency", "issue_links", "merged", "gendered_language")}
    thread_tokens = set(_IDENT.findall(thread or ""))

    # V1: refs must name entries of this ticket.
    for part, item in _items(account):
        bad = [r for r in item["refs"] if r not in valid]
        if bad:
            checks["invalid_refs"].append({"part": part, "text": _text(part, item)[:160], "refs": bad})
            item["refs"] = [r for r in item["refs"] if r in valid]
        if not item["refs"] and part != "missing_information" and _text(part, item).strip():
            if not bad:
                checks["invalid_refs"].append({"part": part, "text": _text(part, item)[:160], "refs": [],
                                               "reason": "no refs"})
            item["verification"] = "unsupported"  # kept, but not presented as fact
        if part == "resolved_issues":
            rbad = [r for r in item.get("resolution_refs") or [] if r not in valid]
            if rbad:
                checks["invalid_refs"].append({"part": "resolution_refs", "text": item["text"][:160], "refs": rbad})
            item["resolution_refs"] = [r for r in item.get("resolution_refs") or [] if r in valid]
    current = account["current_issue"]
    if any(r not in valid for r in current.get("refs") or []):
        checks["invalid_refs"].append({"part": "current_issue", "text": current["text"][:160],
                                       "refs": [r for r in current["refs"] if r not in valid]})
        current["refs"] = [r for r in current["refs"] if r in valid]
    for corr in account["corrections"]:
        for side in ("earlier_ref", "later_ref"):
            if corr.get(side) and corr[side] not in valid:
                checks["invalid_refs"].append({"part": f"corrections.{side}", "text": corr.get("text", "")[:160],
                                               "refs": [corr[side]]})
                corr[side] = ""

    # V2: refs or comment numbers written into the text.
    def scan(part, text):
        for tok in dict.fromkeys(_PSEUDO_REF.findall(text or "")):
            if tok not in valid:
                checks["pseudo_refs"].append({"part": part, "token": tok, "text": text[:160]})
        for tok in dict.fromkeys(_CLAIM_ID.findall(text or "")):
            checks["pseudo_refs"].append({"part": part, "token": tok, "kind": "claim id", "text": text[:160]})
    for part, item in _items(account):
        scan(part, _text(part, item))
    scan("current_issue", current["text"])
    for corr in account["corrections"]:
        scan("corrections", corr.get("text", ""))

    # Attributes from metadata; V6 attribution and verification.
    for part, item in _items(account):
        ms = [meta[r] for r in item["refs"]]
        if not ms:
            continue
        sources = list(dict.fromkeys(m["source"] for m in ms if m["source"]))
        origins = list(dict.fromkeys(m["origin"] for m in ms))
        temporals = set(m["temporal"] for m in ms)
        item["sources"] = sources
        item["origin"] = origins[0] if len(origins) == 1 else "mixed"
        item["temporal"] = temporals.pop() if len(temporals) == 1 else "mixed"
        item["dates"] = list(dict.fromkeys(m["date"] for m in ms if m["date"]))
        if part == "missing_information":
            continue
        open_speaker = any(m["source"] is None for m in ms)  # quoted text or a transcript: the model decides
        allowed = set(sources) | ({"system"} if any(m["checked"] for m in ms) else set())
        said = item.get("said_by")
        if not open_speaker and said not in allowed:
            derived = sources[0] if len(sources) == 1 else "unknown"
            checks["attribution"].append({"part": part, "text": _text(part, item)[:160], "model": said,
                                          "metadata": sources, "used": derived})
            item["said_by"] = derived
        was = item.get("verification")
        bridgebot_only = all(m["source"] == "bridgebot_note" or (m["source"] is None and
                             m["lookup_role"] == BRIDGEBOT_NOTE_ROLE) for m in ms)
        new = was
        if bridgebot_only and was not in ("disputed", "unsupported"):
            new = "ai_note_only"
        elif was == "reported_checked" and not any(m["source"] == "agent" for m in ms):
            new = "stated"
        elif was == "established":
            text = _text(part, item)
            if not any(addr in text or _short_form(addr) in text for m in ms for addr in m["checked"]):
                new = "reported_checked" if any(m["source"] == "agent" for m in ms) else "stated"
        if new != was:
            if not (was == "stated" and new == "ai_note_only"):  # naming an AI note's claim as such isn't a fault
                checks["verification"].append({"part": part, "text": _text(part, item)[:160], "model": was,
                                               "used": new})
            item["verification"] = new
        if part == "provided_by_customer":
            item["verified"] = item["verification"] in CHECKED

    # V3: technical identifiers must be in the thread as written.
    for part, item in _items(account):
        for value in identifiers(_text(part, item), valid):
            if value in (thread or ""):
                continue
            nearest = _nearest(value, thread_tokens)
            checks["identifiers"].append({"part": part, "value": value, "thread_value": nearest,
                                          "text": _text(part, item)[:160]})
            item.setdefault("identifier_issues", []).append({"value": value, "thread_value": nearest})
            if part != "missing_information":
                item["verification"] = "unsupported"
                if part == "provided_by_customer":
                    item["verified"] = False

    # V5: issue ids, unique, so that requests can name the issues they involve.
    seen: dict[str, str] = {}
    for part in ("open_issues", "resolved_issues"):
        for issue in account[part]:
            iid = str(issue.get("id") or "").strip()
            if not iid or iid in seen:
                new_id = f"i{len(seen) + 1}x"
                checks["issue_links"].append({"part": part, "id": iid, "used": new_id,
                                              "reason": "missing" if not iid else "duplicate"})
                iid = new_id
            issue["id"] = iid
            seen[iid] = part

    # Resolution evidence (amendments 4, 5).
    still_resolved = []
    for issue in account["resolved_issues"]:
        basis, rrefs = issue.get("resolution_basis"), issue.get("resolution_refs") or []
        ms = [meta[r] for r in rrefs]
        human = [m for m in ms if m["lookup_role"] != BRIDGEBOT_NOTE_ROLE]
        if basis == "customer_confirmed":
            ok = any(m["source"] in CUSTOMER_SOURCES or m["source"] is None for m in human)
        elif basis == "agent_reported_done":
            ok = any(m["source"] == "agent" for m in human)
        else:
            ok = False
        if ok:
            still_resolved.append(issue)
            continue
        why = ("no resolution refs" if not rrefs else
               f"{basis or 'no basis'} not supported by {', '.join(sorted({m['source'] or 'quoted' for m in ms}))}")
        checks["resolution"].append({"issue": issue.get("id"), "text": issue["text"][:160], "reason": why})
        moved = {k: v for k, v in issue.items() if k not in ("resolution_basis", "resolution_refs")}
        moved.update(resolution="unconfirmed", resolution_note=why)
        account["open_issues"].append(moved)
    account["resolved_issues"] = still_resolved
    # A request is resolved only through the issues it names (spec 069, issue links): every one of them resolved
    # with supported evidence. A shared comment reference proves nothing; resolving one issue doesn't resolve a
    # request that involves others; where that can't be established the request is unclear, never concluded.
    # A request's status is never raised: an open request whose issues are all resolved stays open.
    resolved_ids = {i["id"] for i in still_resolved}
    open_ids = {i["id"] for i in account["open_issues"]}
    for req in account["customer_requests"]:
        if req.get("status") != "resolved":
            continue
        linked = list(dict.fromkeys(str(i).strip() for i in req.get("issues") or [] if str(i).strip()))
        still_open = [i for i in linked if i in open_ids]
        unknown = [i for i in linked if i not in open_ids and i not in resolved_ids]
        if not linked:
            why = "names no issue"
        elif still_open:
            why = f"issue {', '.join(still_open)} not resolved"
        elif unknown:
            why = f"issue {', '.join(unknown)} not in the account"
        else:
            continue
        checks["resolution"].append({"request": req["text"][:160], "issues": linked, "reason": why,
                                     "status": "unclear"})
        req["status"] = "unclear"

    orig = account["original_issue"]
    if orig.get("id") and orig["id"] not in seen:
        seen[orig["id"]] = "original_issue"
    for part in LISTS:
        if part in ("open_issues", "resolved_issues"):
            continue
        for item in account[part]:
            bad = [i for i in item["issues"] if i not in seen]
            if bad:
                checks["issue_links"].append({"part": part, "ids": bad, "text": _text(part, item)[:160]})
                item["issues"] = [i for i in item["issues"] if i in seen]
    cobj = account["customer_objective"]
    cobj["issues"] = [i for i in cobj.get("issues") or [] if i in seen]

    # V4: open issues and has_open_issue agree; the open side wins.
    said_open = bool(current.get("has_open_issue"))
    if account["open_issues"] and not said_open:
        checks["consistency"].append({"field": "has_open_issue", "model": False, "used": True,
                                      "reason": f"{len(account['open_issues'])} open issue(s)"})
        current["has_open_issue"] = True
    elif said_open and not account["open_issues"] and current["text"]:
        checks["consistency"].append({"field": "open_issues", "reason": "current_issue open but not listed",
                                      "used": "current_issue added"})
        account["open_issues"].append({"id": f"i{len(seen) + 1}c", "text": current["text"],
                                       "refs": list(current["refs"]), "said_by": "unknown",
                                       "verification": "stated", "relevance": "current"})
    if current["has_open_issue"] and not current["text"] and account["open_issues"]:
        last = account["open_issues"][-1]
        current.update(text=last["text"], refs=list(last["refs"]))

    # Duplicates merge (same list, same text once case and spacing are normalised).
    for part in LISTS:
        merged: dict[str, dict] = {}
        out = []
        for item in account[part]:
            key = " ".join(_text(part, item).casefold().split())
            if key and key in merged:
                keep = merged[key]
                for field in ("refs", "issues", "resolution_refs", "sources", "dates"):
                    if field in item or field in keep:
                        keep[field] = list(dict.fromkeys((keep.get(field) or []) + (item.get(field) or [])))
                # Claim identity: the first id is kept; the other claim stays recoverable under previous.
                if item.get("claim") or item.get("previous"):
                    keep.setdefault("previous", []).extend(
                        (item.get("previous") or []) + ([_entry(part, item, item["claim"])] if item.get("claim")
                                                        else []))
                checks["merged"].append({"part": part, "text": key[:160],
                                         **({"claim": item["claim"], "into": keep.get("claim")}
                                            if item.get("claim") else {})})
                continue
            merged[key] = item
            out.append(item)
        account[part] = out

    # Gendered language the thread itself never uses (recorded; the text is the model's).
    thread_words = {w.lower() for w in _GENDERED.findall(thread or "")}
    for part, item in _items(account):
        found = sorted({w.lower() for w in _GENDERED.findall(_text(part, item))} - thread_words)
        if found:
            checks["gendered_language"].append({"part": part, "words": found, "text": _text(part, item)[:160]})

    assign_claims(account)
    account["participants"] = participants(comments)
    account["extensions"] = {"needs_destination_address": bool(account.get("needs_destination_address"))}
    return account, checks


def _short_form(address: str) -> str:
    """How the address check lines abbreviate an address (addresses.short)."""
    return address if len(address) <= 24 else f"{address[:12]}…{address[-8:]}"


# ── Chunks (decision 8, amendment 1) ──

def _refs_of(part: str, item: dict) -> set:
    if part == "corrections":
        return {r for r in (item.get("earlier_ref"), item.get("later_ref")) if r}
    return set(item.get("refs") or [])


CLAIM_PARTS = SINGLES + LISTS + ("corrections",)
_CLAIM_ID = re.compile(r"\bk\d{1,5}\b")
# Items that replace or dispute a claim they list, rather than continue it.
_CHANGERS = ("corrections", "conflicts")


def _claim_items(account: dict):
    """(part, item) for every item that is a claim: non-empty singles, every list item, corrections."""
    for part in SINGLES:
        item = account.get(part) or {}
        if item.get("text") or item.get("refs") or item.get("claim"):
            yield part, item
    for part in LISTS + ("corrections",):
        for item in account.get(part) or []:
            yield part, item


def _norm(text: str) -> str:
    return " ".join(str(text or "").casefold().split())


def _body(part: str, item: dict) -> str:
    return (item.get("text", "") if part == "corrections" else _text(part, item)).strip()


def _successors(part: str) -> tuple:
    return SUCCESSORS.get(part, (part,))


def assign_claims(account: dict) -> None:
    """Spec 069: every claim gets a stable id, k1, k2, ... in order of first appearance; ids already used (kept on an
    item or under its previous) are never reused."""
    used = [int(c[1:]) for _, item in _claim_items(account)
            for c in [item.get("claim")] + [p.get("claim") for p in item.get("previous") or []]
            if isinstance(c, str) and re.fullmatch(r"k\d+", c)]
    n = max(used, default=0)
    for _, item in _claim_items(account):
        if not item.get("claim"):
            n += 1
            item["claim"] = f"k{n}"


def _entry(part: str, item: dict, cid: str) -> dict:
    """A carried claim's own content and evidence, kept under previous (amendment A1)."""
    return {"claim": cid, "part": part, "text": _body(part, item), "refs": sorted(_refs_of(part, item))}


def _shared_note(refs: set, new: dict) -> str | None:
    """Entries of the new account that cite one of a lost claim's comments. Recorded as uncertainty only: a shared
    comment never changes the claim (amendment A2)."""
    cites = []
    for c in new["corrections"]:
        if c.get("earlier_ref") in refs:
            cites.append("a correction")
    if any(set(r["refs"]) & refs for r in new["customer_requests"] if r.get("status") in ("superseded", "resolved")):
        cites.append("a superseded or resolved request")
    if any(set(i["refs"]) & refs for i in new["resolved_issues"]):
        cites.append("a resolved issue")
    if any(set(c["refs"]) & refs for c in new["conflicts"]):
        cites.append("a conflict")
    if not cites:
        return None
    return (f"{', '.join(dict.fromkeys(cites))} in the later account cites the same comment; whether it affects this "
            "claim isn't established")


def preserve(prev: dict | None, new: dict, valid: set) -> tuple[dict, list[dict]]:
    """The next chunk's account with nothing lost by accident, decided by claim id (spec 069, claim identity).

    A carried claim is continued when an item lists its id in claims (or, failing that, has identical text in a
    section it may move to); changed when only a corrections or conflicts item lists it; lost otherwise, and then
    restored unchanged. A shared comment reference proves nothing either way. Every outcome is recorded."""
    new = normalize_shape(new)
    records: list[dict] = []
    new_items = list(_claim_items(new))
    links = [(part, item, list(dict.fromkeys(item.pop("claims", None) or []))) for part, item in new_items]
    carried = {item["claim"]: (part, item) for part, item in _claim_items(prev or {}) if item.get("claim")}

    continuing: dict[str, list] = {}
    changers: dict[str, tuple] = {}
    linked: set[int] = set()
    for part, item, cids in links:
        for cid in cids:
            if cid not in carried:
                records.append({"part": part, "outcome": "unknown_claim", "claim": cid,
                                "reason": "claim id not carried", "text": _body(part, item)[:160]})
                continue
            cpart = carried[cid][0]
            if part in _CHANGERS and part not in _successors(cpart):
                changers.setdefault(cid, (part, item))
                continue
            continuing.setdefault(cid, []).append((part, item))
            linked.add(id(item))
            if part not in _successors(cpart):
                records.append({"part": cpart, "outcome": "moved", "claim": cid, "to": part,
                                "text": _body(part, item)[:160]})
    # A single section has one slot: its new item continues the carried one.
    for part in SINGLES:
        old = (prev or {}).get(part) or {}
        cid = old.get("claim")
        if cid in carried and cid not in continuing and (new[part].get("text") or new[part].get("refs")):
            continuing[cid] = [(part, new[part])]
            linked.add(id(new[part]))
    # Fallback: identical text in a section the claim may move to continues it.
    for cid, (cpart, citem) in carried.items():
        if cid in continuing or cid in changers:
            continue
        key = _norm(_body(cpart, citem))
        for part, item, _ in links:
            if id(item) not in linked and part in _successors(cpart) and key and _norm(_body(part, item)) == key:
                continuing[cid] = [(part, item)]
                linked.add(id(item))
                records.append({"part": cpart, "outcome": "kept", "claim": cid, "reason": "matched by text",
                                "text": key[:160]})
                break

    all_text = " ".join(_body(p, i) for p, i in _claim_items(new)) + " " + new["current_issue"].get("text", "")
    for cid, (cpart, citem) in carried.items():
        refs = _refs_of(cpart, citem)
        body = _body(cpart, citem)
        text = body[:160]
        history = copy.deepcopy(citem.get("previous") or [])
        entry = _entry(cpart, citem, cid)
        missing = [v for v in identifiers(body, valid) if v not in all_text]

        def keep_identifiers(outcome_reason):
            # Identifiers no item's current text holds are kept as a restored key fact.
            records.append({"part": cpart, "outcome": "lost", "claim": cid, "text": text,
                            "reason": outcome_reason + ": " + ", ".join(missing), "restored_as": "key_facts"})
            new["key_facts"].append({"fact": body, "refs": sorted(refs), "kind": "identifier",
                                     "said_by": citem.get("said_by", "unknown"),
                                     "verification": citem.get("verification", "stated"),
                                     "relevance": citem.get("relevance", "current"),
                                     "issues": list(citem.get("issues") or ([citem["id"]] if citem.get("id") else [])),
                                     "restored": True})

        if cid in continuing:
            targets = continuing[cid]
            tpart, main = targets[0]
            new_refs = _refs_of(tpart, main) - refs
            if main.get("claim"):  # it already continues another claim: combined
                main.setdefault("previous", []).extend(history + [entry])
                records.append({"part": cpart, "outcome": "consolidated", "claim": cid, "into": main["claim"],
                                "text": text})
            else:
                main["claim"] = cid
                if _norm(_body(tpart, main)) != _norm(body):
                    main.setdefault("previous", []).extend(history + [entry])
                    records.append({"part": cpart, "outcome": "kept", "claim": cid, "reason": "reworded, "
                                    "earlier text kept under previous", "text": text})
                elif history:
                    main.setdefault("previous", []).extend(history)
            # Evidence: comments no continuing item still cites go back on the first.
            if tpart != "corrections":
                have = set().union(*(_refs_of(p, i) for p, i in targets))
                back = sorted(refs - have)
                if back:
                    main["refs"] = list(dict.fromkeys((main.get("refs") or []) + back))
                    records.append({"part": cpart, "outcome": "refs_restored", "claim": cid, "refs": back,
                                    "text": text})
            # A2: a status or relevance change needs an entry the claim didn't already cite. A request changed to
            # resolved that names its issues is decided by them instead: check() keeps it resolved only when every
            # issue it names is resolved with supported evidence (spec 069, issue links).
            if not new_refs:
                by_issues = main.get("status") == "resolved" and bool(main.get("issues"))
                if cpart == tpart == "customer_requests" and main.get("status") != citem.get("status") \
                        and main.get("status") in ("resolved", "superseded") and not by_issues:
                    records.append({"part": cpart, "outcome": "uncertain", "claim": cid, "field": "status",
                                    "kept": citem.get("status"), "proposed": main.get("status"),
                                    "reason": "no new entry cited for this claim", "text": text})
                    main["status"] = citem.get("status")
                if citem.get("relevance") == "current" and main.get("relevance") == "background":
                    records.append({"part": cpart, "outcome": "uncertain", "claim": cid, "field": "relevance",
                                    "kept": "current", "proposed": "background",
                                    "reason": "no new entry cited for this claim", "text": text})
                    main["relevance"] = "current"
            if missing:
                keep_identifiers("identifiers dropped")
            continue

        if cid in changers:
            ppart, pitem = changers[cid]
            pitem.setdefault("previous", []).extend(history + [entry])
            records.append({"part": cpart, "outcome": "changed", "claim": cid,
                            "reason": "corrected by a later correction" if ppart == "corrections"
                            else "disputed by a conflict", "text": text})
            if missing:
                keep_identifiers("changed, but identifiers dropped")
            continue

        restored = {**copy.deepcopy(citem), "restored": True}
        note = _shared_note(refs, new)
        if note:
            restored["restored_note"] = note
        records.append({"part": cpart, "outcome": "lost", "claim": cid, "reason": "no later item continues it",
                        "text": text, **({"note": note} if note else {})})
        if cpart in SINGLES:
            new[cpart] = restored
        else:
            new[cpart].append(restored)
    return new, records


# ── Repeated-run consistency (amendment 6) ──

def issue_signature(account: dict) -> dict:
    """How the account classifies the ticket's issues, independent of the model's wording and ids: for each entry,
    whether open or resolved issues cite it, plus has_open_issue. Equal signatures across runs mean the same
    classification."""
    by_ref: dict[str, set] = {}
    for part, status in (("open_issues", "open"), ("resolved_issues", "resolved")):
        for issue in account.get(part) or []:
            for r in issue.get("refs") or []:
                by_ref.setdefault(r, set()).add(status)
    return {"has_open_issue": bool((account.get("current_issue") or {}).get("has_open_issue")),
            "open_count": len(account.get("open_issues") or []),
            "resolved_count": len(account.get("resolved_issues") or []),
            "by_ref": {r: sorted(v) for r, v in sorted(by_ref.items())}}


def consistency(accounts: list[dict]) -> dict:
    """Where repeated runs disagree about the issues; empty lists when they agree."""
    sigs = [issue_signature(a) for a in accounts]
    refs = sorted({r for s in sigs for r in s["by_ref"]})
    return {"has_open_issue": sorted({s["has_open_issue"] for s in sigs}),
            "counts": [(s["open_count"], s["resolved_count"]) for s in sigs],
            "disagreements": [{"ref": r, "runs": [s["by_ref"].get(r, []) for s in sigs]} for r in refs
                              if len({tuple(s["by_ref"].get(r, [])) for s in sigs}) > 1],
            "consistent": len({s["has_open_issue"] for s in sigs}) == 1 and all(
                len({tuple(s["by_ref"].get(r, [])) for s in sigs}) == 1 for r in refs)}
