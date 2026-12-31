"""Two things added to the summary in code, so models can't reword or drop them:

- Tech Notes: the full text of each Tech Note the suggested solution relied on (as it named them, checked against
  the Tech Notes it was actually sent). When the solution is "Needs agent review", only the Tech Notes the draft
  model is highly confident match the ticket's issue (tech_notes_matching) are shown; usually none. A Tech Note is
  never shown just because it ranked well in search.
- Spam: when BridgeBot says the ticket is suspected spam (its AI check) or was marked as spam by an operator,
  a double-highlighted banner opens the summary, so the agent updates the ticket instead of answering it.
- Destination address: on claim/redemption/NIGHT tickets (as the understanding pass flags them), when the customer
  gave no valid Cardano mainnet address, a highlighted line at the top asks the support agent to request it.

The written summary and the Tech Notes are capped together at SUMMARY_MAX_CHARS (cap_summary); the Tech Notes are
trimmed first. GridScan's on-chain checks, the spam banner and the address warning are added in full, outside the cap.
"""
import re
from datetime import datetime

from .addresses import defuse_markers, short
from .thread import BRIDGEBOT_NOTE_ROLE, SYSTEM_AUTHOR, customer_side

TECH_NOTE = "tech_note"


_PART_SUFFIX = re.compile(r"\s+[—-]+\s+part \d+ of \d+$")


def _key(title: str) -> str:
    title = " ".join(str(title or "").split()).strip(" .\"'`[]").lower()
    title = _PART_SUFFIX.sub("", title)  # the evidence label "Title — part 1 of 2" names the same Tech Note
    return title[len("tech note:"):].strip() if title.startswith("tech note:") else title


def pick_tech_notes(solution: dict, sent: list[dict]) -> list[dict]:
    """[{source_id, title, why}] from the Tech Notes in the knowledge evidence (in rank order)."""
    notes = [e for e in sent if e.get("kind") == TECH_NOTE]
    by_title = {_key(e.get("title")): e for e in reversed(notes)}  # first-ranked wins on equal titles
    supported = solution.get("status") == "supported"
    named, why = (("tech_notes_used", "used") if supported else ("tech_notes_matching", "matching"))
    out = []
    for key in (_key(t) for t in solution.get(named) or []):
        if key in by_title and all(o["source_id"] != by_title[key]["source_id"] for o in out):
            out.append({"source_id": by_title[key]["source_id"], "title": by_title[key].get("title"), "why": why})
    return out


# SecondFi incident tickets: the SecondFi Tech Note comes first, and the destination address is only an
# option (the support position is the same for any affected address). Triggered when the customer, in their
# own comments or a chat transcript, mentions SecondFi.
_SECONDFI = re.compile(r"\bsecond\s?fi\b", re.IGNORECASE)


def mentions_secondfi(comments: list[dict]) -> bool:
    return any(_SECONDFI.search(c.get("body") or "") for c in comments
               if customer_side(c) or str(c.get("author_id")) == SYSTEM_AUTHOR)


def secondfi_note(sent: list[dict]) -> dict | None:
    """The best-ranked SecondFi incident Tech Note in the knowledge evidence."""
    for e in sent:
        key = _key(e.get("title"))
        if e.get("kind") == TECH_NOTE and _SECONDFI.search(key) and "incident" in key:
            return {"source_id": e["source_id"], "title": _PART_SUFFIX.sub("", e.get("title") or "").strip(),
                    "why": "secondfi"}
    return None


SECONDFI_ADDRESS_NOTE = ("**Destination address optional:** the customer mentions the SecondFi incident, so lead with "
                         "the SecondFi Tech Note above; its answer is the same for any affected address. Ask for the "
                         "full Cardano destination address (addr1…) only as an option, if the customer wants their "
                         "allocation checked.")

SECONDFI_DRAFT_LEAD = ("SecondFi incident: lead the reply with the support position in the Tech Note \"{title}\" and "
                       "answer the customer's questions from it. Don't make the destination address a precondition; "
                       "offer it as an option: if the customer wants their allocation checked, they can send the full "
                       "Cardano destination address (addr1…).")


