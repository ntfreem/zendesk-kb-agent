"""BridgeBot knowledge base retrieval (same tables, chunking, embeddings and ranking as BridgeBot)."""
import asyncio
import logging
import re
import threading

import asyncpg

from .config import AgentConfig

logger = logging.getLogger("ticket_agent.kb")

KB_EMBED_MODEL = "BAAI/bge-small-en-v1.5"  # 384 dimensions
KB_CHUNK_CHARS = 900
KB_CHUNK_OVERLAP = 150
KB_MAX_CHUNKS = 2000
KB_SEARCH_CANDIDATES = 40
KB_RRF_K = 60

_KB_STOPWORDS = frozenset("""
a about above after again against all am an and any are as at be because been before being
below between both but by can cannot could did do does doing down during each few for from
further had has have having he her here hers him his how i if in into is it its itself just
let me more most my no nor not now of off on once only or other our out over own same she
should so some such than that the their them then there these they this those through to
too under until up very was we were what when where which while who whom why will with would
you your yours hi hello hey please thanks thank tell know want need get got make way thing
things anything something someone good bad best really also any much many lot im ive dont
cant wont isnt arent doesnt didnt whats hows
""".split())

# Saved ticket entries no longer name their ticket (BridgeBot cleans them); this tag marks them instead.
SOLUTION_TAG = "zendesk-ticket-solution"
_KB_ZENDESK_TICKET_URL_RE = re.compile(r"^https://[A-Za-z0-9-]+\.zendesk\.com/agent/tickets/(\d+)$")
_KB_TICKET_SOLUTION_SQL = (
    "(COALESCE(s.url, '') ~ '^https://[A-Za-z0-9-]+\\.zendesk\\.com/agent/tickets/[0-9]+$' "
    "OR EXISTS (SELECT 1 FROM unnest(COALESCE(s.tags, '{}'::text[])) AS tag "
    "WHERE tag LIKE 'zendesk-ticket-%'))"
)
KB_DRAFT_GROUPS = ("knowledge", "ticket_solutions", "urls", "documents")
GROUP_LABELS = {"knowledge": "FAQs and Tech Notes", "ticket_solutions": "Past ticket solutions",
                "urls": "Web pages", "documents": "Documents"}
SOLUTION_SEPARATOR = "\n\nReviewed solution:\n"
# A saved solution's issue text: BridgeBot's reviewed AI summary (its spec 028) or, for entries
# saved without one, the ticket description. Each with the length sent alongside the solution.
SOLUTION_ISSUE_PREFIXES = (("Ticket summary:\n", 2000), ("Ticket description:\n", 1000))
_KB_GROUP_FILTERS = {
    "knowledge": f"AND s.type IN ('faq', 'tech_note') AND NOT {_KB_TICKET_SOLUTION_SQL}",
    "ticket_solutions": f"AND {_KB_TICKET_SOLUTION_SQL}",
    "urls": f"AND s.type = 'url' AND NOT {_KB_TICKET_SOLUTION_SQL}",
    "documents": f"AND s.type = 'document' AND NOT {_KB_TICKET_SOLUTION_SQL}",
    "linkable": "",
}
_KB_GROUP_BUDGETS = {"knowledge": (8, 16000), "ticket_solutions": (6, 12000),
                     "urls": (6, 12000), "documents": (6, 12000)}
KB_LINK_BOOST = 1.5
KB_LINK_BM25_SHARE = 0.6
KB_LINK_SIM_MARGIN = 0.05
KB_LINK_SIM_MARGIN_BOTH = 0.15
KB_LINK_GLOBAL_BM25_SHARE = 0.3
KB_LINK_GLOBAL_SIM_MARGIN = 0.15
KB_LINK_EXTRA_PARTS = 3
KB_LINK_EXTRA_CHARS = 6000

