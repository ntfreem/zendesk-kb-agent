"""Knowledge retrieval through Gridscan API Agent V2 (KB_RETRIEVAL_BACKEND=v2).

The agent searches the Cardano Knowledge Base for the ticket (hybrid BM25 + semantic ranking, one
search per evidence group) with the Ticket Agent's own key, which may see the internal and restricted
classes this workflow needs (FAQs, Tech Notes, past ticket solutions, web pages, documents), limited to
the ticket's workspace. Everything after retrieval is unchanged: group budgets, linked entries, the
ticket's own saved solution left out, saved solutions paired with their issue, labels and citations.

The database connection stays for the run store and the knowledge browser; the direct search methods
refuse to run in this mode, so there is never a silent fall back to them."""
import logging

import httpx

from .config import AgentConfig
from .kb import (KB_DRAFT_GROUPS, SOLUTION_ISSUE_PREFIXES, SOLUTION_SEPARATOR, KnowledgeBase, entry_view,
                 is_own_entry)

logger = logging.getLogger("ticket_agent.v2kb")

V2_GROUP_LIMIT = 15          # per group; the budgets take at most 8 parts, own-ticket parts are dropped first
V2_LINKED_LIMIT = 6          # parts of the ticket's linked entries per group, for the extra linked parts
V2_LINK_BOOST_SHARE = 0.5    # a linked part scoring at least this share of the group's best is boosted
KB_LINK_BOOST = 1.5
V2_TIMEOUT = 30.0


class V2Unavailable(RuntimeError):
    pass