def tech_note_section(picked: list[dict], texts: dict[str, dict]) -> str:
    blocks = []
    for p in picked:
        source = texts.get(p["source_id"])
        if not source or not (source.get("content") or "").strip():
            continue
        head = {"used": "Tech Note used by the suggested solution",
                "secondfi": "SecondFi incident: Tech Note for this ticket"}.get(
            p["why"], "Tech Note that matches this ticket's issue (no full solution was suggested)")
        blocks.append(f"**{head}: {source.get('title') or p['title']}**\n{source['content'].strip()}")
    return "\n\n".join(blocks)


SPAM_STATES = {"suspected": ("SUSPECTED SPAM", "BridgeBot's spam check flagged this ticket as suspected spam"),
               "spam": ("MARKED AS SPAM", "An operator marked this ticket as spam in BridgeBot")}


def spam_flag(request: dict) -> dict | None:
    """{"state", "reason"} from the request's "spam" (sent by BridgeBot), only for suspected or confirmed spam."""
    spam = request.get("spam")
    if not isinstance(spam, dict) or spam.get("state") not in SPAM_STATES:
        return None
    reason = re.sub(r"[*_`#<>\[\]]", "", " ".join(str(spam.get("reason") or "").split()))[:300].strip()
    return {"state": spam["state"], "reason": defuse_markers(reason)}


def spam_banner(flag: dict | None) -> str | None:
    if not flag:
        return None
    title, who = SPAM_STATES[flag["state"]]
    reason = f" Reason: {flag['reason'].rstrip('.')}." if flag["reason"] else ""
    return (f"**⚠⚠ {title} ⚠⚠**\n**{who}.{reason} Review it and update the ticket before replying; "
            f"if it is spam, don't answer it.**")


SUMMARY_MAX_CHARS = 3000  # the written summary and Tech Notes; the protected parts are extra
_MIN_PIECE = 60  # a trimmed piece shorter than this is left out rather than shown as a stub


def shorten(text: str, limit: int) -> str:
    """text cut to at most limit characters at a word break, ending in "…"; "" when too little room is left."""
    text = (text or "").strip()
    if len(text) <= limit:
        return text
    if limit < _MIN_PIECE:
        return ""
    cut = text[:limit - 3]  # room for "…" and a closing "**"
    cut = cut[:max(cut.rfind(" "), cut.rfind("\n"))] if re.search(r"\s", cut) else cut
    cut = cut.rstrip(" \n,;:-–—") + "…"
    return cut + "**" if cut.count("**") % 2 else cut  # don't leave bold text open


def cap_summary(body: str, notes: str = "", top: tuple = (), bottom: tuple = (),
                limit: int = SUMMARY_MAX_CHARS) -> str:
    """The written summary and Tech Notes in at most limit characters, the Tech Notes trimmed first. top (spam
    banner, address warning) and bottom (GridScan's on-chain checks) are added in full and don't count."""
    top = [p.strip() for p in top if p and p.strip()]
    bottom = [p.strip() for p in bottom if p and p.strip()]
    body = shorten(body, limit)
    notes = shorten(notes, limit - len(body) - 2 if body else limit)
    return "\n\n".join(top + [p for p in (body, notes) if p] + bottom)


def one_line(text: str, limit: int = 300) -> str:
    """The first non-empty line, without formatting, capped: the description of a flagged ticket."""
    line = next((l for l in (text or "").splitlines() if l.strip()), "")
    line = " ".join(re.sub(r"[*_`#>]", "", line).split())
    return line if len(line) <= limit else line[:limit - 1].rstrip() + "…"


def customer_cardano_checks(comments: list[dict]) -> list[dict]:
    """The address checks of Cardano addresses the customer wrote (own comments and chat-transcript lines)."""
    out, seen = [], set()
    for c in comments:
        chat = set(c.get("customer_chat_addresses") or [])
        for check in c.get("address_checks") or []:
            if check["chain"] == "Cardano" and (customer_side(c) or check["address"] in chat) \
                    and check["address"] not in seen:
                seen.add(check["address"])
                out.append(check)
    return out


