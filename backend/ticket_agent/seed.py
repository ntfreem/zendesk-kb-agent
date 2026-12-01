"""Create BridgeBot-compatible KB tables (if missing) and load the sample KB. For local testing only."""
import asyncio
import hashlib
import logging
import os
from datetime import datetime, timezone

import asyncpg

from .config import AgentConfig
from .kb import KB_EMBED_MODEL, KnowledgeBase, chunk_text
from .samples import SAMPLE_KB

DDL = """
CREATE TABLE IF NOT EXISTS knowledge_sources_index (
    id TEXT PRIMARY KEY, instance_id TEXT NOT NULL, type TEXT NOT NULL DEFAULT 'faq',
    title TEXT NOT NULL DEFAULT '', content TEXT NOT NULL DEFAULT '', tags TEXT[] DEFAULT '{}',
    priority INTEGER NOT NULL DEFAULT 0, is_active BOOLEAN NOT NULL DEFAULT true, url TEXT, canonical_url TEXT,
    filename TEXT, created_at TEXT, updated_at TEXT, category TEXT NOT NULL DEFAULT '', import_key TEXT);
CREATE INDEX IF NOT EXISTS idx_ki_instance_active ON knowledge_sources_index (instance_id, is_active);
CREATE TABLE IF NOT EXISTS knowledge_chunks (
    id TEXT PRIMARY KEY,
    source_id TEXT NOT NULL REFERENCES knowledge_sources_index (id) ON DELETE CASCADE,
    instance_id TEXT NOT NULL, part INTEGER NOT NULL, parts INTEGER NOT NULL,
    title TEXT NOT NULL DEFAULT '', content TEXT NOT NULL DEFAULT '', source_fingerprint TEXT);
CREATE INDEX IF NOT EXISTS idx_kc_source ON knowledge_chunks (source_id);
CREATE INDEX IF NOT EXISTS idx_kc_instance ON knowledge_chunks (instance_id);
CREATE EXTENSION IF NOT EXISTS vector;
ALTER TABLE knowledge_chunks ADD COLUMN IF NOT EXISTS embedding vector(384),
    ADD COLUMN IF NOT EXISTS embed_model TEXT;
CREATE INDEX IF NOT EXISTS knowledge_chunks_embedding_idx ON knowledge_chunks USING hnsw (embedding vector_cosine_ops);
"""
PARADEDB_DDL = """
CREATE EXTENSION IF NOT EXISTS pg_search;
CREATE INDEX IF NOT EXISTS knowledge_chunks_bm25_idx ON knowledge_chunks USING bm25 (id, title, content)
    WITH (key_field = 'id', text_fields = '{"title": {}, "content": {}}');
"""


async def seed(database_url: str, instance_id: str = "demo") -> int:
    kb = KnowledgeBase(AgentConfig(database_url=database_url))
    conn = await asyncpg.connect(database_url)
    try:
        await conn.execute(DDL)
        try:
            await conn.execute(PARADEDB_DDL)
        except Exception as e:
            logging.warning(f"pg_search not available, the agent will use Postgres full-text ranking: {e}")
        now = datetime.now(timezone.utc).isoformat()
        for src in SAMPLE_KB:
            parts = chunk_text(src["content"]) or [""]
            vectors = await kb.embed_passages([f"{src['title']}\n\n{p}" for p in parts])
            fp = hashlib.sha256(f"1\x1f{instance_id}\x1f{src['title']}\x1f{src['content']}".encode()).hexdigest()
            async with conn.transaction():
                await conn.execute(
                    "INSERT INTO knowledge_sources_index (id, instance_id, type, title, content, tags, priority, "
                    "is_active, url, canonical_url, filename, created_at, updated_at) "
                    "VALUES ($1,$2,$3,$4,$5,$6,$7,true,$8,$8,$9,$10,$10) ON CONFLICT (id) DO UPDATE SET "
                    "type=EXCLUDED.type, title=EXCLUDED.title, content=EXCLUDED.content, tags=EXCLUDED.tags, "
                    "priority=EXCLUDED.priority, url=EXCLUDED.url, filename=EXCLUDED.filename, updated_at=EXCLUDED.updated_at",
                    src["id"], instance_id, src["type"], src["title"], src["content"], src.get("tags") or [],
                    src.get("priority", 0), src.get("url"), src.get("filename"), now)
                await conn.execute("DELETE FROM knowledge_chunks WHERE source_id = $1", src["id"])
                await conn.executemany(
                    "INSERT INTO knowledge_chunks (id, source_id, instance_id, part, parts, title, content, "
                    "embedding, embed_model, source_fingerprint) VALUES ($1,$2,$3,$4,$5,$6,$7,$8::vector,$9,$10)",
                    [(f"{src['id']}:{i}", src["id"], instance_id, i, len(parts), src["title"], text,
                      vectors[i - 1] if vectors else None, KB_EMBED_MODEL if vectors else None, fp)
                     for i, text in enumerate(parts, 1)])
        return len(SAMPLE_KB)
    finally:
        await conn.close()


if __name__ == "__main__":
    print(f"Seeded {asyncio.run(seed(os.environ['DATABASE_URL']))} sample KB entries into instance 'demo'")
