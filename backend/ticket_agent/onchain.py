"""Live Cardano lookups through the GridScan agent for addresses the customer supplied.

When GRIDSCAN_AGENT_URL is set, every Cardano mainnet address that a customer wrote in the ticket (in their own
comments, or in their lines of a chat transcript) and that passed
the address check (addresses.py) is sent to the GridScan agent (a separate service on this server that answers
questions with the Gridscan API). Only one thing is asked: its NIGHT receipts among its TX_WINDOW most recent
transactions, with the exact API calls spelled out so it fits in the GridScan agent's few rounds of calls.
The answer is parsed in code, the latest receipt is chosen in code into one fixed line ("Latest NIGHT receipt: ..." or "No NIGHT
received"), which is appended to both the summary and the suggested solution. Lookups run while the thread is read.

This question is specific to this agent: the GridScan agent itself and its other users are unchanged.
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

NIGHT_UNIT = "0691b2fecca1ac4f53cb6dfb00b7013e561d1f34403b957cbb5af1fa4e49474854"
# Transactions checked per address. The transactions list only shows ADA, so each one's details are fetched;
# the GridScan agent allows 6 rounds of API calls per question, so all of them are fetched in a single round.
TX_WINDOW = 20
OUT_OF_ROUNDS = "couldn't complete the analysis"  # the GridScan agent's reply when it runs out of rounds

QUESTION = """For Cardano mainnet address {address}: list every transaction in which this address received NIGHT \
(asset unit {night_unit}), among its {window} most recent transactions. Use only data the API returns.
Make exactly these API calls, in this order:
1. GET /api/addresses/{address}/transactions with order=desc and count={window} (newest first; the default order \
is oldest first, so order=desc is required).
2. In one single round, GET /api/txs/<hash>/utxos for every transaction from step 1 at once (all in parallel, \
not one by one). A transaction is a NIGHT receipt when an output to this address contains the NIGHT unit.
Then reply with only these lines and nothing else:
- one line per NIGHT receipt, in any order:
NIGHT receipt: block_time=<raw block_time integer> | <NIGHT amount this address received in that tx, as \
quantity_display> | <full tx hash>
- or, if there are none:
NIGHT receipts: none
- or, if something couldn't be fetched:
Lookup problem: <what couldn't be fetched>
Write the raw block_time integer from the API, not a date; this system converts it."""

_RECEIPT = re.compile(r"^\W*NIGHT receipt:\s*(.+)$", re.I | re.M)
_NONE = re.compile(r"^\W*NIGHT receipts:\s*none\W*$", re.I | re.M)
_PROBLEM = re.compile(r"Lookup problem:\s*(.+)", re.I)
_LLM_ERROR = re.compile(r"^\s*LLM error:\s*(.*)", re.I | re.S)
_DATE = re.compile(r"^(\d{4}-\d{2}-\d{2})(?: (\d{2}:\d{2})(?::(\d{2}))?)?(?: UTC)?$")
_TX = re.compile(r"^`?([0-9a-f]{64})`?$")


_BLOCK_TIME = re.compile(r"\bblock_time\s*[=:]\s*`?(\d{9,11})`?")


def with_dates(reply: str) -> str:
    """Replace each raw block_time with its UTC date and time (models convert Unix times unreliably)."""
    def date(m: re.Match) -> str:
        return datetime.fromtimestamp(int(m.group(1)), timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
    return _BLOCK_TIME.sub(date, reply)


def _when(text: str) -> datetime | None:
    m = _DATE.match(text)
    if not m:
        return None
    return datetime.strptime(f"{m.group(1)} {m.group(2) or '00:00'}:{m.group(3) or '00'}", "%Y-%m-%d %H:%M:%S")


def _llm_error(reply: str) -> str | None:
    """The GridScan agent answers "LLM error: <exception>" when its own model call fails (no key, bad key,
    model unavailable...). Say which, so the note doesn't just call the answer malformed."""
    m = _LLM_ERROR.match(reply)
    if not m:
        return None
    detail = m.group(1).strip()
    low = detail.lower()
    if "missing anthropic api key" in low or "no key is set" in low:
        return "GridScan agent has no Anthropic API key set"
    if "authenticationerror" in low or "invalid x-api-key" in low or "invalid api key" in low:
        return "GridScan agent's Anthropic API key was rejected"
    first = re.sub(r"^litellm\.", "", detail.splitlines()[0] if detail else "").strip()
    return f"GridScan agent's model call failed: {_short(first, 200)}"


def _api_failure(api_calls: list[dict] | None) -> str | None:
    """Every GridScan API call failed: usually the GridScan agent's project ID was rejected (401/403)."""
    calls = list(api_calls or [])
    if not calls or any(c.get("success") for c in calls):
        return None
    codes = sorted({int(c.get("status_code") or 0) for c in calls} - {0})
    shown = ", ".join(f"HTTP {c}" for c in codes) or "no response"
    if set(codes) & {401, 403}:
        return f"the GridScan API rejected the GridScan agent's credentials ({shown}); check its project ID"
    return f"every GridScan API call failed ({shown})"


