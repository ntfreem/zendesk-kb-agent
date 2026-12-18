"""Live Cardano lookups through the GridScan agent for addresses the customer supplied.

When GRIDSCAN_AGENT_URL is set, every Cardano mainnet address that a customer wrote in the ticket (in their own
comments, or in their lines of a chat transcript) and that passed
the address check (addresses.py) is sent to the GridScan agent (a separate service on this server that answers
questions with the Gridscan API). Only one thing is asked: its NIGHT receipts among its TX_WINDOW most recent
transactions, with the exact API calls spelled out so it fits in the GridScan agent's few rounds of calls.
The answer is parsed in code, the latest receipt is chosen in code into one fixed line ("Latest NIGHT receipt: ..." or "No NIGHT
received"), which is appended to both the summary and the suggested solution. Lookups run while the thread is read.
Every address's Midnight redemption (thaw) schedule is fetched alongside (through the GridScan agent V2's Midnight API
by default, or directly from the redemption API when MIDNIGHT_THAW_URL names it), whatever its on-chain history: an
address that has never been used can still have thaws. It is listed under that line, in both outputs. An address
GridScan has no record of is reported as having no transaction history, not as a failed lookup. When the address
received NIGHT, the latest receipt's transaction is fetched raw through the GridScan agent, and code works out who sent the NIGHT (a script address, as in a redemption
payout, or an ordinary wallet) and explains it together with the schedule.

This question is specific to this agent: the GridScan agent itself and its other users are unchanged.
"""
import asyncio
import logging
import re
import time
import uuid
from datetime import datetime, timezone

import httpx

