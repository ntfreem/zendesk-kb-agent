"""Ordering, labelling and chronological chunking of a ticket thread."""
import html
import re
import unicodedata
from difflib import SequenceMatcher

from .addresses import defuse_markers, find_addresses, note_lines


def comment_ref(comment: dict, index: int) -> str:
    return f"c{comment.get('id') if comment.get('id') is not None else index}"


def attachment_label(a) -> str:
    """Name, type and size only; Zendesk content URLs carry access tokens and are never sent to the model."""
    if not isinstance(a, dict):
        return str(a)
    name = a.get("file_name") or a.get("filename") or a.get("name") or f"attachment {a.get('id', '')}".strip()
    meta = [str(a["content_type"])] if a.get("content_type") else []
    if isinstance(a.get("size"), (int, float)):
        meta.append(f"{a['size'] / 1024:.0f} KB" if a["size"] >= 1024 else f"{a['size']} B")
    return f"{name} ({', '.join(meta)})" if meta else name


CUSTOMER_ROLES = frozenset({"customer", "end-user", "enduser", "requester"})
# Spec 068: an end-user who isn't the requester (a CC, a second address of the customer, or someone else).
OTHER_END_USER = "Other end-user"
CUSTOMER_SIDE = frozenset({"Customer", OTHER_END_USER})
# Spec 068: an internal note BridgeBot posted, confirmed by the provenance metadata BridgeBot adds to the update
# (metadata.custom.bridgebot, returned with the comment). Its header text alone is never taken as proof.
BRIDGEBOT_NOTE_ROLE = "BridgeBot (AI note)"
_BRIDGEBOT_HEADER = re.compile(r"\A\s*★\s*BridgeBot AI\b")


def customer_side(c: dict) -> bool:
    """Whether the downstream customer-only rules (address lookups, the destination check, SecondFi, the reply
    guard) read this entry. A quoted part keeps its comment's role here, so spec 068 doesn't change which addresses
    are looked up; that belongs to the validation stage."""
    return (c.get("lookup_role") or c.get("role")) in CUSTOMER_SIDE


def bridgebot_provenance(c: dict) -> dict | None:
    metadata = c.get("metadata") if isinstance(c.get("metadata"), dict) else {}
    custom = metadata.get("custom") if isinstance(metadata.get("custom"), dict) else {}
    mark = custom.get("bridgebot")
    return mark if isinstance(mark, dict) and mark.get("kind") else None
AGENT_ROLES = frozenset({"agent", "admin", "administrator"})

# Chat and messaging transcripts are posted by Zendesk's system user (author -1), one line per message:
# "(13:54:04) Anis Krim: ...". The ticket's first comment names the customer: "Conversation with Anis Krim".
SYSTEM_AUTHOR = "-1"
_CHAT_LINE = re.compile(r"^[ \t]*\(\d{1,2}:\d{2}(?::\d{2})?(?:\s*[AaPp][Mm])?\)[ \t]*([^:\n]{1,80}?)[ \t]*:", re.M)
_CONVERSATION_WITH = re.compile(r"^\s*Conversation with ([^\n]{1,80}?)\s*$", re.M)


def customer_names(ticket: dict, raw: list[dict]) -> set[str]:
    """Names the customer goes by in chat transcripts (case-folded)."""
    requester = ticket.get("requester") if isinstance(ticket.get("requester"), dict) else {}
    names = {ticket.get("requester_name"), requester.get("name")}
    for c in raw:
        names.update(_CONVERSATION_WITH.findall(c.get("body") or c.get("plain_body") or ""))
    return {n.strip().casefold() for n in names if isinstance(n, str) and n.strip()}


def customer_chat_addresses(body: str, names: set[str]) -> list[str]:
    """Addresses in the transcript lines the customer wrote (not the bot's or an agent's lines)."""
    lines = list(_CHAT_LINE.finditer(body))
    out: list[str] = []
    for i, m in enumerate(lines):
        if m.group(1).strip().casefold() in names:
            end = lines[i + 1].start() if i + 1 < len(lines) else len(body)
            out += [a["address"] for a in find_addresses(body[m.end():end]) if a["address"] not in out]
    return out


