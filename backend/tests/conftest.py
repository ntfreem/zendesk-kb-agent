import asyncio
import os
from datetime import datetime, timezone
from pathlib import Path

import pytest
from dotenv import load_dotenv

# Tests read the same backend/.env as the server (DATABASE_URL, TICKET_AGENT_ACCESS_KEY, CORS_ORIGINS).
load_dotenv(Path(__file__).resolve().parent.parent / ".env", override=False)


@pytest.fixture(scope="session", autouse=True)
def _clean_runs_created_by_tests():
    started = datetime.now(timezone.utc)
    yield
    import asyncpg

    async def run():
        conn = await asyncpg.connect(os.environ["DATABASE_URL"])
        await conn.execute("DELETE FROM ticket_agent_runs WHERE created_at >= $1", started)
        await conn.close()
    asyncio.run(run())
