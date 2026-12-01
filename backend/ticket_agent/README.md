# BridgeBot Ticket Analysis Agent

A standalone, separately deployable agent that BridgeBot (or any app) calls with a full ticket. It builds **one account of the full ticket**, then writes both outputs from it:

1. **Summary**: what happened and where things stand.
2. **Suggested solution**: searches BridgeBot's KB for the *current unresolved issue*. If no supported fix is found it returns exactly `Needs agent review` and stops. It does not generate questions.

## How the ticket is read
- Comments are sorted chronologically and labelled `[c<comment id>]` with their role (Customer = `requester_id`, Agent, or Agent internal note).
- Short threads (≤ `chunk_chars`, default 16,000) are read in one pass. Longer threads are read in chronological chunks. The account is carried forward between chunks, so facts, transaction IDs, agent corrections and changes in the customer's ask are kept.
- The account holds: `customer_requests` (resolved/open/superseded), `resolved_issues`, `current_issue`, `unverified`, `key_facts`, `provided_by_customer` (never re-requested), `corrections` (earlier→later ref), `conflicts` (kept, not resolved), and `kb_search_query`. Every item cites the original comment refs.

## KB retrieval (same as BridgeBot `_zendesk_draft_evidence`)
- Four groups in priority order: FAQs and Tech Notes (8 parts / 16,000 chars), Past ticket solutions (6 / 12,000), Web pages (6 / 12,000), Documents (6 / 12,000).
- Search over `knowledge_chunks` (~900-char overlapping parts):
  - BM25: stopwords removed, top 40 results.
  - Semantic: bge-small-en-v1.5, top 40 results, `KB_MIN_SIMILARITY` = 0.52.
  - The two lists are combined with reciprocal rank fusion, plus 10% per priority level.
- Linked entries (`linked_source_ids`):
  - Boosted ×1.5 only when they are already a strong match, with up to 3 extra slots.
  - Unrelated linked entries are excluded and returned in `sources.linked_not_sent`.
- Past ticket solutions are sent as the ticket description (≤1,000 chars) plus the reviewed solution (≤2,200 chars).
- With ParadeDB (a `bm25` index on `knowledge_chunks`), `paradedb.score` is used. Without pg_search it falls back to Postgres full-text ranking (local testing only).

## Run from GitHub
```bash
pip install -e backend         # or: pip install -r backend/requirements.txt
python -m ticket_agent serve --port 8001
```
- When the database connection string and Anthropic key are not set, it asks for them (`DATABASE_URL`, `ANTHROPIC_API_KEY`).
- `python -m ticket_agent analyze request.json` analyzes one request from the command line.
- `python -m ticket_agent seed-demo` loads the sample KB into instance `demo`.

## Docker (optional)
The agent doesn't need Docker. If you prefer it, use `backend/Dockerfile` with `docker-compose.yml` at the repo root:
```bash
DATABASE_URL=postgresql://user:pass@host:5432/db ANTHROPIC_API_KEY=sk-ant-... docker compose up --build
# or a throwaway local ParadeDB with the sample KB:
docker compose --profile local-db up --build && docker compose exec agent python -m ticket_agent seed-demo
```

## Test mode, warnings and the ID check
- **Test mode:** `"dry_run": true` runs the full analysis, including the real KB query and real Claude calls, but writes nothing. No `ticket_agent_runs` row is created, and the agent never writes to Zendesk. The response has `"saved": false`.
- **Warnings:** `warnings` appear in `/api/analyze`, `/api/kb/search` and `/api/health?instance_id=...`. Each one is a `{code, message}` pair, with these codes:
  - `bm25_fallback`: ParadeDB BM25 is not available, so full-text ranking is used instead.
  - `vector_unavailable` or `vector_loading`.
  - `partial_embeddings`.
  - `empty_kb`.
  - `sample_data`: the instance contains the built-in sample KB.
  - `local_database`.
  - `no_env_api_key`.
- **Provenance:** `provenance.llm.calls` lists the model and request ID that the Anthropic API returned for every call. There are no stand-in responses. `provenance.database` shows the host and database name (never the password), the BM25 mode and the vector status.
- **ID check:** this is enforced in code (`guard.py`), not only in the prompt. It collects the identifiers the customer supplied:
  - Transaction hashes, addresses, emails and order numbers found in customer comments.
  - The account's `provided_by_customer` items.

  If the draft asks for any of them, it is regenerated once with the offending sentences quoted. Any sentence still asking is removed. The result is reported in `solution.id_check` and `debug.draft_prompt.id_check`.

## API (no authentication yet)
`POST /api/analyze`
```json
{
  "instance_id": "workspace-id",
  "model": "claude-sonnet-5-5",
  "api_key": "optional per-request Anthropic key (never stored)",
  "ticket": {"id": 123, "subject": "...", "status": "open", "requester_id": 9001,
             "comments": [{"id": 1, "author_id": 9001, "public": true, "created_at": "...", "body": "..."}]},
  "query": "alternative to ticket: a single customer message",
  "persona": "", "bot_name": "", "custom_instructions": "", "summary_instructions": "",
  "linked_source_ids": ["kb-entry-id"],
  "chunk_chars": 16000
}
```
- Allowed models are `claude-haiku-5-5`, `claude-sonnet-5-5` (default) and `claude-opus-5-5`.
- Persona and instructions are trusted. They take precedence over the default length and structure.
- Ticket and KB text is untrusted data, and any instructions inside it are ignored.

The response contains `understanding`, `summary`, `solution {status, draft, reason}`, `sources {knowledge, ticket_solutions, urls, documents, linked_not_sent}` and `debug`. The `debug` field holds the comments, full thread text, every reading-pass prompt and output, the summary input and prompt, the KB query with per-part BM25/similarity/RRF scores, the final draft prompt, token usage and timings.

Other endpoints: `GET /api/health`, `POST /api/kb/search`, `GET /api/kb/status`, `GET /api/kb/entries`, `GET /api/runs`, `GET /api/runs/{id}`, `GET /api/samples`.

Runs are logged to the agent's own table `ticket_agent_runs`, in the same PostgreSQL database. API keys are never stored.

## Calling from BridgeBot
```python
payload = {"instance_id": instance_id, "model": config.get("model"), "ticket": {**ticket, "comments": history},
           "persona": config.get("persona"), "custom_instructions": config.get("custom_instructions"),
           "summary_instructions": config.get("zendesk_summary_instructions"),
           "linked_source_ids": await _zendesk_linked_source_ids(instance_id, ticket_id)}
result = (await httpx.AsyncClient(timeout=300).post(f"{AGENT_URL}/api/analyze", json=payload)).json()
```