_BM25_INDEX_CHECK = """
SELECT COUNT(*) FROM pg_class c JOIN pg_am a ON c.relam = a.oid
JOIN pg_index i ON i.indexrelid = c.oid JOIN pg_class t ON i.indrelid = t.oid
WHERE a.amname = 'bm25' AND t.relname = 'knowledge_chunks'
"""
# (parse expression, score function) by pg_search version: <0.19 paradedb.*, 0.19 pdb.*, >=0.20 both.
_BM25_VARIANTS = [("paradedb.parse({q}, lenient => true)", "paradedb.score"),
                  ("pdb.parse({q}, lenient => true)", "pdb.score"),
                  ("paradedb.parse({q})", "paradedb.score")]


ITERATIVE_SCAN_SQL = "SET LOCAL hnsw.iterative_scan = relaxed_order"


def _version_tuple(v: str) -> tuple:
    return tuple(int(x) for x in re.findall(r"\d+", v or "")[:3])


_CHUNK_COLUMNS = "c.id, c.source_id, c.title, c.content, c.part, c.parts, s.priority, s.type, s.url, s.tags"


def chunk_text(text: str) -> list[str]:
    """Windows of about KB_CHUNK_CHARS, cut at a paragraph, sentence or line break, with overlap."""
    out: list[str] = []
    pos, n = 0, len(text)
    while pos < n and len(out) < KB_MAX_CHUNKS:
        end = min(n, pos + KB_CHUNK_CHARS)
        if end < n:
            window = text[pos:end]
            cut = max(window.rfind("\n\n"), window.rfind(". "), window.rfind("\n"))
            if cut > KB_CHUNK_CHARS // 2:
                end = pos + cut + 1
        piece = text[pos:end].strip()
        if piece:
            out.append(piece)
        if end >= n:
            break
        pos = max(end - KB_CHUNK_OVERLAP, pos + 1)
    return out


def sanitize_query(raw: str) -> str:
    return re.sub(r'[+\-!(){}\[\]^"~*?:\\/]', ' ', raw or "").strip()


def bm25_terms(query: str) -> list[str]:
    words = re.findall(r"[A-Za-z0-9]+", sanitize_query(query))
    return [w for w in words if len(w) > 1 and w.lower() not in _KB_STOPWORDS]


def solution_ticket(source: dict) -> int | None:
    match = _KB_ZENDESK_TICKET_URL_RE.match(source.get("url") or "")
    if match:
        return int(match.group(1))
    for tag in source.get("tags") or []:
        if tag.startswith("zendesk-ticket-") and tag[15:].isdigit():
            return int(tag[15:])
    return None


def kb_kind(source: dict) -> str:
    if solution_ticket(source) is not None or SOLUTION_TAG in (source.get("tags") or []):
        return "ticket_solution"
    return source.get("type") or "faq"


def is_own_entry(source: dict, own_ticket, own_ids) -> bool:
    """Whether a row or entry is the analysed ticket's own saved entry: by BridgeBot's mapping (own_ids,
    for entries without a ticket number) or, for older entries, by the ticket number they carry."""
    sid = source.get("source_id") or source.get("id")
    return (sid is not None and str(sid) in own_ids) or (own_ticket is not None and str(solution_ticket(source)) == own_ticket)


def entry_view(source: dict) -> dict:
    return {"source_id": source["id"], "title": source.get("title"), "type": source.get("type"),
            "kind": kb_kind(source), "url": source.get("url"), "is_active": source.get("is_active", True),
            "solution_ticket": solution_ticket(source)}


def vector_literal(values) -> str:
    return "[" + ",".join(f"{float(v):.6f}" for v in values) + "]"


