"""Ordering, labelling and chronological chunking of a ticket thread."""
import html
import re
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


# Spec 063: a follow-up ticket's first comment has the quoted email history stripped out, while the ticket's
# description keeps the whole email. The description is then added to the thread as its own entry, first.
HISTORY_REF = "chistory"
HISTORY_ROLE = "Quoted history"
# The description and the first comment are the same email rendered twice. Zendesk writes emoji as shortcodes
# (":wave:") and numbers list items ("1. ") in the description only; those two differences are removed before
# comparing. Any other word the first comment lacks (an address, a hash, a date, a correction) counts, however short.
_WORD = re.compile(r"[0-9a-z]+")
_EMOJI_SHORTCODE = re.compile(r":[a-z][a-z0-9_+-]*:")
_LIST_NUMBER = re.compile(r"^[ \t]*\d{1,3}[.)][ \t]+", re.M)


def _words(text: str) -> list[str]:
    text = html.unescape(text or "").lower()
    return _WORD.findall(_LIST_NUMBER.sub("", _EMOJI_SHORTCODE.sub(" ", text)))


def description_has_history(description: str, first_comment: str) -> bool:
    """Whether the description holds any text the first comment doesn't (spec 063)."""
    desc, comment = _words(description), _words(first_comment)
    ops = SequenceMatcher(None, desc, comment, autojunk=False).get_opcodes()
    return any(tag in ("delete", "replace") for tag, *_ in ops)


def normalize_comments(ticket: dict) -> list[dict]:
    """Comments in chronological order (stable for equal/missing timestamps), each with a ref. When the description
    holds text the first comment doesn't (quoted email history), it comes first as a Quoted history entry."""
    raw = list(ticket.get("comments") or [])
    if not raw and (ticket.get("description") or "").strip():
        raw = [{"id": "desc", "author_id": ticket.get("requester_id"), "public": True,
                "body": ticket["description"], "created_at": ticket.get("created_at")}]
    indexed = list(enumerate(raw, 1))
    indexed.sort(key=lambda p: (str(p[1].get("created_at") or ""), p[0]))
    requester = ticket.get("requester_id")
    names = customer_names(ticket, raw)
    out = []
    for n, (orig_index, c) in enumerate(indexed, 1):
        public = c.get("public", True) is not False
        given = str(c.get("role") or "").strip().lower().replace("_", "-").replace(" ", "-")
        if requester is not None and str(c.get("author_id")) == str(requester):
            role = "Customer"
        elif given in CUSTOMER_ROLES:  # Zendesk "end-user" (CCs, second addresses), or BridgeBot "customer"
            role = "Customer"
        elif given in AGENT_ROLES:  # Zendesk "agent"/"admin"
            role = "Agent"
        elif c.get("role"):
            role = str(c["role"]).capitalize()
        else:
            role = "Agent" if public else "Agent (internal note)"
        if not public and role == "Agent":
            role = "Agent (internal note)"
        body = (c.get("body") or c.get("plain_body") or "").strip()
        transcript = role != "Customer" and str(c.get("author_id")) == SYSTEM_AUTHOR and names
        out.append({"ref": comment_ref(c, orig_index), "n": n, "role": role, "public": public,
                    "author_id": c.get("author_id"), "created_at": c.get("created_at"),
                    "body": defuse_markers(body), "address_checks": find_addresses(body),
                    "customer_chat_addresses": customer_chat_addresses(body, names) if transcript else [],
                    "attachments": [attachment_label(a) for a in c.get("attachments") or []]})
    description = (ticket.get("description") or "").strip()
    if out and description and description_has_history(description, out[0]["body"]):
        out.insert(0, {"ref": HISTORY_REF, "n": None, "role": HISTORY_ROLE, "public": True, "author_id": None,
                       "created_at": None, "body": defuse_markers(description),
                       "address_checks": find_addresses(description), "customer_chat_addresses": [],
                       "attachments": [], "history": True})
    return out


def format_comment(c: dict, body: str | None = None, part: str = "", checks: bool = True) -> str:
    """checks: add the code's address checks (the last part of a split comment carries them)."""
    if c.get("history"):
        head = (f"[{c['ref']}] · {HISTORY_ROLE} (the ticket description: the customer's first email as Zendesk "
                "received it, with the earlier correspondence it quotes; not a comment of this ticket)")
    else:
        head = f"[{c['ref']}] #{c['n']} · {c.get('created_at') or 'no timestamp'} · {c['role']}"
    if c.get("author_id") is not None:
        head += f" · author {c['author_id']}"
    if part:
        head += f" · {part}"
    attach = f"\nAttachments: {'; '.join(c['attachments'])}" if c.get("attachments") else ""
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
