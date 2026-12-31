"""Code check: the suggested solution must never ask for an identifier the customer already supplied."""
import re

from .thread import customer_side

# Identifier kinds and the phrases a draft would use to ask for them.
KINDS = {
    "transaction_id": ["transaction id", "transaction hash", "tx id", "txid", "tx hash", "transaction reference",
                       "hash"],
    "wallet_address": ["wallet address", "deposit address", "address"],
    "email": ["email address", "email"],
    "order_number": ["order number", "order id", "shipment number", "invoice number", "reference number"],
    "account_id": ["account id", "user id", "username"],
    "screenshot": ["screenshot", "screen shot"],
}
_KIND_WORDS = {
    "transaction_id": re.compile(r"\b(transaction|tx|txid|hash)\b", re.I),
    "wallet_address": re.compile(r"\baddress\b", re.I),
    "email": re.compile(r"\be-?mail\b", re.I),
    "order_number": re.compile(r"\b(order|shipment|invoice|reference)\b", re.I),
    "account_id": re.compile(r"\b(account id|user ?id|username)\b", re.I),
    "screenshot": re.compile(r"\bscreen ?shot", re.I),
}
_PATTERNS = {
    "transaction_id": re.compile(r"\b(?:0x)?[0-9a-fA-F]{40,}\b"),
    "wallet_address": re.compile(r"\b(?:addr1[0-9a-z]{20,}|0x[0-9a-fA-F]{40}|bc1[0-9a-z]{20,})\b"),
    "email": re.compile(r"\b[\w.+-]+@[\w-]+\.[\w.]+\b"),
    "order_number": re.compile(r"#[A-Z]{0,3}-?\d{3,}\b"),
}
_ASK = re.compile(
    r"\b(ask(?:ing)? (?:the customer|them|him|her|for)|request(?:ing)? (?:the|their|a|that)|"
    r"(?:could|can|would) you (?:please |kindly )?(?:provide|share|send|confirm|give|resend|re-send)|"
    r"(?:please|kindly) (?:provide|share|send|give|resend|re-send)|(?:provide|share|send|resend) (?:us|me)|"
    r"share your|send your|provide your|need (?:the |your |their )?[\w\s-]{0,30}? from (?:you|them|the customer)|"
    r"customer (?:should|must|needs to|to) (?:provide|share|send|resend|confirm)|"
    r"(?:have|get) the customer (?:to )?(?:provide|share|send|resend|confirm)|"
    r"what (?:is|was) (?:your|the customer's|their) |obtain (?:the|their))", re.I)
_ALREADY = re.compile(r"\b(already|supplied|provided|they gave|was given|on file|in \[?c\d+\]?)", re.I)
_AGENT_CHECK = re.compile(r"\b(explorer|cardanoscan|look (?:it )?up|search for|on[- ]chain|in the (?:admin|console|logs))\b", re.I)
_NEGATED_ALREADY = re.compile(r"\b(?:haven't|have not|hasn't|has not|didn't|did not|not)\b[^.]{0,20}\balready\b|"
                              r"\bif (?:you|they) (?:haven't|have not)\b", re.I)


def supplied_identifiers(comments: list[dict], understanding: dict) -> list[dict]:
    """Identifiers the customer supplied: regex over customer comments plus the account's provided list."""
    found: dict[tuple, dict] = {}
    for c in comments:
        if not customer_side(c):
            continue
        for kind, pattern in _PATTERNS.items():
            for value in pattern.findall(c.get("body") or ""):
                found.setdefault((kind, value), {"kind": kind, "value": value, "refs": []})["refs"].append(c["ref"])
    for item in understanding.get("provided_by_customer") or []:
        text = item.get("item") or ""
        for kind, words in _KIND_WORDS.items():
            if words.search(text):
                key = (kind, None)
                found.setdefault(key, {"kind": kind, "value": None, "refs": []})["refs"].extend(item.get("refs") or [])
    for entry in found.values():
        entry["refs"] = list(dict.fromkeys(entry["refs"]))
    return list(found.values())


def _sentences(text: str) -> list[str]:
    return [s for s in re.split(r"(?<=[.!?])\s+|\n+", text) if s.strip()]


# Asking the customer to re-confirm a value they gave, e.g. "Please confirm <hash> is correct."
_RECONFIRM = re.compile(
    r"\b(?:please|kindly|can you|could you|would you)\s+(?:re-?)?(?:confirm|verify|double[- ]check|check)\b|"
    r"\b(?:is|was)\b[^.?!;]{0,160}\b(?:correct|right|accurate)\b[^.?!;]{0,40}\?", re.I)


def _clauses(sentence: str) -> list[str]:
    return [c for c in re.split(r"\s*[;:\u2014\u2013]\s*|\s+-\s+", sentence) if c.strip()]


def violations(draft: str, supplied: list[dict]) -> list[dict]:
    kinds = {s["kind"] for s in supplied}
    values = [s["value"] for s in supplied if s["value"]]
    out = []
    for sentence in _sentences(draft):
        lower = sentence.lower()
        value = next((v for v in values if v.lower() in lower), None)
        if value:  # a clause asking to (re)confirm the value itself, or "it/this/that" referring to it
            asking = [c for c in _clauses(sentence) if _RECONFIRM.search(c) and not _AGENT_CHECK.search(c)]
            refers = any(value.lower() in c.lower() or re.search(r"\b(it|this|that)\b", c, re.I) for c in asking)
        if value and refers:
            out.append({"sentence": sentence.strip(), "matched": value})
            continue
        if not _ASK.search(sentence) or (_ALREADY.search(sentence) and not _NEGATED_ALREADY.search(sentence)):
            continue
        hit = next((v for v in values if v.lower() in lower), None) or \
            next((p for k in kinds for p in KINDS[k] if re.search(rf"\b{re.escape(p)}\b", lower)), None)
        if hit:
            out.append({"sentence": sentence.strip(), "matched": hit})
    return out


def strip_violations(draft: str, found: list[dict]) -> str:
    for v in found:
        draft = draft.replace(v["sentence"], "")
    return re.sub(r"\n{3,}", "\n\n", re.sub(r"[ \t]{2,}", " ", draft)).strip()


def feedback(found: list[dict], supplied: list[dict]) -> str:
    items = "; ".join(f"{s['kind']}{' ' + s['value'] if s['value'] else ''} ({', '.join(s['refs'])})" for s in supplied)
    bad = " | ".join(v["sentence"] for v in found)
    return (f"\n\nCODE CHECK FAILED: your previous draft asked the customer for information they already supplied "
            f"({items}). Offending sentences: {bad}\nRewrite the draft without requesting any of it; where it "
            "is unverified, the next step is for the agent to verify it.")
