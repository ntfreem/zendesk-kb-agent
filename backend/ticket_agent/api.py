"""HTTP API for calling apps (BridgeBot) and the operator test UI. No authentication yet."""
import asyncio
import logging
import os
from contextlib import asynccontextmanager
from typing import Optional

from fastapi import APIRouter, FastAPI, HTTPException, Query
from pydantic import BaseModel, Field
from starlette.middleware.cors import CORSMiddleware

from .agent import TicketAnalysisAgent
from .config import AgentConfig
from .kb import GROUP_LABELS, KB_DRAFT_GROUPS, KB_EMBED_MODEL
from .llm import LLMError
from .samples import SAMPLE_TICKETS

logger = logging.getLogger("ticket_agent.api")


class Comment(BaseModel):
    id: Optional[int | str] = None
    author_id: Optional[int | str] = None
    created_at: Optional[str] = None
    public: bool = True
    body: str = ""
    attachments: list[str] = []
    role: Optional[str] = None


class Ticket(BaseModel):
    id: Optional[int | str] = None
    subject: str = ""
    status: str = ""
    requester_id: Optional[int | str] = None
    description: str = ""
    comments: list[Comment] = []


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
    chunk_chars: Optional[int] = Field(None, ge=2000, le=200000)


class SearchRequest(BaseModel):
    instance_id: str = Field(min_length=1)
    query: str = Field(min_length=1, max_length=4000)
    linked_source_ids: list[str] = []


def create_app(config: AgentConfig | None = None) -> FastAPI:
    agent_holder: dict = {}

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        agent = TicketAnalysisAgent(config or AgentConfig.from_env())
        agent_holder["agent"] = agent
        try:
            await agent.initialize()
            agent_holder["db_error"] = None
        except Exception as e:  # keep serving so /health can report the problem
            logger.error(f"Database initialisation failed: {e}")
            agent_holder["db_error"] = str(e)
        warm = asyncio.create_task(agent.kb.warm_embedder())
        yield
        warm.cancel()
        await agent.close()

    app = FastAPI(title="BridgeBot Ticket Analysis Agent", lifespan=lifespan)
    router = APIRouter(prefix="/api")

    def agent() -> TicketAnalysisAgent:
        a = agent_holder["agent"]
        if agent_holder.get("db_error") or a.kb.pool is None:
            raise HTTPException(424, f"Database not connected: {agent_holder.get('db_error')}")
        return a

    @router.get("/health")
    async def health():
        a = agent_holder["agent"]
        connected = not agent_holder.get("db_error") and a.kb.pool is not None
        if connected:
            await a.kb.refresh_status()
        return {"ok": connected, "database": {"connected": connected, "error": agent_holder.get("db_error")
                                              or a.kb.error},
                "bm25_mode": a.kb.bm25_mode, "vector_search": a.kb.vector_ready,
                "embedder": {"model": KB_EMBED_MODEL, "status": a.kb.embedder_status},
                "min_similarity": a.config.min_similarity,
                "anthropic_key_configured": bool(a.config.anthropic_api_key),
                "models": list(a.config.allowed_models), "default_model": a.config.default_model,
                "chunk_chars": a.config.chunk_chars,
                "groups": [{"key": g, "label": GROUP_LABELS[g], "priority": i}
                           for i, g in enumerate(KB_DRAFT_GROUPS, 1)]}

    @router.post("/analyze")
    async def analyze(body: AnalyzeRequest):
        request = body.model_dump()
        if not body.ticket and not body.query.strip():
            raise HTTPException(422, "Provide a ticket or a query")
        try:
            return await agent().analyze(request)
        except ValueError as e:
            raise HTTPException(422, str(e)) from e
        except LLMError as e:
            raise HTTPException(424, str(e)) from e

    @router.post("/kb/search")
    async def kb_search(body: SearchRequest):
        return await agent().search(body.query, body.instance_id, body.linked_source_ids)

    @router.get("/kb/status")
    async def kb_status(instance_id: str = Query(..., min_length=1)):
        a = agent()
        return {"instance_id": instance_id, "counts": await a.kb.group_counts(instance_id),
                "instances": await a.kb.instances(), "bm25_mode": a.kb.bm25_mode, "vector_search": a.kb.vector_ready}

    @router.get("/kb/entries")
    async def kb_entries(instance_id: str = Query(..., min_length=1), q: str = Query("", max_length=300),
                         group: str = Query(""), limit: int = Query(100, ge=1, le=500)):
        if group and group not in KB_DRAFT_GROUPS:
            raise HTTPException(422, f"group must be one of {', '.join(KB_DRAFT_GROUPS)}")
        return {"entries": await agent().kb.list_entries(instance_id, q.strip(), group, limit)}

    @router.get("/runs")
    async def runs(limit: int = Query(50, ge=1, le=200)):
        return {"runs": await agent().runs.list(limit)}

    @router.get("/runs/{run_id}")
    async def run(run_id: str):
        doc = await agent().runs.get(run_id)
        if not doc:
            raise HTTPException(404, "Run not found")
        return doc

    @router.get("/samples")
    async def samples():
        return {"samples": SAMPLE_TICKETS}

    app.include_router(router)
    app.add_middleware(CORSMiddleware, allow_credentials=True,
                       allow_origins=os.environ.get("CORS_ORIGINS", "*").split(","),
                       allow_methods=["*"], allow_headers=["*"])
    return app
