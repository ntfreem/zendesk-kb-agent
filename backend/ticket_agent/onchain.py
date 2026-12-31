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
from datetime import datetime, timezone

import httpx

from .addresses import cardano_payment_kind
from .thread import customer_side

logger = logging.getLogger("ticket_agent.onchain")

MAX_ADDRESSES = 2
LOOKUP_TIMEOUT = 240.0  # the GridScan agent chains several API calls and model turns (about a minute)
HEALTH_TIMEOUT = 5.0

NIGHT_UNIT = "0691b2fecca1ac4f53cb6dfb00b7013e561d1f34403b957cbb5af1fa4e49474854"
# Transactions checked per address. The transactions list only shows ADA, so each one's details are fetched;
# the GridScan agent allows 6 rounds of API calls per question, so all of them are fetched in a single round.
TX_WINDOW = 20  # the address's most recent transactions read for NIGHT receipts
# The NIGHT check is made of direct, read-only GridScan calls through the GridScan agent's /api/tools/{name}/call:
# no model is involved, so it doesn't depend on any model setting and can't run out of rounds.
ADDRESS_TXS_TOOL = "gridscan_address_transactions_api_addresses_address_transactions"
TX_UTXOS_TOOL = "gridscan_tx_utxos_api_txs_hash_utxos"
DETAIL_CONCURRENCY = 5  # transaction details fetched at once (the GridScan agent rate-limits per minute)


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
_TX = re.compile(r"^`?([0-9a-f]{64})`?$")
_THAW_STATUS = re.compile(r"^[A-Za-z][A-Za-z _-]{0,29}$")
_ADDRESS = re.compile(r"^[A-Za-z0-9_]{20,130}$")
_ERROR_TYPE = re.compile(r"^[A-Za-z][A-Za-z0-9_-]{0,59}$")
# HTTP 400 with this type is the API's answer for an address it has no thaws for, not a failure.
NO_THAWS_TYPE = "no_redeemable_thaws"
# thaw_url value meaning "through the GridScan agent V2" (its midnight_getThawSchedule tool, called without the model).
THAW_VIA_V2 = "v2"
V2_THAW_TOOL = "midnight_getThawSchedule"


def _short(text: str, limit: int) -> str:
    text = " ".join(text.split())
    return text if len(text) <= limit else text[:limit - 1].rstrip() + "…"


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
        from_customer = customer_side(c)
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


def _auth(token: str) -> dict:
    # The GridScan Agent V2 checks X-API-Key; the Bearer header is kept for agents that read it.
    return {"X-API-Key": token, "Authorization": f"Bearer {token}"} if token else {}


class _CallFailed(Exception):
    """The GridScan agent itself refused or failed a direct call (as opposed to the GridScan API answering)."""


RETRY_STATUSES = {429, 502, 503, 504}  # GridScan busy or a query timed out ("please retry"): worth one more try
RETRY_DELAY = 1.5


async def _tool_call(client: httpx.AsyncClient, url: str, tool: str, arguments: dict) -> dict:
    """One read-only GridScan API call by tool name, without the model; retried once if GridScan was busy."""
    body = await _tool_call_once(client, url, tool, arguments)
    if body.get("status_code") in RETRY_STATUSES:
        await asyncio.sleep(RETRY_DELAY)
        body = await _tool_call_once(client, url, tool, arguments)
    return body


async def _tool_call_once(client: httpx.AsyncClient, url: str, tool: str, arguments: dict) -> dict:
    response = await client.post(f"{url}/api/tools/{tool}/call", json={"arguments": arguments})
    if response.status_code != 200:
        try:
            detail = response.json().get("detail")
        except Exception:
            detail = None
        extra = f": {_short(detail, 200)}" if isinstance(detail, str) and detail.strip() else ""
        raise _CallFailed(f"GridScan agent returned HTTP {response.status_code}{extra}")
    try:
        body = response.json()
    except Exception:
        body = None
    if not isinstance(body, dict):
        raise _CallFailed("GridScan agent's answer wasn't in the expected form")
    return body


def _call_log(body: dict, endpoint: str) -> dict:
    """The call as the results record it (the same fields the chat lookups' tool calls had)."""
    status = body.get("status_code")
    return {"endpoint": body.get("endpoint") or endpoint, "status_code": status, "success": status == 200,
            "duration_ms": body.get("duration_ms")}


def _api_error(status, what: str) -> str:
    if status in (401, 403):
        return f"the GridScan API rejected the GridScan agent's credentials (HTTP {status}); check its project ID"
    if not isinstance(status, int) or status <= 0:
        return f"the GridScan API isn't reachable for the {what} (through the GridScan agent)"
    return f"the GridScan API returned HTTP {status} for the {what}"