class V2KnowledgeBase(KnowledgeBase):
    backend = "v2"

    def __init__(self, config: AgentConfig):
        super().__init__(config)
        self.v2_error: str | None = None

    # ── status ──
    async def refresh_status(self) -> None:
        await super().refresh_status()          # tables for the run store and the knowledge browser
        self.bm25_mode = "gridscan_agent_v2"
        self.v2_error = None if self.config.gridscan_agent_url else "GRIDSCAN_AGENT_URL is not set"
        if self.config.gridscan_agent_url:
            try:
                async with httpx.AsyncClient(timeout=10) as c:
                    r = await c.get(f"{self.config.gridscan_agent_url}/api/caller", headers=self._headers())
                me = r.json() if r.status_code == 200 else {}
                if r.status_code != 200:
                    self.v2_error = f"Gridscan API Agent V2 refused the Ticket Agent's key (HTTP {r.status_code})"
                elif me.get("knowledge_tier") != "full":
                    self.v2_error = ("Gridscan API Agent V2 does not give the Ticket Agent's key full knowledge "
                                     "access (Tech Notes and past ticket solutions)")
            except Exception as e:
                self.v2_error = f"Gridscan API Agent V2 not reachable: {type(e).__name__}"

    @property
    def vector_status(self) -> dict:
        return {"ok": not self.v2_error, "error": self.v2_error, "pgvector_version": None, "iterative_scan": True,
                "embedder": "not_used", "via": "gridscan_agent_v2"}

    @property
    def embedder_status(self) -> str:
        return "not_used"

    async def warm_embedder(self) -> None:
        return None

    # ── the direct search is off in this mode ──
    async def bm25_rows(self, *a, **k):
        raise V2Unavailable("direct search is off: knowledge comes from Gridscan API Agent V2")

    async def vector_rows(self, *a, **k):
        raise V2Unavailable("direct search is off: knowledge comes from Gridscan API Agent V2")

    async def group_search(self, *a, **k):
        raise V2Unavailable("direct search is off: knowledge comes from Gridscan API Agent V2")

    async def reference_scores(self, *a, **k):
        raise V2Unavailable("direct search is off: knowledge comes from Gridscan API Agent V2")

    # ── Gridscan API Agent V2 ──
    def _headers(self, workspace: str = "") -> dict:
        token = self.config.gridscan_agent_token
        h = {"X-API-Key": token} if token else {}
        if workspace:
            h["X-Workspace-Id"] = workspace
        return h

    async def _post(self, path: str, workspace: str, body: dict) -> dict:
        if not self.config.gridscan_agent_url:
            raise V2Unavailable("GRIDSCAN_AGENT_URL is not set")
        try:
            async with httpx.AsyncClient(timeout=V2_TIMEOUT) as c:
                r = await c.post(f"{self.config.gridscan_agent_url}{path}", json=body, headers=self._headers(workspace))
        except httpx.HTTPError as e:
            raise V2Unavailable(f"Gridscan API Agent V2 not reachable ({type(e).__name__})") from e
        if r.status_code != 200:
            try:
                detail = str(r.json().get("detail") or "")[:200]
            except ValueError:
                detail = ""
            raise V2Unavailable(f"Gridscan API Agent V2 answered HTTP {r.status_code}" + (f": {detail}" if detail else ""))
        return r.json()

    async def _evidence(self, query: str, workspace: str, limit: int, entry_ids=None) -> dict:
        body = {"query": query[:1000], "groups": list(KB_DRAFT_GROUPS), "limit": limit}
        if entry_ids:
            body["entry_ids"] = list(entry_ids)[:100]
        data = await self._post("/api/evidence", workspace, body)
        errors = data.get("errors") or {}
        if errors and not any(data.get("groups", {}).values()):
            raise V2Unavailable("Knowledge Base search failed: " + "; ".join(
                str((e or {}).get("message"))[:120] for e in errors.values()))
        for g, e in errors.items():
            logger.error(f"V2 evidence group={g} failed: {e}")
        return data.get("groups") or {}

    async def _entries(self, workspace: str, ids: list[str]) -> dict[str, dict]:
        out: dict[str, dict] = {}
        for i in range(0, len(ids), 20):
            data = await self._post("/api/evidence/entries", workspace, {"entry_ids": ids[i:i + 20]})
            for e in data.get("entries") or []:
                out[e["entry_id"]] = e
        return out

    @staticmethod
    def _row(h: dict) -> dict:
        return {"id": h.get("chunk_id") or f"{h.get('entry_id')}:0", "source_id": h.get("entry_id"),
                "title": h.get("title"), "content": h.get("content") or "", "part": h.get("part"),
                "parts": h.get("parts"), "priority": h.get("priority") or 0, "type": h.get("type"),
                "url": h.get("url"), "tags": h.get("tags") or [], "data_class": h.get("data_class"),
                "rrf": h.get("score") or 0.0}

    # ── retrieval with BridgeBot's evidence rules ──
    async def draft_evidence(self, query: str, instance_id: str, linked_ids: list[str], ticket_id=None,
                             own_ids=()) -> dict:
        linked = frozenset(linked_ids or [])
        own = str(ticket_id).strip() if ticket_id is not None and str(ticket_id).strip() else None
        own_ids = frozenset(str(i) for i in own_ids or ())
        evidence, sent, own_left_out = {}, set(), set()
        main, extra, error = {}, {}, None
        if (query or "").strip():
            try:
                main = await self._evidence(query, instance_id, V2_GROUP_LIMIT)
                if linked:
                    extra = await self._evidence(query, instance_id, V2_LINKED_LIMIT, entry_ids=sorted(linked))
            except V2Unavailable as e:
                error = str(e)
                logger.error(f"Knowledge retrieval through Gridscan API Agent V2 failed: {e}")
        for group in KB_DRAFT_GROUPS:
            ranked = [self._row(h) for h in main.get(group) or []]
            best = max((r["rrf"] for r in ranked), default=0.0)
            for r in ranked:
                r["linked"] = r["source_id"] in linked
                r["boosted"] = r["linked"] and best > 0 and r["rrf"] >= V2_LINK_BOOST_SHARE * best
                r["score"] = r["rrf"] * (KB_LINK_BOOST if r["boosted"] else 1.0)
            ranked.sort(key=lambda r: r["score"], reverse=True)
            have = {r["id"] for r in ranked}
            ranked += [{**r, "linked": True, "boosted": False, "score": r["rrf"]}
                       for r in (self._row(h) for h in extra.get(group) or []) if r["id"] not in have]
            if own is not None or own_ids:
                own_left_out |= {r["source_id"] for r in ranked if is_own_entry(r, own, own_ids)}
                ranked = [r for r in ranked if not is_own_entry(r, own, own_ids)]
            if group == "ticket_solutions":
                ranked = await self.pair_solution_evidence(instance_id, ranked)
            context, used = self.group_context(ranked, group)
            evidence[group] = {
                "context": context, "entries": used, "candidates": len(ranked),
                "ranked": [{"part_id": r["id"], "source_id": r["source_id"], "title": r.get("title"),
                            "part": r.get("part"), "parts": r.get("parts"), "priority": r.get("priority") or 0,
                            "bm25": None, "similarity": None, "rrf": r.get("rrf"), "score": r.get("score"),
                            "linked": r.get("linked"), "boosted": r.get("boosted")} for r in ranked[:15]],
            }
            sent |= {e["source_id"] for e in used}
        try:
            linkable = await self.linkable_sources(instance_id, sorted(linked - sent))
        except V2Unavailable as e:
            linkable, error = {}, error or str(e)
        excluded = [{**entry_view(src), "linked": True} for src in linkable.values()
                    if not is_own_entry(src, own, own_ids)]
        evidence["linked_not_sent"] = sorted(excluded, key=lambda e: (e["title"] or "").lower())
        evidence["own_ticket_left_out"] = sorted(own_left_out)
        evidence["retrieval"] = {"backend": "gridscan_agent_v2", "error": error}
        return evidence

    async def pair_solution_evidence(self, instance_id: str, ranked: list[dict]) -> list[dict]:
        source_ids = list(dict.fromkeys(r["source_id"] for r in ranked
                                        if "zendesk-reviewed-solution" in (r.get("tags") or [])))
        if not source_ids:
            return ranked
        try:
            entries = await self._entries(instance_id, source_ids)
        except V2Unavailable as e:
            logger.error(f"Saved solution texts unavailable: {e}")
            entries = {}
        pairs = {}
        for sid, e in entries.items():
            if e.get("is_active") is False:
                continue
            issue, sep, solution = (e.get("content") or "").partition(SOLUTION_SEPARATOR)
            limit = next((n for prefix, n in SOLUTION_ISSUE_PREFIXES if issue.startswith(prefix)), None)
            if sep and limit:
                issue = issue[:limit] + ("…" if len(issue) > limit else "")
                solution = solution[:2200] + ("…" if len(solution) > 2200 else "")
                pairs[sid] = f"{issue}{sep}{solution}"
        evidence, seen = [], set()
        for r in ranked:
            sid = r["source_id"]
            if sid not in pairs:
                evidence.append(r)
            elif sid not in seen:
                evidence.append({**r, "content": pairs[sid], "part": 1, "parts": 1})
                seen.add(sid)
        return evidence

    async def linkable_sources(self, instance_id: str, source_ids: list[str]) -> dict[str, dict]:
        if not source_ids:
            return {}
        entries = await self._entries(instance_id, list(source_ids))
        return {sid: {"id": sid, "title": e.get("title"), "type": e.get("type"), "url": e.get("url"),
                      "tags": e.get("tags") or [], "is_active": e.get("is_active", True)} for sid, e in entries.items()}

    async def source_texts(self, instance_id: str, source_ids: list[str]) -> dict[str, dict]:
        if not source_ids:
            return {}
        try:
            entries = await self._entries(instance_id, list(source_ids))
        except V2Unavailable as e:
            logger.error(f"Tech Note texts unavailable: {e}")
            return {}
        return {sid: {"id": sid, "title": e.get("title"), "content": e.get("content") or ""}
                for sid, e in entries.items() if e.get("is_active") is not False}
