"""Ordering, labelling and chronological chunking of a ticket thread."""


def comment_ref(comment: dict, index: int) -> str:
    return f"c{comment.get('id') if comment.get('id') is not None else index}"


def normalize_comments(ticket: dict) -> list[dict]:
    """Comments in chronological order (stable for equal/missing timestamps), each with a ref."""
    raw = list(ticket.get("comments") or [])
    if not raw and (ticket.get("description") or "").strip():
        raw = [{"id": "desc", "author_id": ticket.get("requester_id"), "public": True,
                "body": ticket["description"], "created_at": ticket.get("created_at")}]
    indexed = list(enumerate(raw, 1))
    indexed.sort(key=lambda p: (str(p[1].get("created_at") or ""), p[0]))
    requester = ticket.get("requester_id")
    out = []
    for n, (orig_index, c) in enumerate(indexed, 1):
        public = c.get("public", True) is not False
        if requester is not None and c.get("author_id") == requester:
            role = "Customer"
        elif c.get("role"):
            role = str(c["role"]).capitalize()
        else:
            role = "Agent" if public else "Agent (internal note)"
        if not public and role == "Agent":
            role = "Agent (internal note)"
        out.append({"ref": comment_ref(c, orig_index), "n": n, "role": role, "public": public,
                    "author_id": c.get("author_id"), "created_at": c.get("created_at"),
                    "body": (c.get("body") or "").strip(),
                    "attachments": c.get("attachments") or []})
    return out


def format_comment(c: dict, body: str | None = None, part: str = "") -> str:
    head = f"[{c['ref']}] #{c['n']} · {c.get('created_at') or 'no timestamp'} · {c['role']}"
    if c.get("author_id") is not None:
        head += f" · author {c['author_id']}"
    if part:
        head += f" · {part}"
    attach = f"\nAttachments: {', '.join(map(str, c['attachments']))}" if c.get("attachments") else ""
    return f"{head}\n{body if body is not None else c['body']}{attach}"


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
                                             f"part {i + 1} of {n_parts} of this comment")))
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