def destination_address(understanding: dict, comments: list[dict]) -> dict:
    """{"needed", "valid", "failed", "warning"}: the warning is set when the ticket needs a destination address
    and the customer hasn't given a valid Cardano mainnet one."""
    needed = bool(understanding.get("needs_destination_address"))
    checks = customer_cardano_checks(comments)
    valid = [c["address"] for c in checks if c["ok"] and "mainnet" in c["detail"]]
    failed = [c for c in checks if not (c["ok"] and "mainnet" in c["detail"])]
    warning = None
    if needed and not valid:
        ask = "Ask the customer for their full Cardano mainnet destination address (addr1…)."
        if failed:
            given = "; ".join(f"{short(c['address'])} ("
                              f"{'a testnet address, not mainnet' if c['ok'] else c['detail']})" for c in failed[:3])
            what = ("the Cardano addresses the customer gave aren't valid mainnet addresses" if len(failed) > 1 else
                    "the Cardano address the customer gave isn't a valid mainnet address")
            warning = f"**⚠ Destination address needed:** {what}: {given}. {ask}"
        else:
            warning = (f"**⚠ Destination address needed:** the customer hasn't given a Cardano destination address "
                       f"in this ticket. {ask}")
    return {"needed": needed, "valid": valid, "failed": [c["address"] for c in failed], "warning": warning}


_REF_GROUP = re.compile(r"[\[(]\s*(c[\w-]+(?:\s*(?:,|;|and)\s*c[\w-]+)*)\s*[\])]")
_REF = re.compile(r"\bc[\w-]+\b")
_ADJACENT = re.compile(r"(c[\w-]+)\s*[\])]\s*[\[(]\s*(?=c[\w-]+\s*(?:[,;\])]|and))")


def _ref_label(c: dict) -> str:
    """"#3, customer, 4 Dec": the comment's place in the thread (as Zendesk lists it), who wrote it and when."""
    if c.get("history"):  # spec 063: the description's quoted email history, not a numbered comment
        return "quoted history"
    if c.get("description"):  # spec 068: the description's text that the comments lack
        return "ticket description"
    if c.get("quoted_in"):  # spec 068: text quoted inside a comment
        return f"quoted in #{c['quoted_in']}"
    role = str(c.get("role") or "")
    if str(c.get("author_id")) == SYSTEM_AUTHOR and role != "Customer":
        who = "chat transcript"  # posted by Zendesk's system user; it holds the customer's chat
    elif role == BRIDGEBOT_NOTE_ROLE:
        who = "BridgeBot AI note"
    elif c.get("bridgebot_header"):
        who = "internal note, BridgeBot AI header (not confirmed)"
    else:
        who = "internal note" if "internal note" in role else role.lower() or "comment"
    label = f"#{c['n']}, {who}"
    try:
        when = datetime.fromisoformat(str(c.get("created_at") or "").replace("Z", "+00:00"))
        label += f", {when.day} {when:%b}"
    except ValueError:
        pass
    return label


def readable_refs(text: str, comments: list[dict]) -> str:
    """Replace the model's comment refs ([c123], (c123), [c1, c2], bare c123) with readable labels.
    Refs that aren't comments of this ticket are left as they are."""
    labels = {c["ref"]: _ref_label(c) for c in comments}

    def group(m: re.Match) -> str:
        refs = _REF.findall(m.group(1))
        if not all(r in labels for r in refs):
            return m.group(0)
        return "[" + "; ".join(labels[r] for r in dict.fromkeys(refs)) + "]"

    text = _ADJACENT.sub(r"\1, ", text or "")  # [c1][c2] -> [c1, c2]
    text = _REF_GROUP.sub(group, text)
    return _REF.sub(lambda m: f"[{labels[m.group(0)]}]" if m.group(0) in labels else m.group(0), text)
