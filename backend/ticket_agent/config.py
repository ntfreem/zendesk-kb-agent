import os
from dataclasses import dataclass
from pathlib import Path

ALLOWED_MODELS = ("claude-haiku-5-5", "claude-sonnet-5-5", "claude-opus-5-5")
DEFAULT_MODEL = "claude-sonnet-5-5"


@dataclass
class AgentConfig:
    database_url: str
    anthropic_api_key: str = ""
    default_model: str = DEFAULT_MODEL
    allowed_models: tuple = ALLOWED_MODELS
    # Threads longer than this are read in chronological chunks of about this size.
    chunk_chars: int = 16000
    max_tokens: int = 16000
    min_similarity: float = 0.52
    embed_cache_dir: str = os.environ.get("FASTEMBED_CACHE") or str(
        Path(__file__).resolve().parent.parent / ".cache" / "fastembed")
    runs_table: str = "ticket_agent_runs"
    # HTTP API only (create_app refuses to start without them); library use doesn't need them.
    access_key: str = ""
    cors_origins: str = ""
    # GridScan agent for live lookups of customer Cardano addresses; empty = off.
    gridscan_agent_url: str = ""
    # The GridScan agent's API key (AGENT_API_KEY on the agent), sent as X-API-Key; empty = no key (V1).
    gridscan_agent_token: str = ""
    # Where knowledge for suggested solutions comes from: "v2" (Gridscan API Agent V2, with this agent's key)
    # or "paradedb" (the direct database search, kept for rollback).
    kb_backend: str = "paradedb"
    # Midnight redemption (thaw) schedule, fetched for addresses that received NIGHT: "v2" = through the GridScan
    # agent V2 (default); a URL with {address} = directly from that API (e.g. for rollback); empty = off.
    midnight_thaw_url: str = "v2"

    @classmethod
    def from_env(cls) -> "AgentConfig":
        return cls(
            database_url=os.environ["DATABASE_URL"],
            anthropic_api_key=os.environ.get("ANTHROPIC_API_KEY", ""),
            default_model=os.environ.get("TICKET_AGENT_DEFAULT_MODEL") or DEFAULT_MODEL,
            min_similarity=float(os.environ.get("KB_MIN_SIMILARITY") or 0.52),
            access_key=os.environ.get("TICKET_AGENT_ACCESS_KEY", ""),
            cors_origins=os.environ.get("CORS_ORIGINS", ""),
            gridscan_agent_url=(os.environ.get("GRIDSCAN_AGENT_URL") or "").strip().rstrip("/"),
            gridscan_agent_token=(os.environ.get("GRIDSCAN_AGENT_TOKEN") or "").strip(),
            midnight_thaw_url=os.environ.get("MIDNIGHT_THAW_URL", cls.midnight_thaw_url).strip(),
            kb_backend="v2" if (os.environ.get("KB_RETRIEVAL_BACKEND") or "").strip().lower() == "v2" else "paradedb",
        )