# Spec 063 / 068: a follow-up ticket's first comment has the quoted email history stripped out, while the
# ticket's description keeps the whole email. When the description holds text the first comment doesn't, that text
# is kept. It is marked as quoted history only below a clear quote marker; otherwise it is the ticket description,
# which may hold current information.
HISTORY_REF = "chistory"
HISTORY_ROLE = "Quoted history"
DESCRIPTION_REF = "cdesc"
DESCRIPTION_ROLE = "Ticket description"
# The description and the first comment are the same email rendered twice. Zendesk writes emoji as shortcodes
# (":wave:") and numbers list items ("1. ") in the description only; those two differences are removed before
# comparing. Any other word the first comment lacks (an address, a hash, a date, a correction) counts, however short.
# Words are compared in any script. Identifiers keep their case and the punctuation inside them ("1,000" isn't
# "1.000"), and currency signs, % and # count; plain words ignore case, and other punctuation is formatting.
# Scripts written without spaces (Chinese, Japanese, Thai...) are compared character by character.
_UNSPACED = "\u0e00-\u0eff\u1000-\u109f\u1780-\u17ff\u3040-\u30ff\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff"
_TOKEN = re.compile(r"[^\W_]+(?:[._:/@+,'’-][^\W_]+)*|[^\w\s]")
_UNSPACED_SPLIT = re.compile(f"[{_UNSPACED}]|[^{_UNSPACED}]+")
_EMOJI_SHORTCODE = re.compile(r":[a-z][a-z0-9_+-]*:", re.I)
_LIST_NUMBER = re.compile(r"^[ \t]*\d{1,3}[.)][ \t]+", re.M)


def _words(text: str) -> list[str]:
    text = unicodedata.normalize("NFC", html.unescape(text or ""))
    out: list[str] = []
    for token in _TOKEN.findall(_LIST_NUMBER.sub("", _EMOJI_SHORTCODE.sub(" ", text))):
        if not token[0].isalnum():  # a lone sign: only currency signs, % and # carry meaning
            if unicodedata.category(token) == "Sc" or token in "%#":
                out.append(token)
            continue
        for part in _UNSPACED_SPLIT.findall(token):
            out.append(part.casefold() if part.isalpha() else part)
    return out


def adds_text(text: str, other: str) -> bool:
    """Whether text holds any word that other doesn't (spec 063, 068)."""
    ops = SequenceMatcher(None, _words(text), _words(other), autojunk=False).get_opcodes()
    return any(tag in ("delete", "replace") for tag, *_ in ops)


# Spec 068: clear quote markers only. Text below one is quoted correspondence; anything less clear (a single "> "
# line, "wrote:" inside a sentence, a pasted message without headers) stays where it is, attributed as before.
_QUOTE_HEADERS = re.compile("|".join([
    r"^[ \t]*On\b[^\n]{0,200}(?:\n[^\n]{0,200})?\bwrote:[ \t]*$",  # Gmail, Apple Mail (with a date, below)
    r"^[ \t]*Le\b[^\n]{0,200}(?:\n[^\n]{0,200})?\ba écrit[ \t]*:[ \t]*$",
    r"^[ \t]*Am\b[^\n]{0,200}(?:\n[^\n]{0,200})?\bschrieb[^\n]{0,80}:[ \t]*$",
    r"^[ \t]*El\b[^\n]{0,200}(?:\n[^\n]{0,200})?\bescribió:[ \t]*$",
    r"^[ \t]*-{2,}[ \t]*Original Message[ \t]*-{2,}[ \t]*$",
    r"^[ \t]*-{2,}[ \t]*Forwarded message[ \t]*-{2,}[ \t]*$",
    r"^[ \t]*Begin forwarded message:[ \t]*$",
    r"^(?:[ \t]*_{8,}[ \t]*\n)?[ \t]*From:[^\n]+\n[ \t]*Sent:[^\n]+\n[ \t]*(?:To|Cc|Subject):",  # Outlook
    r"^[ \t]*##- Please type your reply above this line -##",  # Zendesk's own reply separator
]), re.M | re.I)
_ON_WROTE = re.compile(r"^[ \t]*(?:On|Le|Am|El)\b", re.I)