def tx_list(data) -> list[dict] | None:
    """[{tx, block_time}] from an address's transaction list, newest first as asked; None when it isn't one."""
    rows = data.get("data") if isinstance(data, dict) else data
    if not isinstance(rows, list):
        return None
    out = []
    for r in rows:
        tx, when = (r.get("tx_hash"), r.get("block_time")) if isinstance(r, dict) else (None, None)
        if not (isinstance(tx, str) and _TX.match(tx)) or isinstance(when, bool) or not isinstance(when, int):
            return None
        out.append({"tx": tx, "block_time": when})
    return out


def night_received(data, address: str) -> int | None:
    """Raw NIGHT units a transaction's outputs paid to address (0 when none); None when it isn't a tx's UTxOs.
    A transaction is a NIGHT receipt when an output to this address contains the NIGHT unit."""
    if not isinstance(data, dict) or not isinstance(data.get("outputs"), list):
        return None
    total = 0
    for o in data["outputs"]:
        if not isinstance(o, dict) or not isinstance(o.get("amount"), list):
            return None
        if o.get("address") != address:
            continue
        for a in o["amount"]:
            if isinstance(a, dict) and a.get("unit") == NIGHT_UNIT:
                if not str(a.get("quantity", "")).isdigit():
                    return None
                total += int(a["quantity"])
    return total


