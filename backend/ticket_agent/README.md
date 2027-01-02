# BridgeBot Ticket Analysis Agent

A standalone, separately deployable agent that BridgeBot (or any app) calls with a full ticket. It builds **one account of the full ticket**, then writes both outputs from it:

1. **Summary**: what happened and where things stand.
2. **Suggested solution**: searches BridgeBot's KB for the *current unresolved issue*. If no supported fix is found it returns exactly `Needs agent review` and stops. It does not generate questions.

## How the ticket is read
- Comments are sorted chronologically and labelled `[c<comment id>]` with their role (Customer = `requester_id` or a comment `role` of `end-user`/`customer`; Agent = `agent`/`admin` or no role; Agent internal note).
- Short threads (≤ `chunk_chars`, default 16,000) are read in one pass. Longer threads are read in chronological chunks. The account is carried forward between chunks, so facts, transaction IDs, agent corrections and changes in the customer's ask are kept.
- The account holds: `original_issue`, `customer_objective`, `customer_requests` (resolved/open/superseded/unclear), `open_issues` (each unrelated problem separately), `resolved_issues`, `current_issue` (the latest open issue, kept for compatibility), `unverified`, `key_facts`, `provided_by_customer` (never re-requested), `corrections` (earlier→later ref), `conflicts` (kept, not resolved), `missing_information`, `kb_search_query` and `needs_destination_address` (also under `extensions`, a custom domain field). Every item cites the original comment refs; issues have ids and other items link to them.
- **Model output format (spec 069, `model_format.py`).** The model doesn't write the account structure (`prompts.ACCOUNT_SCHEMA`) directly: one object type per account list compiled into a grammar larger than the API accepts. It writes one classified list (`model_format.OUTPUT_SCHEMA`: every item tagged with its account section), which code converts into the account before any check, and back again for the account carried into the next chunk. Each section's classification has its own field with only its own values: `status` (requests), `kind` (key facts) and `resolution_basis` (resolved issues), each validated on its own. Anything the account can't hold (an unknown section, an empty or unknown classification, a field the section doesn't use, a second original issue) is recorded in `account_checks.conversion`. Changing the output schema needs the opt-in live test (`tests/test_model_format_live.py`) on the configured model.
- **Claim identity across chunks (spec 069).** Every account item carries `claim`, a stable id (`k1`, `k2`, ...) assigned in code. The carried account shows each item with its id in `claims`; the model keeps it when it keeps, rewords, moves or combines an item, and a corrections or conflicts item lists the claims it replaces. `account.preserve` decides by id, never by a shared comment reference: continued (dropped refs put back), changed (only a correction or conflict lists it) or lost (restored unchanged, with a `restored_note` when a later entry cites the same comment). Reworded, combined and replaced claims keep their original text and refs under `previous`. A status or relevance change needs an entry the claim didn't already cite. A request is resolved only through the issues it names in `issues`: every one resolved with supported evidence, else it becomes `unclear` (never by a shared comment; resolving one issue doesn't resolve a request involving others; a status is never raised). `claim` and `previous` stay out of the summary input and the draft's account (`account.summary_view`, `legacy_view`).
- **Checked in code (spec 069, `account.py`).** Each item carries `said_by`, `verification` (stated, reported_checked, established, ai_note_only, disputed, unsupported) and `relevance` from the model, checked against the entries' metadata, plus `sources`, `origin`, `temporal` (current or historical) and `dates` derived in code; `participants` lists roles only. A BridgeBot AI note is never more than `ai_note_only`; an issue is resolved only on a customer's confirmation or a human agent's report of the action done, otherwise it stays open as `resolution: unconfirmed`. Invalid refs, refs written in text, identifiers not found verbatim in the ticket, attribution and verification corrections, merged duplicates, gendered language and what changed between chunks (lost items are restored, legitimate corrections aren't) are all recorded in `account_checks`; nothing is dropped silently. The suggested-solution draft receives the account in its earlier shape.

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
- The ticket being analysed never gets its own saved solution as evidence (matched by its Zendesk URL or `zendesk-ticket-<id>` tag); left-out entries are listed in `sources.own_ticket_left_out`.
- With ParadeDB (a `bm25` index on `knowledge_chunks`), `paradedb.score` is used. Without pg_search it falls back to Postgres full-text ranking (local testing only).

## Run from GitHub
```bash
pip install -e backend         # or: pip install -r backend/requirements.txt
python -m ticket_agent serve --port 8001
```
- Settings are read from `backend/.env` (the same file `uvicorn server:app` uses), then `./.env`. Real environment variables win. Copy `backend/.env.example` to start.
- `serve` asks for anything that isn't set:
  - the database connection string (`DATABASE_URL`)
  - the Anthropic key (`ANTHROPIC_API_KEY`)
  - the **operator key** (`TICKET_AGENT_ACCESS_KEY`, at least 32 characters; leave it empty to generate one, which is printed once, or enter `-` for none). It's optional: see *Keys* below.
  - the **allowed sites** (`CORS_ORIGINS`)