def split_quote(body: str) -> int | None:
    """Where the quoted correspondence in a message starts, at its first clear marker; None if there's none."""
    for m in _QUOTE_HEADERS.finditer(body):
        if not _ON_WROTE.match(m.group(0)) or re.search(r"\d", m.group(0)):  # "On ... wrote:" needs a date
            return m.start()
    lines = body.split("\n")
    pos = 0
    for i, line in enumerate(lines):
        rest = [ln for ln in lines[i:] if ln.strip()]
        # A block of two or more "> " lines that runs to the end (no reply written between the quoted lines).
        if line.lstrip().startswith(">") and len(rest) >= 2 and all(ln.lstrip().startswith(">") for ln in rest):
            return pos
        pos += len(line) + 1
    return None


def _entry(ref, role, body, **extra) -> dict:
    return {"ref": ref, "n": None, "role": role, "public": True, "author_id": None, "created_at": None,
            "body": defuse_markers(body), "address_checks": find_addresses(body), "customer_chat_addresses": [],
            "attachments": [], **extra}


def description_entries(ticket: dict, first_comment: str) -> list[dict]:
    """The description's text that the first comment lacks: the description up to its first clear quote marker
    (current information, kept only if it adds text) and the quoted history below the marker."""
    description = (ticket.get("description") or "").strip()
    if not description or not adds_text(description, first_comment):
        return []
    created = ticket.get("created_at")
    cut = split_quote(description)
    current = description if cut is None else description[:cut].rstrip()
    out = []
    if current and adds_text(current, first_comment):
        out.append(_entry(DESCRIPTION_REF, DESCRIPTION_ROLE, current, created_at=created, description=True,
                          quote_follows=cut is not None))
    if cut is not None:
        out.append(_entry(HISTORY_REF, HISTORY_ROLE, description[cut:].strip(), created_at=created, history=True))
    return out


def normalize_comments(ticket: dict) -> list[dict]:
    """Comments in chronological order (stable for equal/missing timestamps), each with a ref. When the description
    holds text the first comment doesn't, it comes first (description_entries). Text below a clear quote marker in
    a comment becomes that comment's quoted part, right after it."""
    raw = list(ticket.get("comments") or [])
    no_comments = not raw
    if no_comments and (ticket.get("description") or "").strip():
        raw = [{"id": "desc", "author_id": ticket.get("requester_id"), "public": True,
                "body": ticket["description"], "created_at": ticket.get("created_at")}]
    indexed = list(enumerate(raw, 1))
    indexed.sort(key=lambda p: (str(p[1].get("created_at") or ""), p[0]))
    requester = ticket.get("requester_id")
    names = customer_names(ticket, raw)
    out = []
    first_body = ""
    for n, (orig_index, c) in enumerate(indexed, 1):
        public = c.get("public", True) is not False
        given = str(c.get("role") or "").strip().lower().replace("_", "-").replace(" ", "-")
        if requester is not None and str(c.get("author_id")) == str(requester):
            role = "Customer"
        elif given in CUSTOMER_ROLES:  # Zendesk "end-user" (CCs, second addresses), or BridgeBot "customer"
            role = OTHER_END_USER if requester is not None and given != "customer" else "Customer"
        elif given in AGENT_ROLES:  # Zendesk "agent"/"admin"
            role = "Agent"
        elif c.get("role"):
            role = str(c["role"]).capitalize()
        else:
            role = "Agent" if public else "Agent (internal note)"
        if not public and role == "Agent":
            role = "Agent (internal note)"
        body = (c.get("body") or c.get("plain_body") or "").strip()
        if n == 1:
            first_body = body
        extra = {}
        if not public and bridgebot_provenance(c):
            role = BRIDGEBOT_NOTE_ROLE
        elif not public and role == "Agent (internal note)" and _BRIDGEBOT_HEADER.match(body):
            extra["bridgebot_header"] = True  # looks like BridgeBot's note, but nothing confirms who wrote it
        system = str(c.get("author_id")) == SYSTEM_AUTHOR
        transcript = role not in CUSTOMER_SIDE and system and names
        ref = comment_ref(c, orig_index)
        cut = None if system or no_comments else split_quote(body)
        own = body if cut is None else body[:cut].rstrip()
        out.append({"ref": ref, "n": n, "role": role, "public": public,
                    "author_id": c.get("author_id"), "created_at": c.get("created_at"),
                    "body": defuse_markers(own), "address_checks": find_addresses(own),
                    "customer_chat_addresses": customer_chat_addresses(body, names) if transcript else [],
                    "attachments": [attachment_label(a) for a in c.get("attachments") or []], **extra})
        if cut is not None:
            out[-1]["quote_follows"] = True
            out.append(_entry(f"{ref}q", f"Quoted in #{n}", body[cut:].strip(), public=public, quoted_in=n,
                              created_at=c.get("created_at"), lookup_role=role))
    if out and not no_comments:
        out[:0] = description_entries(ticket, first_body)
    return out


