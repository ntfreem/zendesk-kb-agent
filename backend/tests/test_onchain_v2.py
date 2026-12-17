"""GridScan Agent V2 integration of the on-chain check: X-API-Key, namespaced sessions deleted after use. Offline."""
import asyncio

import httpx

from ticket_agent import onchain

ADDR = "addr1qy095kefntej0adc6cv2nvlq2t7r3c8lv37amdn8jd98n7j58njxy545ldalpghka7sx94479e49pt7w94mc0ehe0kasfvrdam"


def test_lookup_sends_the_key_and_deletes_its_session(monkeypatch):
    seen = []

    def handler(request):
        seen.append((request.method, request.url.path, request.headers.get("x-api-key")))
        if request.method == "POST":
            return httpx.Response(200, json={"reply": "NIGHT receipts: none", "tool_calls": [
                {"endpoint": f"/api/addresses/{ADDR}/transactions", "status_code": 200, "success": True}]})
        return httpx.Response(200, json={"status": "cleared"})

    real = httpx.AsyncClient
    monkeypatch.setattr(onchain.httpx, "AsyncClient", lambda **kw: real(transport=httpx.MockTransport(handler), **kw))
    [result] = asyncio.run(onchain.lookups("http://gs", [ADDR], "", token="t0ken"))
    assert result["ok"] is True
    post, delete = seen
    assert post[:2] == ("POST", "/api/chat") and post[2] == "t0ken"
    assert delete[0] == "DELETE" and delete[1].startswith("/api/sessions/zendesk-ticket-agent:") and delete[2] == "t0ken"


def test_no_key_means_no_auth_headers():
    assert onchain._auth("") == {}
    assert onchain._auth("k") == {"X-API-Key": "k", "Authorization": "Bearer k"}


def test_config_reads_the_token(monkeypatch):
    from ticket_agent.config import AgentConfig
    monkeypatch.setenv("DATABASE_URL", "postgresql://x@127.0.0.1:1/x")
    monkeypatch.setenv("GRIDSCAN_AGENT_TOKEN", " t0ken ")
    assert AgentConfig.from_env().gridscan_agent_token == "t0ken"