- Without a terminal (Docker, systemd), `serve` refuses to start when the operator key is set but shorter than 32 characters, or when `CORS_ORIGINS` is empty or `*`. With no operator key, it starts and accepts workspace keys only.
- `python -m ticket_agent analyze request.json` analyzes one request from the command line.
- `python -m ticket_agent seed-demo` loads the sample KB into instance `demo`.

## Docker (optional)
The agent doesn't need Docker. If you prefer it, use `backend/Dockerfile` with `docker-compose.yml` at the repo root:
```bash
DATABASE_URL=postgresql://user:pass@host:5432/db ANTHROPIC_API_KEY=sk-ant-... \
TICKET_AGENT_ACCESS_KEY=$(python -c 'import secrets; print(secrets.token_urlsafe(32))') \  # optional operator key
CORS_ORIGINS=https://bridgebot.example.com docker compose up --build
# or a throwaway local ParadeDB with the sample KB:
docker compose --profile local-db up --build && docker compose exec agent python -m ticket_agent seed-demo
```

## Test mode, warnings and the ID check
- **Test mode:** `"dry_run": true` runs the full analysis, including the real KB query and real Claude calls, but writes nothing. No `ticket_agent_runs` row is created, and the agent never writes to Zendesk. The response has `"saved": false`.
- **Warnings:** `warnings` appear in `/api/analyze`, `/api/kb/search` and `/api/health?instance_id=...`. Each one is a `{code, message}` pair, with these codes:
  - `bm25_fallback`: ParadeDB BM25 is not available, so full-text ranking is used instead.
  - `bm25_failed`: a bm25 index exists but no query syntax works, or the last keyword query failed.
    - On startup and on every health call, the agent probes which syntax works: `paradedb.parse(..., lenient => true)` with `paradedb.score` (pg_search 0.20 and later, or earlier than 0.19), or the same with `pdb.parse`/`pdb.score` (0.19), or `paradedb.parse` without `lenient`.
  - `vector_failed`: the real error message, if the distance probe or the last vector query failed.
  - `pgvector_old`: pgvector older than 0.8. `hnsw.iterative_scan` is skipped instead of failing silently, but filtered searches can return fewer matches.
  - `vector_unavailable` or `vector_loading`.
  - `partial_embeddings`.
  - `empty_kb`.
  - `sample_data`: the instance contains the built-in sample KB.
  - `no_env_api_key`.
