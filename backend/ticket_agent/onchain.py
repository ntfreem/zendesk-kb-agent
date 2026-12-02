"""Live Cardano lookups through the GridScan agent for addresses the customer supplied.

When GRIDSCAN_AGENT_URL is set, every Cardano mainnet address that a customer wrote in the ticket and that passed
the address check (addresses.py) is sent to the GridScan agent (a separate service on this server that answers
questions with the Gridscan API). Its report is appended word for word to the ticket summary and given to the
suggested-solution step as current chain data. Lookups run while the thread is being read.
"""
import asyncio
import logging
import re
import time
import uuid
from datetime import datetime, timezone

import httpx

logger = logging.getLogger("ticket_agent.onchain")

MAX_ADDRESSES = 2
LOOKUP_TIMEOUT = 240.0  # the GridScan agent chains several API calls and model turns (about a minute)
HEALTH_TIMEOUT = 5.0

QUESTION = """Look up Cardano mainnet address {address} for a support agent. Use only data the API returns.
1. ADA balance and number of UTxOs.
2. Whether it holds NIGHT, and how much.
3. The 10 most recent transactions, newest first: time, tx hash, and the ADA and token change for this address.
4. Highlight every transaction in which this address received NIGHT: time, amount and tx hash. If none, say so \
plainly.
For every time, write the API's raw block_time exactly as "block_time=<integer>" and do not convert it to a date \
yourself; this system converts it. Keep tx hashes in full. If something can't be fetched, say exactly what. Plain text with short bullet lists: no \
tables, no emojis, no headings with symbols, and start directly with the results (no preamble)."""


_BLOCK_TIME = re.compile(r"\bblock_time\s*[=:]\s*`?(\d{9,11})`?")


def with_dates(reply: str) -> str:
    """Replace each raw block_time with its UTC date and time (models convert Unix times unreliably)."""
    def date(m: re.Match) -> str:
        return datetime.fromtimestamp(int(m.group(1)), timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
    return _BLOCK_TIME.sub(date, reply)


def addresses_to_check(comments: list[dict]) -> list[str]:
    """Valid Cardano mainnet addresses from customer comments, first seen first, at most MAX_ADDRESSES."""
    out: list[str] = []
    for c in comments:
        if c.get("role") != "Customer":
            continue
        for check in c.get("address_checks") or []:
            if (check["chain"] == "Cardano" and check["ok"] and "mainnet" in check["detail"]
                    and check["address"] not in out):
                out.append(check["address"])
    return out[:MAX_ADDRESSES]


async def lookup(url: str, address: str, client: httpx.AsyncClient) -> dict:
    started = time.monotonic()
    result = {"address": address, "ok": False, "reply": "", "error": None, "api_calls": [],
              "checked_at": datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")}
    try:
        response = await client.post(f"{url}/api/chat", json={
            "message": QUESTION.format(address=address),
            "session_id": f"ticket-agent-{uuid.uuid4().hex}"})  # fresh session: no memory from other tickets
        if response.status_code != 200:
            result["error"] = f"GridScan agent returned HTTP {response.status_code}"
        else:
            data = response.json()
            result["reply"] = with_dates((data.get("reply") or "").strip())
            result["api_calls"] = [{k: call.get(k) for k in ("endpoint", "status_code", "success", "duration_ms")}
                                   for call in data.get("tool_calls") or []]
            result["tokens"] = data.get("tokens_used")
            result["ok"] = bool(result["reply"])
            if not result["ok"]:
                result["error"] = "GridScan agent returned an empty answer"
    except httpx.TimeoutException:
        result["error"] = f"GridScan agent didn't answer within {int(LOOKUP_TIMEOUT)} seconds"
    except Exception as e:  # unreachable, bad JSON...
        result["error"] = f"GridScan agent isn't reachable: {type(e).__name__}"
    if result["error"]:
        logger.warning(f"On-chain lookup failed for {address[:12]}…: {result['error']}")
    result["ms"] = int((time.monotonic() - started) * 1000)
    return result


async def lookups(url: str, addresses: list[str]) -> list[dict]:
    if not url or not addresses:
        return []
    async with httpx.AsyncClient(timeout=LOOKUP_TIMEOUT) as client:
        return list(await asyncio.gather(*(lookup(url, a, client) for a in addresses)))


async def health(url: str) -> dict:
    if not url:
        return {"configured": False}
    try:
        async with httpx.AsyncClient(timeout=HEALTH_TIMEOUT) as client:
            response = await client.get(f"{url}/api/health")
        return {"configured": True, "ok": response.status_code == 200, "url": url}
    except Exception as e:
        return {"configured": True, "ok": False, "url": url, "error": type(e).__name__}


def summary_section(results: list[dict]) -> str:
    """Appended to the summary word for word, so the chain data isn't reworded by the summary model."""
    if not results:
        return ""
    parts = []
    for r in results:
        head = f"On-chain check (GridScan agent, live at {r['checked_at']}) for {r['address']}:"
        parts.append(f"{head}\n{r['reply']}" if r["ok"] else f"{head}\nLookup failed: {r['error']}.")
    return "\n\n".join(parts)


def draft_context(results: list[dict]) -> list[dict]:
    return [{"address": r["address"], "checked_at": r["checked_at"],
             **({"report": r["reply"]} if r["ok"] else {"lookup_failed": r["error"]})} for r in results]