def ticket_details(ticket: dict) -> list[str]:
    """What Zendesk records about the ticket itself; absent fields are left out."""
    lines = []
    if ticket.get("created_at"):
        lines.append(f"Ticket created: {ticket['created_at']}")
    via = ticket.get("via") if isinstance(ticket.get("via"), dict) else {}
    if via.get("channel"):
        lines.append(f"Ticket channel: {via['channel']}")
    source = via.get("source") if isinstance(via.get("source"), dict) else {}
    origin = source.get("from") if isinstance(source.get("from"), dict) else {}
    if origin.get("ticket_id"):
        lines.append(f"Follow-up of ticket #{origin['ticket_id']}")
    elif source.get("rel") == "follow_up":
        lines.append("Follow-up of an earlier ticket")
    return lines


def format_comment(c: dict, body: str | None = None, part: str = "", checks: bool = True) -> str:
    """checks: add the code's address checks (the last part of a split comment carries them)."""
    when = c.get("created_at") or "no timestamp"
    if c.get("history"):
        head = (f"[{c['ref']}] · {HISTORY_ROLE} (quoted in the ticket description, received {when}: earlier "
                "correspondence, not a comment of this ticket)")
    elif c.get("description"):
        head = (f"[{c['ref']}] · {DESCRIPTION_ROLE} · {when} (the first message as Zendesk received it; it holds "
                "text that comment #1 doesn't"
                + (", up to the quoted history that follows)" if c.get("quote_follows") else ")"))
    elif c.get("quoted_in"):
        head = (f"[{c['ref']}] · Quoted in #{c['quoted_in']} (text quoted in that comment below a quote marker: "
                "earlier correspondence, not its author's own words)")
    else:
        head = f"[{c['ref']}] #{c['n']} · {when} · {c['role']}"
        if c.get("bridgebot_header"):
            head += " · BridgeBot AI header (authorship not confirmed)"
    if c.get("author_id") is not None:
        head += f" · author {c['author_id']}"
    if part:
        head += f" · {part}"
    attach = f"\nAttachments (contents not read): {'; '.join(c['attachments'])}" if c.get("attachments") else ""
    notes = "".join(f"\n{line}" for line in note_lines(c.get("address_checks") or [])) if checks else ""
    return f"{head}\n{body if body is not None else c['body']}{attach}{notes}"


def thread_text(comments: list[dict]) -> str:
    return "\n\n".join(format_comment(c) for c in comments)


def chunk_thread(comments: list[dict], chunk_chars: int) -> list[dict]:
    """Chronological chunks on comment boundaries; a very long comment is split into labelled parts."""
    pieces: list[tuple[dict, str]] = []
    for c in comments:
        body = c["body"]
        if len(body) <= chunk_chars:
            pieces.append((c, format_comment(c)))
            continue
        n_parts = -(-len(body) // chunk_chars)
        for i in range(n_parts):
            pieces.append((c, format_comment(c, body[i * chunk_chars:(i + 1) * chunk_chars],
                                             f"part {i + 1} of {n_parts} of this comment",
                                             checks=i == n_parts - 1)))
    chunks, current, size = [], [], 0
    for c, text in pieces:
        if current and size + len(text) > chunk_chars:
            chunks.append(current)
            current, size = [], 0
        current.append((c, text))
        size += len(text) + 2
    if current:
        chunks.append(current)
    return [{"refs": list(dict.fromkeys(c["ref"] for c, _ in chunk)),
             "text": "\n\n".join(t for _, t in chunk)} for chunk in chunks]