- **Provenance:** `provenance.llm.calls` lists the model and request ID that the Anthropic API returned for every call. There are no stand-in responses. `provenance.database` shows the host and database name (never the password), the BM25 mode and the vector status.
- **Summary highlights (added in code):** the full text of each Tech Note the suggested solution relied on (the draft model names them in `tech_notes_used`; code checks each against the Tech Notes it was sent). When the solution is "Needs agent review", only Tech Notes the draft model is highly confident match the ticket's issue (`tech_notes_matching`) are shown, usually none; a Tech Note is never shown just because it ranked well in search. On claim, redemption or NIGHT tickets (`needs_destination_address` from the understanding pass), when the customer gave no valid Cardano mainnet address, the summary starts with a highlighted "⚠ Destination address needed" line asking the agent to request it, quoting any address that failed the check. **SecondFi incident:** when the customer (in their own comments or a chat transcript) mentions SecondFi and the knowledge evidence includes the SecondFi incident Tech Note, that Tech Note goes first in the summary, ahead of the written summary; the address warning becomes a "Destination address optional" line (ask for it only if the customer wants their allocation checked); and the suggested solution starts with a fixed line telling the reply to lead with the Tech Note's position. The result carries `secondfi_incident`. When the request's `spam` (sent by BridgeBot: `{"state": "suspected" | "spam", "reason"}`) flags the ticket, the summary opens with a double-highlighted "⚠⚠ SUSPECTED SPAM ⚠⚠" or "⚠⚠ MARKED AS SPAM ⚠⚠" banner with the reason, followed only by a one-line description of the message (a short spam prompt; the first line is kept, without formatting). No Tech Notes, destination-address request or GridScan lookups for flagged tickets; the suggested solution still runs. The result carries `tech_notes`, `destination_address` and `spam`.
- **On-chain checks (optional):** with `GRIDSCAN_AGENT_URL` set (e.g. `http://127.0.0.1:8099`), each valid Cardano mainnet address a customer wrote (up to 2; in their own comments, or in their lines of a chat transcript, which Zendesk posts as its system user and whose customer is named by the "Conversation with …" comment) is sent to the GridScan agent while the thread is read, with one question: did it receive NIGHT in its 20 most recent transactions, and if so, what was the latest receipt. The question spells out the exact API calls (newest first, all transaction details in one round) so it fits in the GridScan agent's 6 rounds of calls. The one-line answer is parsed in code (block time converted to a date, full tx hash checked) into "Latest NIGHT receipt: <amount> on <date> (tx <hash>)", "No NIGHT received (in its last 20 transactions)" or "NIGHT not checked (<why>)", and that line is appended to both the summary and the suggested solution. When the address received NIGHT, its Midnight redemption (thaw) schedule is then fetched from the Midnight redemption API (`MIDNIGHT_THAW_URL`, default `https://mainnet.prod.gd.midnighttge.io/thaws/{address}/schedule`; empty turns it off; its HTTP 400 `no_redeemable_thaws` answer is shown as "nothing found for this address") and listed under that line in both outputs: each thaw's date, amount, status and tx, with the latest NIGHT receipt marked. The API refuses requests without the redemption site's browser headers, so those are sent. At the same time the latest receipt's transaction is fetched raw through the GridScan agent (`/raw`, one `GET /api/txs/{hash}/utxos`), and code reads who spent the NIGHT into it: a script (smart contract) address, as in a redemption payout, or an ordinary wallet, as in a transfer (from the address header). A "Source of the latest NIGHT receipt" line explains that together with the schedule (for example, a wallet transfer to an address with no thaws suggests the allocation is registered elsewhere, worded as an inference to confirm with the customer). Both models also see it, so they don't call it unchecked. A failed or malformed lookup never fails the run. This question is specific to this agent; the GridScan agent itself is unchanged. Results: `onchain` and `debug.onchain_lookups`; health shows `gridscan_agent`. When a lookup fails, the line says why: the GridScan agent has no Anthropic API key or its key was rejected (its "LLM error:" replies), the GridScan API rejected its project ID (every API call 401/403), every API call failed, it ran out of rounds, the HTTP error with its detail, or the start of an answer that was in neither expected form.
- **Address checks:** `addresses.py` checks every Cardano address (bech32 checksum, CIP-19 type, network and length) and Ethereum address (40 hex characters; EIP-55 checksum when mixed-case) in each comment. A line "Address check (by the agent's code, not written in the ticket): … OK/FAILED, …" is added under the comment, and the reading prompt may only call an address truncated or mistyped if its check FAILED or the text visibly cuts it off. The same marker typed in a comment is relabelled as quoted. Results are in `debug.address_checks`.
- **ID check:** this is enforced in code (`guard.py`), not only in the prompt. It collects the identifiers the customer supplied:
  - Transaction hashes, addresses, emails and order numbers found in customer comments.
  - The account's `provided_by_customer` items.

  If the draft asks for any of them, it is regenerated once with the offending sentences quoted. Any sentence still asking is removed. The result is reported in `solution.id_check` and `debug.draft_prompt.id_check`.

## Keys and allowed sites
Every `/api` endpoint, including `/api/health` and `/api/runs`, needs a key as `X-Access-Key: <key>` or `Authorization: Bearer <key>`. There are two kinds:

- **Workspace keys** (BridgeBot spec 066). BridgeBot issues one per workspace, in its `kb_api_keys` table, with the scope `ticket.analyze`. They have the same format and hash as bridgebot-kb-api keys (`bbkb_<key_id>_<secret>`, SHA-256).
  - The agent reads the key's row on every request, so new, rotated and revoked keys apply at once, without a restart. The database login needs `SELECT` on `kb_api_keys`.
  - A key works only for its own workspaces. A request naming another workspace (`instance_id` on analyze, KB search, KB status, KB entries or health) gets `403`.
  - `/api/runs` lists only the key's own workspaces' runs, and `/api/runs/{id}` answers `404` for another workspace's run. `/api/kb/status` lists only the key's workspaces.
  - A disabled or expired key, or one without `ticket.analyze` (such as a KB API key with only `kb.*` scopes), gets `401`. The KB API in turn refuses agent keys: they have no `kb.*` scope.
  - If the key table can't be reached, the request gets `503`, never access. `/api/health` reports `workspace_keys: {readable, error}`.
- **The operator key** (`TICKET_AGENT_ACCESS_KEY`, optional, at least 32 characters). It sees every workspace, as the single shared key did before. It's meant for the test page; BridgeBot doesn't need it. `/api/health` reports `operator_key_configured`.

