"""The agent's own results/log table (in the same PostgreSQL)."""
import json
from datetime import datetime, timezone


class RunStore:
    def __init__(self, pool, table: str):
        self.pool, self.table = pool, table

    async def init(self) -> None:
        async with self.pool.acquire() as conn:
            await conn.execute(f"""
                CREATE TABLE IF NOT EXISTS {self.table} (
                    id              TEXT PRIMARY KEY,
                    created_at      TIMESTAMPTZ NOT NULL,
                    instance_id     TEXT NOT NULL,
                    ticket_id       TEXT,
                    subject         TEXT,
                    model           TEXT,
                    solution_status TEXT,
                    duration_ms     INTEGER,
                    error           TEXT,
                    request         JSONB NOT NULL,
                    result          JSONB
                );
                CREATE INDEX IF NOT EXISTS idx_{self.table}_created ON {self.table} (created_at DESC);
            """)

    async def save(self, run_id: str, request: dict, result: dict | None, error: str | None) -> None:
        safe_request = {k: v for k, v in request.items() if k != "api_key"}
        ticket = request.get("ticket") or {}
        async with self.pool.acquire() as conn:
            await conn.execute(
                f"INSERT INTO {self.table} (id, created_at, instance_id, ticket_id, subject, model, "
                "solution_status, duration_ms, error, request, result) "
                "VALUES ($1,$2,$3,$4,$5,$6,$7,$8,$9,$10::jsonb,$11::jsonb)",
                run_id, datetime.now(timezone.utc), request.get("instance_id") or "",
                str(ticket.get("id")) if ticket.get("id") is not None else None,
                (ticket.get("subject") or request.get("query") or "")[:200],
                (result or {}).get("model") or request.get("model"),
                ((result or {}).get("solution") or {}).get("status"),
                ((result or {}).get("debug") or {}).get("timings_ms", {}).get("total"),
                error, json.dumps(safe_request, default=str),
                json.dumps(result, default=str) if result else None)

    async def list(self, limit: int = 50, instance_ids: list[str] | None = None) -> list[dict]:
        """Newest runs first; only those of instance_ids when given (a workspace key), all of them for None."""
        where = "" if instance_ids is None else "WHERE instance_id = ANY($2::text[]) "
        args = (limit,) if instance_ids is None else (limit, list(instance_ids))
        async with self.pool.acquire() as conn:
            rows = await conn.fetch(
                f"SELECT id, created_at, instance_id, ticket_id, subject, model, solution_status, duration_ms, "
                f"error FROM {self.table} {where}ORDER BY created_at DESC LIMIT $1", *args)
        return [{**dict(r), "created_at": r["created_at"].isoformat()} for r in rows]

    async def get(self, run_id: str) -> dict | None:
        async with self.pool.acquire() as conn:
            r = await conn.fetchrow(f"SELECT * FROM {self.table} WHERE id = $1", run_id)
        if not r:
            return None
        return {**dict(r), "created_at": r["created_at"].isoformat(),
                "request": json.loads(r["request"]), "result": json.loads(r["result"]) if r["result"] else None}
