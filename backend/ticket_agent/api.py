"""HTTP API for calling apps (BridgeBot) and the operator test UI.

Every /api route needs a key: a workspace key from BridgeBot (its own workspaces only) or the operator key
(every workspace). See auth.py."""
import asyncio
import logging
from contextlib import asynccontextmanager
from typing import Any, Optional

import asyncpg
from fastapi import APIRouter, Depends, FastAPI, HTTPException, Query
from pydantic import BaseModel, ConfigDict, Field
from starlette.middleware.cors import CORSMiddleware

from .agent import TicketAnalysisAgent
from .auth import KEY_SQL, AccessGuard, KeysUnavailable, Principal, parse_origins
from .config import AgentConfig
from .kb import GROUP_LABELS, KB_DRAFT_GROUPS, KB_EMBED_MODEL
from .llm import LLMError
from .onchain import health as gridscan_health
from .samples import SAMPLE_TICKETS

logger = logging.getLogger("ticket_agent.api")


class Comment(BaseModel):
    """Zendesk/BridgeBot comment as-is; unknown Zendesk fields (html_body, via, metadata...) are kept."""
    model_config = ConfigDict(extra="allow")
    id: Optional[int | str] = None
    author_id: Optional[int | str] = None
    created_at: Optional[str] = None
    public: Optional[bool] = True
    body: Optional[str] = ""
    plain_body: Optional[str] = None
    attachments: Optional[list[dict[str, Any] | str]] = None
    role: Optional[str] = None


class Ticket(BaseModel):
    model_config = ConfigDict(extra="allow")
    id: Optional[int | str] = None
    subject: Optional[str] = ""
    status: Optional[str] = ""
    requester_id: Optional[int | str] = None
    description: Optional[str] = ""
    comments: list[Comment] = []


class Spam(BaseModel):
    """BridgeBot's spam review for the ticket: suspected (its AI check) or spam (an operator's decision)."""
    state: str = Field(max_length=20)
    reason: str = Field("", max_length=2000)


class AnalyzeRequest(BaseModel):
    instance_id: str = Field(min_length=1)
    ticket: Optional[Ticket] = None
    query: str = Field("", max_length=20000)
    model: Optional[str] = None
    api_key: Optional[str] = None
    persona: str = ""
    bot_name: str = ""
    custom_instructions: str = ""
    summary_instructions: str = ""
    linked_source_ids: list[str] = []
    # The ticket's own saved Knowledge Base entry, from BridgeBot's mapping (entries don't name their ticket).
    own_source_ids: list[str] = Field([], max_length=20)
    chunk_chars: Optional[int] = Field(None, ge=2000, le=200000)
    dry_run: bool = False  # test mode: nothing is written to the database
    spam: Optional[Spam] = None


class SearchRequest(BaseModel):
    instance_id: str = Field(min_length=1)
    query: str = Field(min_length=1, max_length=4000)
    linked_source_ids: list[str] = []


