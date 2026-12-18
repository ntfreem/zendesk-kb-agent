"""A valid address GridScan has no record of (never used) is reported as having no transaction history, not as
a failed lookup, and its redemption schedule is still checked."""
import asyncio
import os
import sys

import httpx

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from ticket_agent import onchain  # noqa: E402

ADDR = "addr1q8w9krzpnttrpm5atqfqf6j2wuchnurqexg2atvhh3mrtyehtv6dk3uy8m8rldzx024u40rupq7l8gfctrrdqxj6e3lqy3u3x6"
NO_HISTORY_CALL = {"endpoint": f"GET /api/addresses/{ADDR}/transactions", "status_code": 404, "success": True,
                   "duration_ms": 50, "no_history": True}


def _run(reply, tool_calls, thaw_status=400, thaw_body=None):
    seen = []

    def handler(request: httpx.Request):
        seen.append(request.url.path)
        if request.url.path == "/api/chat":
            return httpx.Response(200, json={"reply": reply, "tool_calls": tool_calls})
        return httpx.Response(200, json={"success": True, "status_code": thaw_status, "data": thaw_body or {
            "info": "Nothing found for the provided address: CheckNotFound", "type": "no_redeemable_thaws"}})

    async def go():
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            return await onchain.lookup("http://v2.test", ADDR, client, onchain.THAW_VIA_V2)
    return asyncio.run(go()), seen


def test_the_model_saying_no_history_is_read_as_such():
    night, error = onchain.parse_receipt("NIGHT receipts: no history")
    assert error is None and night == {"received": False, "no_history": True}


def test_no_history_from_the_api_calls_even_if_the_reply_is_off():
    night, error = onchain.parse_receipt("The address isn't on chain.", [NO_HISTORY_CALL])
    assert error is None and night["no_history"]


def test_an_unused_address_is_reported_plainly_and_its_schedule_checked():
    result, seen = _run("NIGHT receipts: no history", [NO_HISTORY_CALL])
    assert result["ok"] and result["night"]["no_history"]
    assert "/api/tools/midnight_getThawSchedule/call" in seen
    line = onchain.night_line(result)
    assert line.startswith("No transaction history") and "404" not in line
    assert onchain.thaw_lines(result) == [
        "Redemption schedule (Midnight redemption API): nothing found for this address (no redeemable thaws)."]
    finding = onchain.finding_lines(result)[0]
    assert "never been used on chain" in finding and "no thaws registered" in finding
    assert "404" not in onchain.summary_section([result])


def test_an_unused_address_can_still_have_thaws():
    body = {"thaws": [{"amount": 2858868785, "thawing_period_start": "2026-12-10T00:00:00Z", "status": "redeemable",
                       "transaction_id": None}]}
    result, _ = _run("NIGHT receipts: no history", [NO_HISTORY_CALL], thaw_status=200, thaw_body=body)
    assert result["night"]["no_history"] and result["thaw_schedule"]["thaws"][0]["amount"] == "2,858.868785 NIGHT"
    assert "lists 1 thaw" in onchain.finding_lines(result, today="2026-12-01")[0]


def test_the_schedule_is_checked_even_when_the_night_check_fails():
    result, seen = _run("garbled", [{"endpoint": "GET /api/addresses/x/transactions", "status_code": 500,
                                     "success": False}])
    assert not result["ok"] and "/api/tools/midnight_getThawSchedule/call" in seen
    assert result["thaw_schedule"]["none_found"]
    assert "no thaws registered" in onchain.finding_lines(result)[0]