async def night_check(url: str, address: str, client: httpx.AsyncClient) -> tuple:
    """(night, error, api_calls, details): the address's TX_WINDOW newest transactions, each one's UTxOs, and the
    NIGHT they paid to it, all read in code. night is {"received": False} (plus "no_history" for an address
    GridScan has never seen) or the latest receipt {"received": True, "date", "amount", "tx", "receipts"}.
    details: each transaction's UTxOs by hash, so the latest receipt's source needs no second call."""
    calls: list[dict] = []
    body = await _tool_call(client, url, ADDRESS_TXS_TOOL, {"address": address, "order": "desc", "count": TX_WINDOW})
    calls.append(_call_log(body, f"GET /api/addresses/{address}/transactions"))
    status = body.get("status_code")
    if status == 404:  # a valid address GridScan has no record of: never used on chain
        calls[-1]["no_history"] = True
        return {"received": False, "no_history": True}, None, calls, {}
    if status != 200:
        return None, _api_error(status, "transaction list"), calls, {}
    txs = tx_list(body.get("data"))
    if txs is None:
        return None, "GridScan's transaction list wasn't in the expected form", calls, {}
    limit = asyncio.Semaphore(DETAIL_CONCURRENCY)

    async def detail(tx: str) -> dict:
        async with limit:
            return await _tool_call(client, url, TX_UTXOS_TOOL, {"hash": tx})
    bodies = await asyncio.gather(*(detail(t["tx"]) for t in txs))
    details, receipts, error = {}, [], None
    for t, b in zip(txs, bodies):
        calls.append(_call_log(b, f"GET /api/txs/{t['tx']}/utxos"))
        if error:
            continue
        if b.get("status_code") != 200:
            error = _api_error(b.get("status_code"), "transaction details")
            continue
        received = night_received(b.get("data"), address)
        if received is None:
            error = "a transaction's details from GridScan weren't in the expected form"
            continue
        details[t["tx"]] = b.get("data")
        if received:
            receipts.append({**t, "raw": received})
    if error:
        return None, error, calls, details
    complete = len(txs) < TX_WINDOW  # fewer than the window: every transaction the address has was read
    if not receipts:
        return {"received": False, "complete": complete}, None, calls, details
    latest = max(receipts, key=lambda r: r["block_time"])  # the first of equals: the list is newest first
    when = datetime.fromtimestamp(latest["block_time"], timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
    every = [{"tx": r["tx"], "raw": r["raw"],
              "date": datetime.fromtimestamp(r["block_time"], timezone.utc).strftime("%Y-%m-%d %H:%M UTC")}
             for r in receipts]
    return ({"received": True, "date": when, "amount": night_amount(latest["raw"]), "tx": latest["tx"],
             "receipts": len(receipts), "all_receipts": every, "complete": complete}, None, calls, details)


def source_from(data, address: str, tx: str) -> dict:
    """Who spent NIGHT into the latest receipt, read from that transaction's UTxOs (already fetched)."""
    result = {"ok": False, "tx": tx, "senders": [], "error": None}
    parsed = parse_source(data, address, tx) if data is not None else None
    if data is None:
        result["error"] = "the transaction wasn't fetched"
    elif parsed is None:
        result["error"] = "the transaction wasn't in the expected form"
    else:
        result.update(ok=True, **parsed)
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


# A skipped thaw isn't redeemed on its own: its NIGHT rolls into the next thaw, and the redemption API
# reports that next thaw's amount with the skipped NIGHT included (ticket 9670: 22,942 / 45,884 / 68,826 /
# 91,768 NIGHT, the last one confirmed and received in full). So skipped amounts must never be added to
# the others: that counts the same NIGHT again and makes a fully redeemed allocation look unclaimed.
REDEEMED_STATUSES = ("confirmed", "redeemed")


def _rolled_into(thaws: list[dict]) -> dict[int, dict | None]:
    """For each skipped thaw (by index), the next thaw in the schedule, which its NIGHT rolled into
    (None when it is the last thaw listed)."""
    return {i: (thaws[i + 1] if i + 1 < len(thaws) else None)
            for i, t in enumerate(thaws) if t["status"] == "skipped"}


def _counted(thaws: list[dict]) -> list[dict]:
    """The thaws whose amounts add up to the allocation: every thaw except a skipped one that has a later
    thaw (its NIGHT is already in that thaw's amount)."""
    rolled = _rolled_into(thaws)
    return [t for i, t in enumerate(thaws) if not (i in rolled and rolled[i] is not None)]


def redemption_payouts(night: dict, details: dict, address: str) -> list[dict]:
    """The NIGHT receipts paid from script addresses only (what a redemption payout looks like), from the
    transactions already fetched: [{tx, raw, date}]."""
    out = []
    for r in night.get("all_receipts") or []:
        parsed = parse_source(details.get(r["tx"]), address, r["tx"]) if details.get(r["tx"]) is not None else None
        kinds = {s["kind"] for s in (parsed or {}).get("senders", []) if s["kind"] != "self"}
        if kinds == {"script"}:
            out.append(r)
    return out


def paid_skipped(result: dict) -> dict[int, dict]:
    """Skipped thaws (by index) that a redemption payout the schedule doesn't list matches exactly (same amount,
    on or after the thaw's date): the portal says skipped, but the chain shows it was redeemed (ticket 9665)."""
    thaws = (result.get("thaw_schedule") or {}).get("thaws") or []
    listed = {t["tx"] for t in thaws if t["tx"]}
    free = [p for p in result.get("payouts") or [] if p["tx"] not in listed]
    out: dict[int, dict] = {}
    for i, t in enumerate(thaws):
        if t["status"] != "skipped":
            continue
        match = next((p for p in free if p["raw"] == _units(t["amount"]) and p["date"][:10] >= t["date"]), None)
        if match:
            out[i] = match
            free.remove(match)
    return out


def redeemable_check(result: dict) -> dict | None:
    """Known portal issue: the portal can show a thaw as redeemable that has in fact been redeemed already, so
    a manual redemption fails. When a thaw is redeemable, compare the redemption payouts on chain with the
    schedule. {"state": "already_redeemed" | "not_paid_out", "text"}; None when no thaw is redeemable or the
    NIGHT check didn't complete."""
    schedule = result.get("thaw_schedule") or {}
    night = result.get("night")
    if not schedule.get("ok") or not schedule.get("thaws") or not result.get("ok") or not night:
        return None
    counted = _counted(schedule["thaws"])
    redeemable = [t for t in counted if t["status"] == "redeemable"]
    if not redeemable:
        return None
    due = sum(_units(t["amount"]) for t in redeemable)
    allocation = sum(_units(t["amount"]) for t in counted)
    payouts = result.get("payouts") or []
    paid = sum(p["raw"] for p in payouts)
    listed = {t["tx"] for t in schedule["thaws"] if t["tx"]}
    unlisted = [p for p in payouts if p["tx"] not in listed]
    head = (f"Redeemable thaw check (on chain): the portal shows {night_amount(due)} as redeemable "
            f"({', '.join(t['date'] for t in redeemable)}).")
    if paid and (paid >= allocation or sum(p["raw"] for p in unlisted) >= due):
        txs = "; ".join(f"{night_amount(p['raw'])} on {p['date']} (tx {p['tx']})" for p in unlisted)
        return {"state": "already_redeemed", "text": (
            f"{head} But this address has already received {night_amount(paid)} in "
            f"{_plural(len(payouts), 'redemption payout')} (NIGHT from a script address)"
            f"{(', including ' + _plural(len(unlisted), 'payout') + ' the schedule does not list: ' + txs) if unlisted else ''}"
            ". That covers "
            f"{'the whole allocation of ' + night_amount(allocation) if paid >= allocation else 'the redeemable amount'}"
            ", so it has already been redeemed. This is the known portal issue where the portal still shows an "
            "allocation that has already been redeemed: the NIGHT is already at this address, and a manual "
            "redemption will fail and isn't needed.")}
    window = ("all of its transactions" if night.get("complete")
              else f"its {TX_WINDOW} most recent transactions (older ones weren't read)")
    return {"state": "not_paid_out", "text": (
        f"{head} No redemption payout on chain covers it: redemption payouts received in {window}: "
        f"{night_amount(paid)}. The redeemable thaw has not been paid out, so the manual redemption steps apply.")}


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
    thaws = schedule["thaws"]
    rolled = _rolled_into(thaws)
    paid = paid_skipped(result)
    lines = ["Redemption schedule (Midnight redemption API):"]
    for i, t in enumerate(thaws):
        line = f"- {t['date']}: {t['amount']}, {t['status']}"
        if i in paid:
            line += (f" (but the chain shows it redeemed: a redemption payout of the same amount on "
                     f"{paid[i]['date']}, tx {paid[i]['tx']}, which the schedule doesn't list)")
        elif i in rolled:
            line += (f" (not redeemed separately: rolled into the {rolled[i]['date']} thaw, whose amount "
                     "includes it)" if rolled[i] else " (no later thaw listed)")
        if t["tx"]:
            line += f" (tx {t['tx']}{', the latest NIGHT receipt' if t['tx'] == latest else ''})"
        lines.append(line)
    if check := redeemable_check(result):
        lines.append(check["text"])
    return lines


async def lookup(url: str, address: str, client: httpx.AsyncClient, thaw_url: str = "") -> dict:
    started = time.monotonic()
    result = {"address": address, "ok": False, "error": None, "api_calls": [],
              "checked_at": datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")}
    # The redemption schedule doesn't depend on the address's on-chain history, so it's checked for every
    # address, alongside the NIGHT check (an address that has never been used can still have thaws).
    schedule = None
    if thaw_url:
        schedule = asyncio.ensure_future(thaw_schedule_v2(url, address, client) if thaw_url == THAW_VIA_V2
                                         else thaw_schedule(thaw_url, address, client))
    try:
        night, error, calls, details = await night_check(url, address, client)
        result["api_calls"] = calls
        result["night"], result["error"] = night, error
        result["ok"] = error is None
        if result["ok"] and night["received"]:
            result["receipt_source"] = source_from(details.get(night["tx"]), address, night["tx"])
            result["payouts"] = redemption_payouts(night, details, address)
    except _CallFailed as e:
        result["error"] = str(e)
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
    counted = _counted(thaws)
    by_status: dict[str, list[dict]] = {}
    for t in counted:
        by_status.setdefault(t["status"], []).append(t)
    parts = [f"{len(ts)} {status} ({night_amount(sum(_units(t['amount']) for t in ts))})"
             for status, ts in by_status.items()]
    total = night_amount(sum(_units(t["amount"]) for t in counted))
    rolled = len(thaws) - len(counted) - len(paid_skipped(result))  # skipped thaws the chain shows paid aren't rolled
    if rolled <= 0:
        text = (f" The Midnight redemption API lists {_plural(len(thaws), 'thaw')} for this address, "
                f"{total} in all: {', '.join(parts)}.")
    else:
        text = (f" The Midnight redemption API lists {_plural(len(thaws), 'thaw')} for this address. "
                f"{_plural(rolled, 'skipped thaw')} {'was' if rolled == 1 else 'were'} not redeemed separately: "
                "skipped NIGHT rolls into the next thaw and is included in its amount, so it is not extra NIGHT. "
                f"Allocation: {total} in all: {', '.join(parts)}.")
    if counted and all(t["status"] in REDEEMED_STATUSES for t in counted):
        text += (" Nothing is left to redeem: every thaw was redeemed"
                 f"{' or rolled into a redeemed thaw' if rolled else ''}.")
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


def redemption_summary(result: dict, today: str | None = None) -> str:
    """The schedule worked out in code (allocation, what's redeemed, whether anything is left), for the models:
    they must not do this arithmetic themselves (skipped thaws are already inside the next thaw's amount)."""
    schedule = result.get("thaw_schedule") or {}
    if not schedule.get("ok") or not schedule.get("thaws"):
        return ""
    text = schedule_description(result, today or datetime.now(timezone.utc).strftime("%Y-%m-%d")).strip()
    if check := redeemable_check(result):
        text += f" {check['text']}"
    return text


def draft_context(results: list[dict], today: str | None = None) -> list[dict]:
    return [{"address": r["address"], "checked_at": r["checked_at"], "night": night_line(r),
             **({"redemption_schedule": thaw_lines(r)} if r.get("thaw_schedule") else {}),
             **({"redemption_summary": s} if (s := redemption_summary(r, today)) else {}),
             **({"latest_receipt_source": source_lines(r)} if r.get("receipt_source") else {})} for r in results]