from .addresses import cardano_payment_kind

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
- or, if the API says the address has no transaction history (no_history):
NIGHT receipts: no history
- or, if something couldn't be fetched:
Lookup problem: <what couldn't be fetched>
Write the raw block_time integer from the API, not a date; this system converts it."""

_RECEIPT = re.compile(r"^\W*NIGHT receipt:\s*(.+)$", re.I | re.M)
_NONE = re.compile(r"^\W*NIGHT receipts:\s*none\W*$", re.I | re.M)
_NO_HISTORY = re.compile(r"^\W*NIGHT receipts:\s*no history\W*$", re.I | re.M)
_PROBLEM = re.compile(r"Lookup problem:\s*(.+)", re.I)
_LLM_ERROR = re.compile(r"^\s*LLM error:\s*(.*)", re.I | re.S)
_DATE = re.compile(r"^(\d{4}-\d{2}-\d{2})(?: (\d{2}:\d{2})(?::(\d{2}))?)?(?: UTC)?$")
_TX = re.compile(r"^`?([0-9a-f]{64})`?$")


THAW_TIMEOUT = 20.0
# The redemption API refuses requests that don't look like they come from the redemption site.
THAW_HEADERS = {
    "accept": "application/json, text/plain, */*",
    "accept-language": "en-US,en;q=0.9,en-IE;q=0.8,en-GB;q=0.7",
    "origin": "https://redeem.midnight.gd",
    "priority": "u=1, i",
    "referer": "https://redeem.midnight.gd/",
    "sec-ch-ua": '"Chromium";v="158", "Not.A/Brand";v="24", "Microsoft Edge";v="158"',
    "sec-ch-ua-mobile": "?0",
    "sec-ch-ua-platform": '"Windows"',
    "sec-fetch-dest": "empty",
    "sec-fetch-mode": "cors",
    "sec-fetch-site": "cross-site",
    "user-agent": ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) "
                   "Chrome/158.0.0.0 Safari/537.36 Edg/158.0.0.0"),
}
_THAW_DATE = re.compile(r"^(\d{4}-\d{2}-\d{2})")
_THAW_STATUS = re.compile(r"^[A-Za-z][A-Za-z _-]{0,29}$")
SOURCE_QUESTION = "/raw Make exactly one API call, GET /api/txs/{tx}/utxos, and nothing else. Then reply only: done"
_ADDRESS = re.compile(r"^[A-Za-z0-9_]{20,130}$")
_ERROR_TYPE = re.compile(r"^[A-Za-z][A-Za-z0-9_-]{0,59}$")
# HTTP 400 with this type is the API's answer for an address it has no thaws for, not a failure.
NO_THAWS_TYPE = "no_redeemable_thaws"
# thaw_url value meaning "through the GridScan agent V2" (its midnight_getThawSchedule tool, called without the model).
THAW_VIA_V2 = "v2"
V2_THAW_TOOL = "midnight_getThawSchedule"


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
    # A valid address GridScan has no record of (never used): the GridScan agent marks such calls no_history.
    if (_NO_HISTORY.search(reply) and not _RECEIPT.search(reply)) \
            or (any(c.get("no_history") for c in api_calls or []) and not _RECEIPT.search(reply)):
        return {"received": False, "no_history": True}, None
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
    if night.get("no_history"):
        return "No transaction history (a valid address that has never been used on chain), so no NIGHT received"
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


def night_amount(raw: int) -> str:
    """Raw NIGHT units (6 decimals) as e.g. 2,858.868785 NIGHT."""
    sign, raw = ("-" if raw < 0 else ""), abs(raw)
    return f"{sign}{raw // 10**6:,}.{raw % 10**6:06d} NIGHT"


def parse_thaws(data) -> list[dict] | None:
    """The thaw list from the redemption API, checked field by field (it's appended to the outputs as is)."""
    thaws = data.get("thaws") if isinstance(data, dict) else None
    if not isinstance(thaws, list):
        return None
    out = []
    for t in thaws:
        if not isinstance(t, dict):
            return None
        amount, start = t.get("amount"), _THAW_DATE.match(str(t.get("thawing_period_start") or ""))
        status, tx = str(t.get("status") or ""), t.get("transaction_id")
        if (not isinstance(amount, int) or isinstance(amount, bool) or not start or not _THAW_STATUS.match(status)
                or not (tx is None or (isinstance(tx, str) and _TX.match(tx)))):
            return None
        out.append({"date": start.group(1), "amount": night_amount(amount), "status": status.lower(), "tx": tx})
    return sorted(out, key=lambda t: t["date"])


def _error_type(response: httpx.Response) -> str | None:
    """The API's error "type" (e.g. no_redeemable_thaws), only when it's a plain identifier."""
    try:
        kind = response.json().get("type")
    except Exception:
        return None
    return kind if isinstance(kind, str) and _ERROR_TYPE.match(kind) else None


async def thaw_schedule_v2(url: str, address: str, client: httpx.AsyncClient) -> dict:
    """The schedule through the GridScan agent V2 (same answer as the direct call, same checks). No fallback to the
    direct call: when V2 can't answer, the schedule is shown as not checked."""
    result = {"ok": False, "thaws": [], "error": None}
    try:
        response = await client.post(f"{url}/api/tools/{V2_THAW_TOOL}/call", json={"arguments": {"address": address}},
                                     timeout=THAW_TIMEOUT)
        if response.status_code != 200:
            result["error"] = f"GridScan agent returned HTTP {response.status_code} for the redemption lookup"
        else:
            body = response.json()
            status, data = body.get("status_code"), body.get("data")
            kind = data.get("type") if isinstance(data, dict) else None
            kind = kind if isinstance(kind, str) and _ERROR_TYPE.match(kind) else None
            if status == 200:
                if (thaws := parse_thaws(data)) is None:
                    result["error"] = "redemption API's answer wasn't in the expected form"
                else:
                    result.update(ok=True, thaws=thaws)
            elif status == 400 and kind == NO_THAWS_TYPE:
                return {"ok": True, "thaws": [], "error": None, "none_found": True}
            elif not isinstance(status, int) or status <= 0:
                result["error"] = "redemption API isn't reachable (through the GridScan agent)"
            else:
                result["error"] = f"redemption API returned HTTP {status}" + (f", {kind}" if kind else "")
    except httpx.TimeoutException:
        result["error"] = f"redemption API didn't answer within {int(THAW_TIMEOUT)} seconds"
    except Exception as e:
        result["error"] = f"GridScan agent isn't reachable for the redemption lookup: {type(e).__name__}"
    if result["error"]:
        logger.warning(f"Redemption schedule failed for {address[:12]}…: {result['error']}")
    return result


async def thaw_schedule(thaw_url: str, address: str, client: httpx.AsyncClient) -> dict:
    result = {"ok": False, "thaws": [], "error": None}
    try:
        response = await client.get(thaw_url.format(address=address), headers=THAW_HEADERS, timeout=THAW_TIMEOUT)
        if response.status_code != 200:
            kind = _error_type(response)
            if response.status_code == 400 and kind == NO_THAWS_TYPE:
                return {"ok": True, "thaws": [], "error": None, "none_found": True}
            result["error"] = f"redemption API returned HTTP {response.status_code}" + (f", {kind}" if kind else "")
        elif (thaws := parse_thaws(response.json())) is None:
            result["error"] = "redemption API's answer wasn't in the expected form"
        else:
            result.update(ok=True, thaws=thaws)
    except httpx.TimeoutException:
        result["error"] = f"redemption API didn't answer within {int(THAW_TIMEOUT)} seconds"
    except Exception as e:
        result["error"] = f"redemption API isn't reachable: {type(e).__name__}"
    if result["error"]:
        logger.warning(f"Thaw schedule failed for {address[:12]}…: {result['error']}")
    return result


def parse_source(data, address: str, tx: str) -> dict | None:
    """Who spent NIGHT into the receipt tx, from its raw inputs: [{address, kind, utxos: [raw NIGHT per UTxO]}]."""
    if not isinstance(data, dict) or not isinstance(data.get("inputs"), list) or data.get("hash") not in (None, tx):
        return None
    senders: dict[str, list[int]] = {}
    for i in data["inputs"]:
        if not isinstance(i, dict) or not isinstance(i.get("address"), str) or not _ADDRESS.match(i["address"]) \
                or not isinstance(i.get("amount"), list) or i.get("collateral") or i.get("reference"):
            if isinstance(i, dict) and (i.get("collateral") or i.get("reference")):
                continue  # collateral and reference inputs aren't spent into the tx
            return None
        for a in i["amount"]:
            if isinstance(a, dict) and a.get("unit") == NIGHT_UNIT:
                if not str(a.get("quantity", "")).isdigit():
                    return None
                senders.setdefault(i["address"], []).append(int(a["quantity"]))
    return {"senders": [{"address": a, "kind": "self" if a == address else (cardano_payment_kind(a) or "unknown"),
                         "utxos": q} for a, q in senders.items()]}


def _session() -> str:
    """A fresh session per GridScan call (no memory from other tickets), namespaced for this service so it can't
    collide with another application's sessions on a shared agent."""
    return f"zendesk-ticket-agent:{uuid.uuid4().hex}"


async def _chat(client: httpx.AsyncClient, url: str, message: str) -> httpx.Response:
    """POST /api/chat in a new session, then delete the session: the agent keeps sessions in memory (shared with
    other applications) until they expire, so one-shot lookups shouldn't leave theirs behind."""
    session = _session()
    try:
        return await client.post(f"{url}/api/chat", json={"message": message, "session_id": session})
    finally:
        try:
            await client.delete(f"{url}/api/sessions/{session}", timeout=HEALTH_TIMEOUT)
        except Exception:
            pass


def _auth(token: str) -> dict:
    # The GridScan Agent V2 checks X-API-Key; the Bearer header is kept for agents that read it.
    return {"X-API-Key": token, "Authorization": f"Bearer {token}"} if token else {}


async def receipt_source(url: str, address: str, tx: str, client: httpx.AsyncClient) -> dict:
    """The latest receipt's raw transaction, fetched through the GridScan agent; the reading is done here in code."""
    result = {"ok": False, "tx": tx, "senders": [], "error": None}
    try:
        response = await _chat(client, url, SOURCE_QUESTION.format(tx=tx))
        if response.status_code != 200:
            result["error"] = f"GridScan agent returned HTTP {response.status_code}"
        else:
            raw = response.json().get("raw_json") or []
            data = next((e.get("data") for e in raw if isinstance(e, dict)
                         and str(e.get("endpoint", "")).endswith(f"/txs/{tx}/utxos")), None)
            parsed = parse_source(data, address, tx) if data is not None else None
            if data is None:
                result["error"] = "GridScan agent didn't return the transaction"
            elif parsed is None:
                result["error"] = "the transaction wasn't in the expected form"
            else:
                result.update(ok=True, **parsed)
    except httpx.TimeoutException:
        result["error"] = f"GridScan agent didn't answer within {int(LOOKUP_TIMEOUT)} seconds"
    except Exception as e:
        result["error"] = f"GridScan agent isn't reachable: {type(e).__name__}"
    if result["error"]:
        logger.warning(f"Receipt source failed for {address[:12]}…: {result['error']}")
    return result


def _short_tx(tx: str) -> str:
    return f"{tx[:8]}…{tx[-4:]}"


def _utxos(quantities: list[int]) -> str:
    if len(quantities) == 1:
        return f"1 UTxO of {night_amount(quantities[0])}"
    if len(set(quantities)) == 1:
        return f"{len(quantities)} UTxOs of {night_amount(quantities[0])} each"
    return f"{len(quantities)} UTxOs totalling {night_amount(sum(quantities))}"


_KIND_WORDS = {"script": "a script (smart contract) address", "wallet": "an ordinary wallet address",
               "unknown": "an address of a type this check can't read"}


def source_lines(result: dict) -> list[str]:
    """Where the latest NIGHT receipt came from, read in code from the raw transaction, and what that means
    alongside the redemption schedule. Inferences are worded as such."""
    source = result.get("receipt_source")
    if not source:
        return []
    head = f"Source of the latest NIGHT receipt (tx {_short_tx(source['tx'])})"
    if not source["ok"]:
        return [f"{head} not checked ({source['error']})."]
    others = [s for s in source["senders"] if s["kind"] != "self"]
    if not others:
        return [f"{head}: the NIGHT came from this same address (moved between its own UTxOs), not from elsewhere."]
    parts = [f"{_KIND_WORDS[s['kind']]}, {s['address']}, as {_utxos(s['utxos'])}" for s in others]
    text = f"{head}: the NIGHT came from {'; and from '.join(parts)}."
    kinds = {s["kind"] for s in others}
    schedule = result.get("thaw_schedule") or {}
    thaw = next((t for t in schedule.get("thaws") or [] if t["tx"] == source["tx"]), None)
    several = len(others) > 1
    if kinds == {"script"}:
        text += " That is what a redemption payout looks like."
        if thaw:
            text += f" It matches the {thaw['status']} thaw of {thaw['date']} in the redemption schedule."
    elif kinds == {"wallet"}:
        text += " That looks like a plain wallet-to-wallet transfer, not a redemption payout."
        if schedule.get("none_found"):
            text += (" That fits the redemption API having nothing for this address: it doesn't appear to have "
                     "redeemed anything itself. If the customer has an allocation, it's probably registered to "
                     f"another address, possibly {'one of the sending addresses' if several else 'the sending address'}. "
                     "This is an inference from the chain data, so confirm it with the customer.")
        elif thaw:
            text += (f" Yet the redemption schedule lists this tx as the {thaw['status']} thaw of {thaw['date']}, "
                     "so check the two against each other.")
        elif schedule.get("thaws"):
            text += " The redemption schedule lists thaws for this address, so this transfer is separate from them."
    else:
        text += " It came from more than one kind of address, so it isn't clearly a redemption payout or a transfer."
    return [text]


def thaw_lines(result: dict) -> list[str]:
    """The redemption schedule shown under the NIGHT line (checked for every address, whatever its history)."""
    schedule = result.get("thaw_schedule")
    if not schedule:
        return []
    if not schedule["ok"]:
        return [f"Redemption schedule not checked ({schedule['error']})."]
    if schedule.get("none_found"):
        return ["Redemption schedule (Midnight redemption API): nothing found for this address (no redeemable thaws)."]
    if not schedule["thaws"]:
        return ["Redemption schedule (Midnight redemption API): no thaws listed."]
    latest = (result.get("night") or {}).get("tx")
    lines = ["Redemption schedule (Midnight redemption API):"]
    for t in schedule["thaws"]:
        line = f"- {t['date']}: {t['amount']}, {t['status']}"
        if t["tx"]:
            line += f" (tx {t['tx']}{', the latest NIGHT receipt' if t['tx'] == latest else ''})"
        lines.append(line)
    return lines


async def lookup(url: str, address: str, client: httpx.AsyncClient, thaw_url: str = "") -> dict:
    started = time.monotonic()
    result = {"address": address, "ok": False, "reply": "", "error": None, "api_calls": [],
              "checked_at": datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")}
    # The redemption schedule doesn't depend on the address's on-chain history, so it's checked for every
    # address, alongside the NIGHT check (an address that has never been used can still have thaws).
    schedule = None
    if thaw_url:
        schedule = asyncio.ensure_future(thaw_schedule_v2(url, address, client) if thaw_url == THAW_VIA_V2
                                         else thaw_schedule(thaw_url, address, client))
    try:
        response = await _chat(client, url, QUESTION.format(address=address, night_unit=NIGHT_UNIT, window=TX_WINDOW))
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
            result["api_calls"] = [{k: call.get(k) for k in ("endpoint", "status_code", "success", "duration_ms",
                                                             "no_history") if k != "no_history" or call.get(k)}
                                   for call in data.get("tool_calls") or []]
            result["tokens"] = data.get("tokens_used")
            result["night"], result["error"] = parse_receipt(result["reply"], result["api_calls"])
            result["ok"] = result["error"] is None
            if result["ok"] and result["night"]["received"]:
                result["receipt_source"] = await receipt_source(url, address, result["night"]["tx"], client)
    except httpx.TimeoutException:
        result["error"] = f"GridScan agent didn't answer within {int(LOOKUP_TIMEOUT)} seconds"
    except Exception as e:  # unreachable, bad JSON...
        result["error"] = f"GridScan agent isn't reachable: {type(e).__name__}"
    if schedule is not None:
        try:
            result["thaw_schedule"] = await schedule
        except Exception as e:
            result["thaw_schedule"] = {"ok": False, "thaws": [], "error": f"the lookup failed ({type(e).__name__})"}
    if result["error"]:
        logger.warning(f"On-chain lookup failed for {address[:12]}…: {result['error']}")
    result["ms"] = int((time.monotonic() - started) * 1000)
    return result


async def lookups(url: str, addresses: list[str], thaw_url: str = "", token: str = "") -> list[dict]:
    if not url or not addresses:
        return []
    async with httpx.AsyncClient(timeout=LOOKUP_TIMEOUT, headers=_auth(token)) as client:
        return list(await asyncio.gather(*(lookup(url, a, client, thaw_url) for a in addresses)))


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
    return "\n\n".join("\n".join([f"On-chain check (GridScan agent, live at {r['checked_at']}) for {r['address']}: "
                                   f"{night_line(r)}.", *thaw_lines(r), *source_lines(r)]) for r in results)


_TX_UTXOS_CALL = re.compile(r"^GET /api/txs/([0-9a-f]{64})/utxos$")
_TX_LIST_CALL = re.compile(r"^GET /api/addresses/[^/]+/transactions$")


def txs_read(result: dict) -> tuple[int | None, bool]:
    """(transactions GridScan read for the NIGHT check, whether that read was complete) from its API calls:
    complete means the transaction list and every transaction's details were fetched successfully."""
    calls = result.get("api_calls") or []
    listed = [c for c in calls if _TX_LIST_CALL.match(str(c.get("endpoint") or ""))]
    if not listed:
        return None, False
    utxos = [c for c in calls if _TX_UTXOS_CALL.match(str(c.get("endpoint") or ""))]
    read = {_TX_UTXOS_CALL.match(c["endpoint"]).group(1) for c in utxos if c.get("success")}
    complete = all(c.get("success") for c in listed + utxos)
    return len(read), complete


def _units(amount: str) -> int:
    """"2,858.868785 NIGHT" back to raw units."""
    whole, _, frac = amount.split()[0].replace(",", "").partition(".")
    return int(whole) * 10**6 + int((frac + "000000")[:6])


def _plural(n: int, word: str) -> str:
    return f"{n} {word}{'' if n == 1 else 's'}"


def schedule_description(result: dict, today: str) -> str:
    """The redemption schedule in a sentence: thaws by status with totals, and the next one due."""
    schedule = result.get("thaw_schedule")
    if not schedule or not schedule["ok"]:
        return ""
    if schedule.get("none_found") or not schedule["thaws"]:
        return " The Midnight redemption API has no thaws registered for this address."
    thaws = schedule["thaws"]
    by_status: dict[str, list[dict]] = {}
    for t in thaws:
        by_status.setdefault(t["status"], []).append(t)
    parts = [f"{len(ts)} {status} ({night_amount(sum(_units(t['amount']) for t in ts))})"
             for status, ts in by_status.items()]
    text = (f" The Midnight redemption API lists {_plural(len(thaws), 'thaw')} for this address, "
            f"{night_amount(sum(_units(t['amount']) for t in thaws))} in all: {', '.join(parts)}.")
    upcoming = [t for t in thaws if t["date"] > today]
    if upcoming:
        text += f" The next thaw date is {upcoming[0]['date']} ({upcoming[0]['amount']}, {upcoming[0]['status']})."
    return text


def finding_lines(result: dict, today: str | None = None) -> list[str]:
    """What the address's check shows, in plain words, worked out in code from the same data as the lines above."""
    today = today or datetime.now(timezone.utc).strftime("%Y-%m-%d")
    night = result.get("night")
    if not result["ok"] or not night:
        schedule = schedule_description(result, today)
        return ["What this shows: the NIGHT check didn't complete, so this address's NIGHT receipts are unknown. "
                "Look it up in GridScan or run the analysis again." + schedule]
    read, complete = txs_read(result)
    if not night["received"]:
        if night.get("no_history"):
            text = ("What this shows: this is a valid address, but GridScan has no transactions for it: it has never "
                    "been used on chain, so it hasn't received anything, NIGHT included.")
        elif read == 0 and complete:
            text = ("What this shows: GridScan found no transactions for this address, so it has never received "
                    "anything on chain, NIGHT included.")
        elif read is not None and complete and read < TX_WINDOW:
            text = (f"What this shows: this address has only {_plural(read, 'transaction')} in total and GridScan "
                    "read all of them. None sent NIGHT to it, so it has never received NIGHT.")
        else:
            text = (f"What this shows: GridScan read this address's {TX_WINDOW} most recent transactions and none "
                    "sent NIGHT to it. Older transactions weren't read, so NIGHT received before them isn't ruled out.")
        return [text + (schedule_description(result, today) or " The redemption schedule wasn't checked.")]
    window = (f"all {_plural(read, 'transaction')} this address has" if read is not None and complete
              and read < TX_WINDOW else f"this address's {TX_WINDOW} most recent transactions")
    count = night.get("receipts") or 1
    if count == 1:
        text = (f"What this shows: GridScan read {window} and found one NIGHT receipt: {night['amount']} on "
                f"{night['date']}.")
    else:
        text = (f"What this shows: GridScan read {window} and found {count} transactions in which it received "
                f"NIGHT. The latest, {night['amount']} on {night['date']}, is the one shown above; the other "
                f"{_plural(count - 1, 'receipt')} aren't listed here.")
    return [text + schedule_description(result, today)]


def summary_section(results: list[dict], today: str | None = None) -> str:
    """section() with a plain-words description of each address's findings: appended to the summary only."""
    return "\n\n".join("\n".join([f"On-chain check (GridScan agent, live at {r['checked_at']}) for {r['address']}: "
                                   f"{night_line(r)}.", *thaw_lines(r), *source_lines(r), *finding_lines(r, today)])
                       for r in results)


def draft_context(results: list[dict]) -> list[dict]:
    return [{"address": r["address"], "checked_at": r["checked_at"], "night": night_line(r),
             **({"redemption_schedule": thaw_lines(r)} if r.get("thaw_schedule") else {}),
             **({"latest_receipt_source": source_lines(r)} if r.get("receipt_source") else {})} for r in results]
