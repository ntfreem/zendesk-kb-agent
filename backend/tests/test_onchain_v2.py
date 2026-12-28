"""GridScan Agent V2 integration of the on-chain check: X-API-Key on every direct tool call, no model. Offline."""
import asyncio

import httpx

from ticket_agent import onchain

ADDR = "addr1qy095kefntej0adc6cv2nvlq2t7r3c8lv37amdn8jd98n7j58njxy545ldalpghka7sx94479e49pt7w94mc0ehe0kasfvrdam"


def test_lookups_send_the_key_and_use_only_direct_tool_calls(monkeypatch):
    from tests.test_onchain import _gridscan, ADDR as A
    chain, seen = _gridscan()
    keys = []

    def handler(request):
        keys.append(request.headers.get("x-api-key"))
        return chain(request)
    real = httpx.AsyncClient
    monkeypatch.setattr(onchain.httpx, "AsyncClient", lambda **kw: real(transport=httpx.MockTransport(handler), **kw))
    [result] = asyncio.run(onchain.lookups("http://gs", [A], "", token="t0ken"))
    assert result["ok"] is True and result["night"]["received"]
    assert set(keys) == {"t0ken"} and len(keys) == 5  # the list and 4 transactions; no chat, no session to delete
    assert {tool for tool, _ in seen} == {onchain.ADDRESS_TXS_TOOL, onchain.TX_UTXOS_TOOL}


def test_no_key_means_no_auth_headers():
    assert onchain._auth("") == {}
    assert onchain._auth("k") == {"X-API-Key": "k", "Authorization": "Bearer k"}


def test_config_reads_the_token(monkeypatch):
    from ticket_agent.config import AgentConfig
    monkeypatch.setenv("DATABASE_URL", "postgresql://x@127.0.0.1:1/x")
    monkeypatch.setenv("GRIDSCAN_AGENT_TOKEN", " t0ken ")
    assert AgentConfig.from_env().gridscan_agent_token == "t0ken"


# --- the redemption schedule through V2's Midnight API ---------------------------------------------

def _v2_thaws(answer=None, http_status=200, raise_exc=None):
    """A V2 agent whose direct tool call returns answer = {"status_code": ..., "data": ...}."""
    from tests.test_onchain import _gridscan, _utxo, PAYOUT, ADDR as A
    chain, _ = _gridscan(latest={**PAYOUT, "outputs": [_utxo(A, 46832755610)]})
    seen = []

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/tools/midnight_getThawSchedule/call":
            seen.append(request)
            if raise_exc:
                raise raise_exc
            return httpx.Response(http_status, json={"tool": "midnight_getThawSchedule", "api_id": "midnight",
                                                     "success": answer.get("status_code") == 200, **answer})
        assert request.headers.get("x-api-key") == "k"  # the NIGHT check's direct calls carry the key too
        return chain(request)

    async def run():
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler), headers=onchain._auth("k")) as client:
            return await onchain.lookup("http://gs", ADDR, client, onchain.THAW_VIA_V2)
    return asyncio.run(run()), seen


def test_the_schedule_comes_through_v2_with_the_agents_key():
    from tests.test_onchain import ADDR as A, THAWS
    import json
    global ADDR
    saved, ADDR = ADDR, A
    try:
        result, seen = _v2_thaws({"status_code": 200, "data": THAWS})
    finally:
        ADDR = saved
    assert len(seen) == 1 and seen[0].headers["x-api-key"] == "k"
    assert json.loads(seen[0].content) == {"arguments": {"address": A}}
    lines = onchain.thaw_lines(result)
    assert lines[0] == "Redemption schedule (Midnight redemption API):" and len(lines) == 4
    assert "origin" not in seen[0].headers      # the browser-like headers are V2's job now


def test_v2_schedule_answers_and_failures_read_like_the_direct_ones():
    from tests.test_onchain import ADDR as A
    global ADDR
    saved, ADDR = ADDR, A
    try:
        none, _ = _v2_thaws({"status_code": 400, "data": {"type": "no_redeemable_thaws", "info": "x"}})
        other, _ = _v2_thaws({"status_code": 400, "data": {"type": "invalid_address"}})
        down, _ = _v2_thaws({"status_code": 0, "data": "circuit breaker is OPEN"})
        odd, _ = _v2_thaws({"status_code": 200, "data": {"error": "nope"}})
        refused, _ = _v2_thaws({}, http_status=403)
        gone, _ = _v2_thaws(raise_exc=httpx.ConnectError("refused"))
    finally:
        ADDR = saved
    assert onchain.thaw_lines(none) == [
        "Redemption schedule (Midnight redemption API): nothing found for this address (no redeemable thaws)."]
    assert onchain.thaw_lines(other) == ["Redemption schedule not checked (redemption API returned HTTP 400, invalid_address)."]
    assert onchain.thaw_lines(down) == ["Redemption schedule not checked (redemption API isn't reachable (through the GridScan agent))."]
    assert onchain.thaw_lines(odd) == ["Redemption schedule not checked (redemption API's answer wasn't in the expected form)."]
    assert onchain.thaw_lines(refused) == ["Redemption schedule not checked (GridScan agent returned HTTP 403 for the redemption lookup)."]
    assert onchain.thaw_lines(gone)[0].startswith("Redemption schedule not checked (GridScan agent isn't reachable")


def test_config_defaults_to_v2_and_a_url_still_means_direct(monkeypatch):
    from ticket_agent.config import AgentConfig
    monkeypatch.setenv("DATABASE_URL", "postgresql://x@127.0.0.1:1/x")
    monkeypatch.delenv("MIDNIGHT_THAW_URL", raising=False)
    assert AgentConfig.from_env().midnight_thaw_url == onchain.THAW_VIA_V2
    monkeypatch.setenv("MIDNIGHT_THAW_URL", "https://x.example/thaws/{address}/schedule")
    assert AgentConfig.from_env().midnight_thaw_url.startswith("https://")
