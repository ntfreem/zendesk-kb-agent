import asyncio
import json
import logging

from anthropic import AsyncAnthropic

logger = logging.getLogger("ticket_agent.llm")


class LLMError(Exception):
    pass


def _parse_json(text: str, model: str, stop_reason: str | None) -> dict:
    start, end = text.find("{"), text.rfind("}")
    try:
        if start < 0 or end <= start:
            raise ValueError("no JSON object in the answer")
        data = json.loads(text[start:end + 1])
        if not isinstance(data, dict):
            raise ValueError("the answer is not a JSON object")
        return data
    except ValueError as e:
        why = " (the answer hit the output token limit and was cut off)" if stop_reason == "max_tokens" else ""
        raise LLMError(f"{model} returned malformed JSON{why}: {e}") from e


class Claude:
    """Single-shot Anthropic calls with the caller's key; no conversation history is kept."""

    def __init__(self, api_key: str, max_tokens: int = 16000):
        if not api_key:
            raise LLMError("No Anthropic API key: set ANTHROPIC_API_KEY or pass api_key in the request")
        self.client = AsyncAnthropic(api_key=api_key)
        self.max_tokens = max_tokens
        self.calls: list[dict] = []  # provenance: what the Anthropic API actually answered with

    async def complete(self, model: str, system: str, user: str, schema: dict | None = None) -> dict:
        request = dict(model=model, max_tokens=self.max_tokens, system=system,
                       messages=[{"role": "user", "content": user}])
        if schema:
            request["output_config"] = {"format": {"type": "json_schema", "schema": schema}}
        last = None
        for attempt in range(3):
            try:
                response = await self.client.messages.create(**request)
                break
            except Exception as e:  # transient API errors: retry, then surface
                last = e
                status = getattr(e, "status_code", None)
                if status in (400, 401, 403, 404, 422):
                    raise LLMError(f"Anthropic API error {status}: {getattr(e, 'message', str(e))}") from e
                await asyncio.sleep(1.5 ** attempt)
        else:
            raise LLMError(f"Anthropic API unavailable: {last}") from last
        if response.stop_reason == "refusal":
            raise LLMError(f"{model} declined the request")
        text = "".join(b.text for b in response.content if b.type == "text").strip()
        if not text:
            raise LLMError(f"{model} returned no text (stop_reason: {response.stop_reason})")
        self.calls.append({"requested_model": model, "response_model": response.model, "request_id": response.id})
        usage = {"input_tokens": getattr(response.usage, "input_tokens", 0) or 0,
                 "output_tokens": getattr(response.usage, "output_tokens", 0) or 0}
        if response.stop_reason == "max_tokens" and not schema:
            logger.warning(f"{model} answer was cut off at max_tokens={self.max_tokens}")
        return {"text": text, "data": _parse_json(text, model, response.stop_reason) if schema else None,
                "usage": usage, "stop_reason": response.stop_reason, "model": model}

    async def close(self) -> None:
        await self.client.close()