def create_app(config: AgentConfig | None = None) -> FastAPI:
    config = config or AgentConfig.from_env()
    agent_holder: dict = {}

    async def lookup_key(key_id: str):
        """A workspace key's kb_api_keys row (read on every request, so revoked keys stop at once)."""
        a = agent_holder.get("agent")
        if a is None:
            raise KeysUnavailable("starting")
        if a.kb.pool is None:
            await connect()
        if a.kb.pool is None:
            raise KeysUnavailable("database not connected")
        try:
            async with a.kb.pool.acquire(timeout=10) as conn:
                row = await conn.fetchrow(KEY_SQL, key_id)
        except (asyncpg.UndefinedTableError, asyncpg.InsufficientPrivilegeError) as e:
            guard.keys_error = type(e).__name__  # only the operator key works; /health says why
            return None
        except (asyncpg.PostgresError, asyncpg.InterfaceError, OSError, TimeoutError) as e:
            logger.warning(f"Workspace key lookup failed: {type(e).__name__}")
            raise KeysUnavailable(type(e).__name__) from e
        guard.keys_error = None
        return row

    # Fails fast on a weak operator key; with none set, only workspace keys work.
    guard = AccessGuard(config.access_key, lookup=lookup_key)
    if not config.access_key:
        logger.info("No TICKET_AGENT_ACCESS_KEY: only workspace keys (kb_api_keys, scope ticket.analyze) are accepted")
    origins = parse_origins(config.cors_origins)

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        agent = TicketAnalysisAgent(config)
        agent_holder["agent"] = agent
        await connect()
        warm = asyncio.create_task(agent.kb.warm_embedder())
        yield
        warm.cancel()
        await agent.close()

    app = FastAPI(title="BridgeBot Ticket Analysis Agent", lifespan=lifespan,
                  docs_url=None, redoc_url=None, openapi_url=None)
    router = APIRouter(prefix="/api", dependencies=[Depends(guard)])

    async def connect() -> None:
        try:
            await agent_holder["agent"].initialize()
            agent_holder["db_error"] = None
        except Exception as e:  # keep serving so /health can report it; retried on the next request
            logger.error(f"Database initialisation failed: {e}")
            agent_holder["db_error"] = str(e)

    async def agent() -> TicketAnalysisAgent:
        a = agent_holder["agent"]
        if agent_holder.get("db_error") or a.kb.pool is None:
            await connect()
        if agent_holder.get("db_error") or a.kb.pool is None:
            raise HTTPException(424, f"Database not connected: {agent_holder.get('db_error')}")
        return a

    @router.get("/health")
    async def health(instance_id: str = Query("", max_length=200), who: Principal = Depends(guard)):
        if instance_id.strip():
            who.check(instance_id.strip())
        a = agent_holder["agent"]
        if agent_holder.get("db_error"):
            await connect()
        connected = not agent_holder.get("db_error") and a.kb.pool is not None
        warnings = []
        if connected:
            await a.kb.refresh_status()
            warnings = await a.warnings(instance_id.strip() or None)
        else:
            warnings = [{"code": "database_offline", "message": f"Database not connected: {agent_holder.get('db_error')}"}]
        if not a.config.anthropic_api_key:
            warnings.append({"code": "no_env_api_key", "message": "ANTHROPIC_API_KEY is not set on the server; "
                             "requests must pass api_key."})
        keys = await workspace_keys_status(a) if connected else {"readable": False, "error": "database not connected"}
        return {"ok": connected, "workspace_keys": keys, "operator_key_configured": bool(config.access_key),
                "database": {"connected": connected, "error": agent_holder.get("db_error")
                                              or a.kb.error},
                "bm25_mode": a.kb.bm25_mode, "bm25_error": a.kb.bm25_runtime_error or a.kb.bm25_error,
                "vector_search": a.kb.vector_status["ok"], "vector": a.kb.vector_status,
                "embedder": {"model": KB_EMBED_MODEL, "status": a.kb.embedder_status},
                "min_similarity": a.config.min_similarity,
                "anthropic_key_configured": bool(a.config.anthropic_api_key),
                "models": list(a.config.allowed_models), "default_model": a.config.default_model,
                "chunk_chars": a.config.chunk_chars,
                "gridscan_agent": await gridscan_health(a.config.gridscan_agent_url),
                "warnings": warnings, "database_info": a.database_info(),
                "llm": "Anthropic API via the official SDK; there are no stand-in or mocked responses",
                "groups": [{"key": g, "label": GROUP_LABELS[g], "priority": i}
                           for i, g in enumerate(KB_DRAFT_GROUPS, 1)]}

    async def workspace_keys_status(a) -> dict:
        """Whether workspace keys can be read: BridgeBot's kb_api_keys table and SELECT on it."""
        try:
            async with a.kb.pool.acquire(timeout=10) as conn:
                readable = await conn.fetchval(
                    "SELECT CASE WHEN to_regclass('public.kb_api_keys') IS NULL THEN NULL "
                    "ELSE has_table_privilege('public.kb_api_keys', 'SELECT') END")
        except Exception as e:
            return {"readable": False, "error": type(e).__name__}
        if readable is None:
            return {"readable": False, "error": "kb_api_keys table not found"}
        return {"readable": bool(readable), "error": None if readable else "no SELECT on kb_api_keys"}

    @router.post("/analyze")
    async def analyze(body: AnalyzeRequest, who: Principal = Depends(guard)):
        who.check(body.instance_id)
        request = body.model_dump()
        if not body.ticket and not body.query.strip():
            raise HTTPException(422, "Provide a ticket or a query")
        a = await agent()  # outside the try: a database outage stays a 424, not a 500
        try:
            return await a.analyze(request)
        except ValueError as e:
            raise HTTPException(422, str(e)) from e
        except LLMError as e:
            raise HTTPException(424, str(e)) from e
        except Exception as e:  # already logged to the run table by the agent
            logger.exception("analyze failed")
            raise HTTPException(500, f"Analysis failed: {type(e).__name__}: {e}") from e

    @router.post("/kb/search")
    async def kb_search(body: SearchRequest, who: Principal = Depends(guard)):
        who.check(body.instance_id)
        return await (await agent()).search(body.query, body.instance_id, body.linked_source_ids)

    @router.get("/kb/status")
    async def kb_status(instance_id: str = Query(..., min_length=1), who: Principal = Depends(guard)):
        who.check(instance_id)
        a = await agent()
        return {"instance_id": instance_id, "counts": await a.kb.group_counts(instance_id),
                "instances": who.visible(await a.kb.instances()), "bm25_mode": a.kb.bm25_mode,
                "vector_search": a.kb.vector_status["ok"]}

    @router.get("/kb/entries")
    async def kb_entries(instance_id: str = Query(..., min_length=1), q: str = Query("", max_length=300),
                         group: str = Query(""), limit: int = Query(100, ge=1, le=500),
                         who: Principal = Depends(guard)):
        who.check(instance_id)
        if group and group not in KB_DRAFT_GROUPS:
            raise HTTPException(422, f"group must be one of {', '.join(KB_DRAFT_GROUPS)}")
        return {"entries": await (await agent()).kb.list_entries(instance_id, q.strip(), group, limit)}

    @router.get("/runs")
    async def runs(limit: int = Query(50, ge=1, le=200), who: Principal = Depends(guard)):
        return {"runs": await (await agent()).runs.list(limit, who.scope)}

    @router.get("/runs/{run_id}")
    async def run(run_id: str, who: Principal = Depends(guard)):
        doc = await (await agent()).runs.get(run_id)
        if not doc or not who.allows(doc.get("instance_id") or ""):  # another workspace's run looks missing
            raise HTTPException(404, "Run not found")
        return doc

    @router.get("/samples")
    async def samples():
        return {"samples": SAMPLE_TICKETS}

    app.include_router(router)
    app.add_middleware(CORSMiddleware, allow_credentials=False, allow_origins=origins,
                       allow_methods=["GET", "POST", "OPTIONS"],
                       allow_headers=["X-Access-Key", "Authorization", "Content-Type"])
    return app