class KnowledgeBase:
    def __init__(self, config: AgentConfig):
        self.config = config
        self.pool: asyncpg.Pool | None = None
        self.bm25_mode = "unavailable"  # paradedb | fulltext | unavailable
        self.vector_ready = False
        self.error: str | None = None
        self.bm25_error: str | None = None
        self.bm25_variant: tuple[str, str] = _BM25_VARIANTS[0]
        self.pg_search_version: str | None = None
        self.pgvector_version: str | None = None
        self.iterative_scan = False
        self.vector_error: str | None = None
        self.vector_runtime_error: str | None = None  # last query-time failure; cleared by the next success
        self.bm25_runtime_error: str | None = None
        self._embedder = None
        self._embedder_failed = False
        self._lock = threading.Lock()

    async def init(self) -> None:
        self.pool = await asyncpg.create_pool(self.config.database_url, min_size=1, max_size=5,
                                              timeout=10, command_timeout=30)
        await self.refresh_status()

    async def refresh_status(self) -> None:
        async with self.pool.acquire() as conn:
            tables = await conn.fetchval(
                "SELECT count(*) FROM information_schema.tables "
                "WHERE table_name IN ('knowledge_sources_index', 'knowledge_chunks')")
            if tables < 2:
                self.bm25_mode, self.vector_ready = "unavailable", False
                self.error = "KB tables knowledge_sources_index / knowledge_chunks not found"
                return
            self.error = None
            versions = {r["extname"]: r["extversion"] for r in await conn.fetch(
                "SELECT extname, extversion FROM pg_extension WHERE extname IN ('pg_search', 'vector')")}
            self.pg_search_version, self.pgvector_version = versions.get("pg_search"), versions.get("vector")
            self.bm25_mode, self.bm25_error = "fulltext", None
            if await conn.fetchval(_BM25_INDEX_CHECK):
                await self._probe_bm25(conn)
            has_column = bool(await conn.fetchval(
                "SELECT count(*) FROM information_schema.columns "
                "WHERE table_name = 'knowledge_chunks' AND column_name = 'embedding'"))
            await self._probe_vector(conn, has_column)

    async def _probe_bm25(self, conn) -> None:
        """Pick the ParadeDB query syntax this pg_search version accepts (paradedb.* vs pdb.*, lenient)."""
        errors = []
        for parse, score in _BM25_VARIANTS:
            try:
                await conn.fetch(f"SELECT {score}(c.id) FROM knowledge_chunks c "
                                 f"WHERE c.id @@@ {parse.format(q='$1')} LIMIT 1", "probe")
                self.bm25_mode, self.bm25_variant = "paradedb", (parse, score)
                return
            except Exception as e:
                errors.append(f"{parse.split('(')[0]}/{score}: {e}")
        self.bm25_error = "ParadeDB bm25 index found but no query syntax worked; using full-text ranking. " + \
            " | ".join(errors)
        logger.error(self.bm25_error)

    async def _probe_vector(self, conn, has_column: bool) -> None:
        self.vector_ready, self.vector_error = False, None
        if not has_column:
            return
        if not self.pgvector_version:
            self.vector_error = "knowledge_chunks.embedding exists but the pgvector extension is not installed"
            return
        self.iterative_scan = _version_tuple(self.pgvector_version) >= (0, 8)
        try:
            await conn.fetch("SELECT embedding <=> embedding FROM knowledge_chunks WHERE embedding IS NOT NULL LIMIT 1")
            self.vector_ready = True
        except Exception as e:
            self.vector_error = f"Vector distance query failed: {e}"
            logger.error(self.vector_error)

    async def close(self) -> None:
        if self.pool:
            await self.pool.close()

    # ── embeddings ──
    def _load_embedder(self):
        with self._lock:
            if self._embedder is None and not self._embedder_failed:
                try:
                    from fastembed import TextEmbedding
                    self._embedder = TextEmbedding(KB_EMBED_MODEL, cache_dir=self.config.embed_cache_dir)
                    logger.info(f"Loaded {KB_EMBED_MODEL}")
                except Exception as e:
                    self._embedder_failed = True
                    logger.warning(f"Embeddings unavailable, BM25 only: {e}")
        return self._embedder

    @property
    def vector_status(self) -> dict:
        """Real vector capability: column + pgvector + distance probe + embedder + last query outcome."""
        error = self.vector_error or self.vector_runtime_error or \
            ("embedding model failed to load" if self._embedder_failed else None)
        return {"ok": self.vector_ready and not error, "error": error, "pgvector_version": self.pgvector_version,
                "iterative_scan": self.iterative_scan, "embedder": self.embedder_status}

    @property
    def embedder_status(self) -> str:
        return "ready" if self._embedder else ("failed" if self._embedder_failed else "not_loaded")

    async def warm_embedder(self) -> None:
        await asyncio.to_thread(self._load_embedder)

    async def embed_query(self, text: str) -> str | None:
        def run():
            model = self._load_embedder()
            return vector_literal(next(iter(model.query_embed([text])))) if model else None
        try:
            return await asyncio.to_thread(run)
        except Exception as e:
            logger.warning(f"Query embedding failed: {e}")
            return None

    async def embed_passages(self, texts: list[str]) -> list[str] | None:
        def run():
            model = self._load_embedder()
            return [vector_literal(v) for v in model.passage_embed(texts)] if model else None
        return await asyncio.to_thread(run)

    # ── search primitives ──
    async def bm25_rows(self, instance_id: str, terms: list[str], source_filter: str = "") -> list[dict]:
        if not terms or self.bm25_mode == "unavailable":
            return []
        parse, score = self.bm25_variant
        try:
            rows = await self._bm25_query(instance_id, terms, source_filter, parse, score)
        except Exception as e:
            self.bm25_runtime_error = f"Keyword search failed at query time: {e}"
            logger.error(self.bm25_runtime_error)
            return []
        self.bm25_runtime_error = None
        return rows

    async def _bm25_query(self, instance_id, terms, source_filter, parse, score) -> list[dict]:
        async with self.pool.acquire() as conn:
            if self.bm25_mode == "paradedb":
                rows = await conn.fetch(
                    f"SELECT {_CHUNK_COLUMNS}, {score}(c.id) AS bm25_score "
                    "FROM knowledge_chunks c JOIN knowledge_sources_index s ON s.id = c.source_id "
                    "WHERE c.instance_id = $1 AND s.is_active = true "
                    f"AND c.id @@@ {parse.format(q='$2')} " + source_filter +
                    f" ORDER BY {score}(c.id) DESC LIMIT $3",
                    instance_id, " ".join(terms), KB_SEARCH_CANDIDATES)
            else:  # local fallback without pg_search: Postgres full-text ranking over the same parts
                rows = await conn.fetch(
                    f"SELECT {_CHUNK_COLUMNS}, ts_rank_cd(to_tsvector('english', c.title || ' ' || c.content), "
                    "to_tsquery('english', $2))::float8 AS bm25_score "
                    "FROM knowledge_chunks c JOIN knowledge_sources_index s ON s.id = c.source_id "
                    "WHERE c.instance_id = $1 AND s.is_active = true "
                    "AND to_tsvector('english', c.title || ' ' || c.content) @@ to_tsquery('english', $2) "
                    + source_filter + " ORDER BY bm25_score DESC LIMIT $3",
                    instance_id, " | ".join(terms), KB_SEARCH_CANDIDATES)
        return [dict(r) for r in rows]

    async def vector_rows(self, query: str, instance_id: str, source_filter: str = "") -> list[dict]:
        if not self.vector_ready or not (query or "").strip():
            return []
        vector = await self.embed_query(query)
        if vector is None:
            return []
        try:
            async with self.pool.acquire() as conn:
                async with conn.transaction():
                    if self.iterative_scan:  # pgvector >= 0.8 only
                        await conn.execute(ITERATIVE_SCAN_SQL)
                    rows = await conn.fetch(
                        f"SELECT {_CHUNK_COLUMNS}, 1 - (c.embedding <=> $2::vector) AS similarity "
                        "FROM knowledge_chunks c JOIN knowledge_sources_index s ON s.id = c.source_id "
                        "WHERE c.instance_id = $1 AND s.is_active = true AND c.embedding IS NOT NULL "
                        + source_filter + " ORDER BY c.embedding <=> $2::vector LIMIT $3",
                        instance_id, vector, KB_SEARCH_CANDIDATES)
        except Exception as e:
            self.vector_runtime_error = f"Vector search failed at query time (results were keyword-only): {e}"
            logger.error(self.vector_runtime_error)
            return []
        self.vector_runtime_error = None
        return [dict(r) for r in rows if r["similarity"] >= self.config.min_similarity]

    @staticmethod
    def fuse(bm25: list[dict], vector: list[dict]) -> list[dict]:
        fused: dict[str, dict] = {}
        for ranking in (bm25, vector):
            for rank, r in enumerate(ranking, 1):
                entry = fused.setdefault(r["id"], {**r, "rrf": 0.0})
                entry["rrf"] += 1.0 / (KB_RRF_K + rank)
        return sorted(fused.values(), key=lambda r: r["rrf"] * (1.0 + (r.get("priority") or 0) * 0.1), reverse=True)

    async def reference_scores(self, query: str, instance_id: str) -> tuple[float, float]:
        rows = await self.bm25_rows(instance_id, bm25_terms(query))
        vrows = await self.vector_rows(query, instance_id)
        return (max((r["bm25_score"] for r in rows), default=0.0),
                max((r["similarity"] for r in vrows), default=0.0))

    async def group_search(self, query: str, instance_id: str, group: str,
                           linked_ids: frozenset = frozenset(), reference=None) -> list[dict]:
        source_filter = _KB_GROUP_FILTERS[group]
        rows = await self.bm25_rows(instance_id, bm25_terms(query), source_filter)
        vrows = await self.vector_rows(query, instance_id, source_filter)
        ranked = self.fuse(rows, vrows)
        base = {r["id"]: r["rrf"] * (1.0 + (r.get("priority") or 0) * 0.1) for r in ranked}
        bm25 = {r["id"]: r["bm25_score"] for r in rows}
        sims = {r["id"]: r["similarity"] for r in vrows}
        best_bm25, best_sim = max(bm25.values(), default=0.0), max(sims.values(), default=0.0)
        ref_bm25, ref_sim = reference or (best_bm25, best_sim)
        for r in ranked:
            r["linked"] = r["source_id"] in linked_ids
            part_bm25, part_sim = bm25.get(r["id"]), sims.get(r["id"])
            r["bm25_score"], r["similarity"] = part_bm25, part_sim
            bm25_strong = part_bm25 is not None and part_bm25 >= KB_LINK_BM25_SHARE * best_bm25
            if part_bm25 is not None and part_sim is not None:
                strong = bm25_strong and part_sim >= best_sim - KB_LINK_SIM_MARGIN_BOTH
            else:
                strong = bm25_strong or (part_sim is not None and part_sim >= best_sim - KB_LINK_SIM_MARGIN)
            near_best = (ref_bm25 > 0 and (part_bm25 or 0.0) >= KB_LINK_GLOBAL_BM25_SHARE * ref_bm25) or \
                        (part_sim is not None and part_sim >= ref_sim - KB_LINK_GLOBAL_SIM_MARGIN)
            r["boosted"] = r["linked"] and strong and near_best
            r["score"] = base[r["id"]] * (KB_LINK_BOOST if r["boosted"] else 1.0)
        ranked.sort(key=lambda r: r["score"], reverse=True)
        return ranked

    @staticmethod
    def part_label(r: dict) -> str:
        kind, title = kb_kind(r), r.get("title") or "Untitled"
        part = f" — part {r['part']} of {r['parts']}" if (r.get("parts") or 1) > 1 else ""
        if kind == "ticket_solution":
            text = f"[Saved solution from a Zendesk ticket: {title}{part}]"
        elif kind == "url":
            text = f"[Web page {r.get('url') or ''}: {title}{part}]"
        elif kind == "document":
            text = f"[Uploaded document: {title}{part}]"
        else:
            text = f"[{'Tech Note' if kind == 'tech_note' else 'FAQ'}: {title}{part}]"
        return text + (" (linked to this ticket by an agent)" if r.get("linked") else "")

    def group_context(self, ranked: list[dict], group: str) -> tuple[str, list[dict]]:
        max_parts, max_chars = _KB_GROUP_BUDGETS[group]
        chunks, used, total = [], {}, 0

        def take(r: dict) -> str:
            used.setdefault(r["source_id"], {"source_id": r["source_id"], "title": r.get("title"),
                                             "kind": kb_kind(r), "url": r.get("url"),
                                             "solution_ticket": solution_ticket(r),
                                             "linked": bool(r.get("linked"))})
            return f"{self.part_label(r)}\n{r['content']}"

        for r in ranked[:max_parts]:
            chunk = f"{self.part_label(r)}\n{r['content']}"
            if total + len(chunk) > max_chars:
                break
            chunks.append(take(r))
            total += len(chunk)
        extra_parts = extra_chars = 0
        for r in ranked:
            if extra_parts >= KB_LINK_EXTRA_PARTS:
                break
            if not r.get("linked") or r["source_id"] in used:
                continue
            chunk = f"{self.part_label(r)}\n{r['content']}"
            if extra_chars + len(chunk) > KB_LINK_EXTRA_CHARS:
                continue
            chunks.append(take(r))
            extra_parts += 1
            extra_chars += len(chunk)
        return "\n\n".join(chunks), list(used.values())

    async def pair_solution_evidence(self, instance_id: str, ranked: list[dict]) -> list[dict]:
        """Send a saved ticket solution as its summary (≤2,000) or description (≤1,000) plus its
        reviewed solution (≤2,200)."""
        source_ids = list(dict.fromkeys(r["source_id"] for r in ranked
                                        if "zendesk-reviewed-solution" in (r.get("tags") or [])))
        if not source_ids:
            return ranked
        async with self.pool.acquire() as conn:
            sources = await conn.fetch(
                "SELECT id, content FROM knowledge_sources_index "
                "WHERE instance_id = $1 AND id = ANY($2::text[]) AND is_active", instance_id, source_ids)
        pairs = {}
        for source in sources:
            issue, sep, solution = source["content"].partition(SOLUTION_SEPARATOR)
            limit = next((n for prefix, n in SOLUTION_ISSUE_PREFIXES if issue.startswith(prefix)), None)
            if sep and limit:
                issue = issue[:limit] + ("…" if len(issue) > limit else "")
                solution = solution[:2200] + ("…" if len(solution) > 2200 else "")
                pairs[source["id"]] = f"{issue}{sep}{solution}"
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
        async with self.pool.acquire() as conn:
            rows = await conn.fetch(
                "SELECT s.id, s.title, s.type, s.url, s.tags, s.is_active FROM knowledge_sources_index s "
                "WHERE s.instance_id = $1 AND s.id = ANY($2::text[])", instance_id, source_ids)
        return {r["id"]: dict(r) for r in rows}

    async def source_texts(self, instance_id: str, source_ids: list[str]) -> dict[str, dict]:
        """Full title and content of the given sources (e.g. the Tech Notes shown in the summary)."""
        if not source_ids:
            return {}
        async with self.pool.acquire() as conn:
            rows = await conn.fetch(
                "SELECT id, title, content FROM knowledge_sources_index "
                "WHERE instance_id = $1 AND id = ANY($2::text[]) AND is_active", instance_id, source_ids)
        return {r["id"]: dict(r) for r in rows}

    async def draft_evidence(self, query: str, instance_id: str, linked_ids: list[str],
                             ticket_id=None, own_ids=()) -> dict:
        """All four group searches in priority order, plus linked entries that weren't sent.
        ticket_id: the ticket being analysed. Its own saved solutions are left out: evidence about a
        ticket can't come from an earlier analysis of the same ticket. own_ids: its saved entry, as BridgeBot
        maps it (entries no longer carry the ticket number)."""
        linked = frozenset(linked_ids or [])
        own = str(ticket_id).strip() if ticket_id is not None and str(ticket_id).strip() else None
        own_ids = frozenset(str(i) for i in own_ids or ())
        evidence, sent, own_left_out = {}, set(), set()
        try:
            reference = await self.reference_scores(query, instance_id) if linked else None
        except Exception as e:
            logger.error(f"reference search failed: {e}")
            reference = None
        for group in KB_DRAFT_GROUPS:
            try:
                ranked = await self.group_search(query, instance_id, group, linked, reference)
            except Exception as e:
                logger.error(f"KB search failed group={group}: {e}")
                ranked = []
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
                            "bm25": r.get("bm25_score"), "similarity": r.get("similarity"),
                            "rrf": r.get("rrf"), "score": r.get("score"), "linked": r.get("linked"),
                            "boosted": r.get("boosted")} for r in ranked[:15]],
            }
            sent |= {e["source_id"] for e in used}
        excluded = [{**entry_view(src), "linked": True}
                    for src in (await self.linkable_sources(instance_id, sorted(linked - sent))).values()
                    if not is_own_entry(src, own, own_ids)]
        evidence["linked_not_sent"] = sorted(excluded, key=lambda e: (e["title"] or "").lower())
        evidence["own_ticket_left_out"] = sorted(own_left_out)
        return evidence

    # ── browsing ──
    async def list_entries(self, instance_id: str, q: str = "", group: str = "", limit: int = 100) -> list[dict]:
        source_filter = _KB_GROUP_FILTERS.get(group, "") if group else ""
        args = [instance_id, limit]
        where = "s.instance_id = $1 "
        if q:
            args.append("%" + q.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%")
            where += "AND (s.title ILIKE $3 OR s.content ILIKE $3) "
        async with self.pool.acquire() as conn:
            rows = await conn.fetch(
                "SELECT s.id, s.title, s.type, s.url, s.tags, s.is_active, s.priority, s.updated_at, "
                "left(s.content, 280) AS preview, "
                "(SELECT count(*) FROM knowledge_chunks c WHERE c.source_id = s.id) AS parts "
                f"FROM knowledge_sources_index s WHERE {where}{source_filter} "
                "ORDER BY s.priority DESC, s.title LIMIT $2", *args)
        return [{**entry_view(dict(r)), "priority": r["priority"], "updated_at": r["updated_at"],
                 "preview": r["preview"], "parts": r["parts"], "tags": list(r["tags"] or [])} for r in rows]

    async def group_counts(self, instance_id: str) -> dict:
        counts = {}
        async with self.pool.acquire() as conn:
            for group in KB_DRAFT_GROUPS:
                counts[group] = await conn.fetchval(
                    "SELECT count(*) FROM knowledge_sources_index s WHERE s.instance_id = $1 AND s.is_active "
                    + _KB_GROUP_FILTERS[group], instance_id)
            counts["parts"] = await conn.fetchval(
                "SELECT count(*) FROM knowledge_chunks WHERE instance_id = $1", instance_id)
            counts["embedded_parts"] = await conn.fetchval(
                "SELECT count(*) FROM knowledge_chunks WHERE instance_id = $1 AND embedding IS NOT NULL",
                instance_id) if self.vector_ready else 0
        return counts

    async def count_sources(self, instance_id: str, source_ids: list[str]) -> int:
        async with self.pool.acquire() as conn:
            return await conn.fetchval("SELECT count(*) FROM knowledge_sources_index "
                                       "WHERE instance_id = $1 AND id = ANY($2::text[])", instance_id, source_ids)

    async def instances(self) -> list[str]:
        async with self.pool.acquire() as conn:
            return [r["instance_id"] for r in await conn.fetch(
                "SELECT DISTINCT instance_id FROM knowledge_sources_index ORDER BY 1 LIMIT 50")]