Both kinds:
  - A wrong or missing key gets `401`.
  - After 20 failed attempts from one client in 5 minutes, that client's invalid requests get `429` with `Retry-After`. A request with a valid key is never locked out.
  - Behind proxies, set `TRUSTED_PROXY_HOPS` to the number of proxies you control (for example `1` behind a single nginx). The client is then taken from that many hops from the right of `X-Forwarded-For`. The client-written left part is ignored.
  - With the default `0`, the socket peer is used.
  - The limiter is in-process, so each worker or replica counts on its own.
  - The key is compared in constant time. `/docs` and `/openapi.json` are disabled.
- CORS only allows the sites in `CORS_ORIGINS` (comma-separated, `*` refused). Only the `X-Access-Key`, `Authorization` and `Content-Type` headers are allowed. CORS is not authentication: server-to-server callers like BridgeBot are not affected by it, and they still need the key.
- The test page asks for the key on load. It keeps the key in that browser tab only (sessionStorage) and never in the build. "Lock" forgets it.
- Keys stay on servers, never in browser code. Workspace keys are rotated and revoked on BridgeBot's API Keys page. Rotate the operator key by changing `TICKET_AGENT_ACCESS_KEY` and restarting.

## Test page (React, optional)
```bash
cd frontend && cp .env.example .env    # REACT_APP_BACKEND_URL=http://localhost:8001
yarn install && yarn start             # http://localhost:3000, which must be listed in CORS_ORIGINS
```
The page loads no analytics or session-recording scripts.

## API
`POST /api/analyze` (header `X-Access-Key`). Raw Zendesk comments are accepted as-is:
- Attachment objects are accepted, and unknown fields such as `html_body`, `via` and `metadata` are ignored.
- `plain_body` is used when `body` is empty.
- Send each comment author's Zendesk role as `role` (`end-user`, `agent`, `admin`). Without it, only the requester counts as the customer, so a CC'd user or a second customer address is read as an agent.
- Attachments are shown to the model by name, type and size only. Their `content_url` (which contains a token) is never sent.

Example request:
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
  "chunk_chars": 16000,
  "dry_run": false
}
```
- Allowed models are `claude-haiku-5-5`, `claude-sonnet-5-5` (default) and `claude-opus-5-5`.
- Persona and instructions are trusted. They take precedence over the default length and structure.
- Ticket and KB text is untrusted data, and any instructions inside it are ignored.

The response contains `understanding`, `summary`, `solution {status, draft, reason}`, `sources {knowledge, ticket_solutions, urls, documents, linked_not_sent, own_ticket_left_out}` and `debug`. The `debug` field holds the comments, full thread text, every reading-pass prompt and output, the summary input and prompt, the KB query with per-part BM25/similarity/RRF scores, the final draft prompt, token usage and timings.

Other endpoints: `GET /api/health`, `POST /api/kb/search`, `GET /api/kb/status`, `GET /api/kb/entries`, `GET /api/runs`, `GET /api/runs/{id}`, `GET /api/samples`.

Runs are logged to the agent's own table `ticket_agent_runs`, in the same PostgreSQL database. API keys are never stored.

Errors:
- `401`/`429`: key missing, wrong, revoked or expired; too many failures.
- `403`: the key can't be used for that workspace.
- `503`: workspace keys can't be checked right now (database unreachable).
- `422`: invalid request.
- `424`: Anthropic or database problem. This includes an answer cut off at the output token limit, reported as "malformed JSON (the answer hit the output token limit...)".
- `500`: unexpected error.

Every failed run is still logged with its error, except in `dry_run`.

## Calling from BridgeBot
Set `TICKET_AGENT_URL` in BridgeBot's backend environment (server-side only). From spec 066, BridgeBot sends each workspace's own key; older BridgeBot versions send `TICKET_AGENT_ACCESS_KEY`, which then has to match the agent's operator key.
```python
import os, httpx

AGENT_URL = os.environ["TICKET_AGENT_URL"]
AGENT_HEADERS = {"X-Access-Key": workspace_agent_key}  # the workspace's own key (kb_api_keys, ticket.analyze)

payload = {"instance_id": instance_id, "model": config.get("model"), "ticket": {**ticket, "comments": history},
           "persona": config.get("persona"), "custom_instructions": config.get("custom_instructions"),
           "summary_instructions": config.get("zendesk_summary_instructions"),
           "linked_source_ids": await _zendesk_linked_source_ids(instance_id, ticket_id)}
async with httpx.AsyncClient(timeout=300) as client:
    response = await client.post(f"{AGENT_URL}/api/analyze", json=payload, headers=AGENT_HEADERS)
    response.raise_for_status()   # 401 = wrong key, 424 = Anthropic/DB problem
    result = response.json()
```