def _short(text: str, limit: int) -> str:
    text = " ".join(text.split())
    return text if len(text) <= limit else text[:limit - 1].rstrip() + "…"


def parse_receipt(reply: str, api_calls: list[dict] | None = None) -> tuple[dict | None, str | None]:
    """(night, error) from the GridScan answer. night is {"received": False} or the latest receipt,
    {"received": True, "date", "amount", "tx", "receipts"}: the latest is chosen here in code, by date,
    because the model doesn't reliably pick it. error says why the answer can't be used, as specifically
    as the reply and the GridScan agent's API calls allow."""
    if error := _llm_error(reply):
        return None, error
    receipts, bad = [], 0
    for value in _RECEIPT.findall(reply):
        parts = [p.strip().strip("`*").strip() for p in value.split("|")]
        if len(parts) == 3 and _when(parts[0]) and "NIGHT" in parts[1] and _TX.match(parts[2]):
            receipts.append({"date": parts[0], "amount": parts[1], "tx": _TX.match(parts[2]).group(1)})
        else:
            bad += 1
    if receipts and not bad and not _NONE.search(reply):  # receipts and "none" together contradict
        latest = max(receipts, key=lambda r: _when(r["date"]))
        return {"received": True, **latest, "receipts": len({r["tx"] for r in receipts})}, None
    if not receipts and not bad and _NONE.search(reply):
        return {"received": False}, None
    if error := _api_failure(api_calls):
        return None, error
    if OUT_OF_ROUNDS in reply:
        return None, "GridScan agent ran out of API-call rounds"
    if m := _PROBLEM.search(reply):
        return None, f"GridScan agent couldn't check: {m.group(1).strip()[:300]}"
    if not reply.strip():
        return None, "GridScan agent sent an empty answer"
    return None, f"GridScan agent's answer wasn't in the expected form: \"{_short(reply, 100)}\""


def night_line(result: dict) -> str:
    """The one line shown in the summary and the solution for an address."""
    night = result.get("night")
    if not result["ok"] or not night:
        return f"NIGHT not checked ({result['error']})"
    if not night["received"]:
        return f"No NIGHT received (in its last {TX_WINDOW} transactions)"
    return f"Latest NIGHT receipt: {night['amount']} on {night['date']} (tx {night['tx']})"


def addresses_to_check(comments: list[dict]) -> list[str]:
    """Valid Cardano mainnet addresses the customer wrote, first seen first, at most MAX_ADDRESSES: from the
    customer's comments, and from the customer's own lines in chat transcripts (posted by Zendesk's system user)."""
    out: list[str] = []
    for c in comments:
        from_customer = c.get("role") == "Customer"
        chat = set(c.get("customer_chat_addresses") or [])
        for check in c.get("address_checks") or []:
            if ((from_customer or check["address"] in chat) and check["chain"] == "Cardano" and check["ok"]
                    and "mainnet" in check["detail"] and check["address"] not in out):
                out.append(check["address"])
    return out[:MAX_ADDRESSES]


async def lookup(url: str, address: str, client: httpx.AsyncClient) -> dict:
    started = time.monotonic()
    result = {"address": address, "ok": False, "reply": "", "error": None, "api_calls": [],
              "checked_at": datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")}
    try:
        response = await client.post(f"{url}/api/chat", json={
            "message": QUESTION.format(address=address, night_unit=NIGHT_UNIT, window=TX_WINDOW),
            "session_id": f"ticket-agent-{uuid.uuid4().hex}"})  # fresh session: no memory from other tickets
        if response.status_code != 200:
            result["error"] = f"GridScan agent returned HTTP {response.status_code}"
            try:
                detail = response.json().get("detail")
            except Exception:
                detail = None
            if isinstance(detail, str) and detail.strip():
                result["error"] += f": {_short(detail, 200)}"
        else:
            data = response.json()
            result["reply"] = with_dates((data.get("reply") or "").strip())
            result["api_calls"] = [{k: call.get(k) for k in ("endpoint", "status_code", "success", "duration_ms")}
                                   for call in data.get("tool_calls") or []]
            result["tokens"] = data.get("tokens_used")
            result["night"], result["error"] = parse_receipt(result["reply"], result["api_calls"])
            result["ok"] = result["error"] is None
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


def section(results: list[dict]) -> str:
    """Appended in code to both the summary and the suggested solution, so models can't reword it."""
    return "\n".join(f"On-chain check (GridScan agent, live at {r['checked_at']}) for {r['address']}: "
                     f"{night_line(r)}." for r in results)


def draft_context(results: list[dict]) -> list[dict]:
    return [{"address": r["address"], "checked_at": r["checked_at"], "night": night_line(r)} for r in results]
