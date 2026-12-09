# PRD: BridgeBot Ticket Analysis Agent

## Original problem
Read /app/memory/product/requirements.md and build it. The requirements describe a standalone, modular agent (similar to gridscan-api-agent) that BridgeBot or another app calls. It reads the full ticket into one account, then produces both a summary and a KB-backed suggested solution, or "Needs agent review". It reuses BridgeBot's 4-group KB retrieval and exposes debug data. There is no authentication.

## User choices (2026-12-01)
- **Database:** local Postgres with pgvector for the preview, with BM25 falling back to full-text search. The user's own ParadeDB is supported by setting `DATABASE_URL`.
- **Anthropic key:** the user's own, via `ANTHROPIC_API_KEY` or `api_key` per request.
- **Request inputs:**
  - `linked_source_ids` comes from the caller.
  - Tickets use BridgeBot's shape.
  - Models are haiku, sonnet or opus 5.5 (Sonnet is the default).
- **Packaging:** gridscan-style, as a pip module with a CLI.

## Architecture
- `/app/backend/ticket_agent/` is a pip-installable package (`pyproject.toml` lives in `/app/backend`). It contains:
  - `config`
  - `kb` (a port of BridgeBot retrieval)
  - `thread` (ordering and chunking)
  - `prompts`
  - `llm` (official anthropic SDK, single-shot)
  - `agent` (the pipeline)
  - `store` (`ticket_agent_runs` table in Postgres)
  - `api` (FastAPI app, `/api/*`)
  - `cli` (asks for the DB string and key)
  - `seed` and `samples`
- `/app/backend/server.py` just creates the package's app.
- The React test UI has three pages:
  - Operator: input, settings, summary, solution, ticket account with ref badges, sources, and debug tabs.
  - KB explorer.
  - Run history.
- Local DB: `/app/scripts/local_pg.sh` installs Postgres 15 and builds pgvector 0.8.0. Data lives in `/app/pgdata`, and the script must be re-run after a pod restart.

## Implemented (2026-12-01)
- **Reading the thread:**
  - Comments are read in chronological order and get `[c<id>]` refs.
  - Long threads are read in chunks, and the account is carried forward between them.
  - The structured account covers resolved / current / unverified items, provided_by_customer, corrections, conflicts, key_facts and kb_search_query.
- **Shared account:** the summary and the solution are both written from that same account.
- **Needs agent review:** the agent stops without asking questions when there is no open issue, no KB match, or the model can't support a fix.
- **BridgeBot retrieval:**
  - 4 groups with their budgets, plus hybrid BM25/vector search with RRF and the priority boost.
  - Linked-entry boost, extra slots and exclusions.
  - Past ticket solutions are sent as paired description and solution.
  - The ticket being analysed never gets its own saved solution as evidence (matched by its Zendesk URL or `zendesk-ticket-<id>` tag); left-out entries are listed in `sources.own_ticket_left_out`.
- **Debug output:** prompts, summary input, KB query with per-part scores, full history, tokens and timings.
- Runs are logged without storing API keys. The offline pipeline test is `backend/tests/test_pipeline_offline.py`.

## Round 2 (2026-12-01)
- **Optional Docker:** `backend/Dockerfile` (bakes in the embedding model, `FASTEMBED_CACHE`), `/app/docker-compose.yml` (agent, plus an optional ParadeDB under `--profile local-db`) and `.dockerignore`. The agent still runs without Docker.
- **Test mode:** `dry_run` runs the full analysis but writes nothing to the database, including on errors. The UI has a "Test mode" switch.
- **Warnings:** codes bm25_fallback, vector_unavailable/loading, partial_embeddings, empty_kb, sample_data and no_env_api_key. They appear in analyze, kb/search and health, and in UI banners.
- **Provenance:** for each Anthropic call, the model and request ID the API returned, plus the database host and name.
- **Summary highlights (added in code):** the full text of each Tech Note the suggested solution relied on (the draft model names them in `tech_notes_used`; code checks each against the Tech Notes it was sent). When the solution is "Needs agent review", only Tech Notes the draft model is highly confident match the ticket's issue (`tech_notes_matching`) are shown, usually none; a Tech Note is never shown just because it ranked well in search. On claim, redemption or NIGHT tickets (`needs_destination_address` from the understanding pass), when the customer gave no valid Cardano mainnet address, the summary starts with a highlighted "⚠ Destination address needed" line asking the agent to request it, quoting any address that failed the check. When the request's `spam` (sent by BridgeBot: `{"state": "suspected" | "spam", "reason"}`) flags the ticket, the summary opens with a double-highlighted "⚠⚠ SUSPECTED SPAM ⚠⚠" or "⚠⚠ MARKED AS SPAM ⚠⚠" banner with the reason, followed only by a one-line description of the message (a short spam prompt; the first line is kept, without formatting). No Tech Notes, destination-address request or GridScan lookups for flagged tickets; the suggested solution still runs. The result carries `tech_notes`, `destination_address` and `spam`.
- **On-chain checks (optional):** with `GRIDSCAN_AGENT_URL` set (e.g. `http://127.0.0.1:8099`), each valid Cardano mainnet address a customer wrote (up to 2; in their own comments, or in their lines of a chat transcript, which Zendesk posts as its system user and whose customer is named by the "Conversation with …" comment) is sent to the GridScan agent while the thread is read, with one question: did it receive NIGHT in its 20 most recent transactions, and if so, what was the latest receipt. The question spells out the exact API calls (newest first, all transaction details in one round) so it fits in the GridScan agent's 6 rounds of calls. The one-line answer is parsed in code (block time converted to a date, full tx hash checked) into "Latest NIGHT receipt: <amount> on <date> (tx <hash>)", "No NIGHT received (in its last 20 transactions)" or "NIGHT not checked (<why>)", and that line is appended to both the summary and the suggested solution. When the address received NIGHT, its Midnight redemption (thaw) schedule is then fetched from the Midnight redemption API (`MIDNIGHT_THAW_URL`, default `https://mainnet.prod.gd.midnighttge.io/thaws/{address}/schedule`; empty turns it off; its HTTP 400 `no_redeemable_thaws` answer is shown as "nothing found for this address") and listed under that line in both outputs: each thaw's date, amount, status and tx, with the latest NIGHT receipt marked. The API refuses requests without the redemption site's browser headers, so those are sent. At the same time the latest receipt's transaction is fetched raw through the GridScan agent (`/raw`, one `GET /api/txs/{hash}/utxos`), and code reads who spent the NIGHT into it: a script (smart contract) address, as in a redemption payout, or an ordinary wallet, as in a transfer (from the address header). A "Source of the latest NIGHT receipt" line explains that together with the schedule (for example, a wallet transfer to an address with no thaws suggests the allocation is registered elsewhere, worded as an inference to confirm with the customer). Both models also see it, so they don't call it unchecked. A failed or malformed lookup never fails the run. This question is specific to this agent; the GridScan agent itself is unchanged. Results: `onchain` and `debug.onchain_lookups`; health shows `gridscan_agent`.
- **Address checks:** `addresses.py` checks every Cardano address (bech32 checksum, CIP-19 type, network and length) and Ethereum address (40 hex characters; EIP-55 checksum when mixed-case) in each comment. A line "Address check (by the agent's code, not written in the ticket): … OK/FAILED, …" is added under the comment, and the reading prompt may only call an address truncated or mistyped if its check FAILED or the text visibly cuts it off. The same marker typed in a comment is relabelled as quoted. Results are in `debug.address_checks`.
- **ID check:** `guard.py` is a code check that finds identifiers the customer supplied. If the draft asks for one, it is redrafted once with feedback, and any sentence still asking is removed. The result is reported in `solution.id_check`.
- The database connection retries lazily if Postgres was down at startup. The CLI shows a clear error when there is no TTY or DATABASE_URL.

## Backlog
- P0: The user adds `ANTHROPIC_API_KEY` and validates real LLM output on the NIGHT/ADA sample.
- P1: Connect the user's ParadeDB via `DATABASE_URL`, and add a BridgeBot client snippet to discord-pro.
- P1: API auth (shared secret) when needed.
- P2: Delete-runs endpoint, run comparison view, effort parameter, an evaluation set of tricky tickets.

## Round 3 (2026-12-01): fixes from the user's VM review + access key decision
- **Raw Zendesk payloads:** Zendesk comments are accepted as-is (attachment objects, extra fields, `plain_body`, null description). Attachments are shown to the model by name, type and size only; the token-bearing `content_url` is never sent.
- **Test page:** the Emergent script and the PostHog recorder are removed from `index.html`.
- **Repo hygiene:** `pgdata/` is untracked and gitignored. `.env.example` files were added for backend and frontend.
- **Truncated or malformed Claude JSON:** returns a 424 with a clear message, and the run is saved. Any unexpected error is also logged as a run.
- **Guard:** handles "please confirm <value> is correct" and checks each clause separately. A plain "<value> is correct." statement is not flagged.
- **CLI:** loads `backend/.env`. `python-dotenv` is added to `pyproject.toml`.
- **Search health:**
  - Real vector status: pgvector version, a distance probe and query-time errors, reported as `vector_failed` / `pgvector_old`.
  - pgvector <0.8 skips `iterative_scan`.
  - The ParadeDB syntax is probed (paradedb.* / pdb.*), with a `bm25_failed` warning if none works.
- **Access key (user decision):**
  - Every /api endpoint needs `X-Access-Key` or Bearer.
  - Failed attempts are rate-limited using trusted proxy hops; the valid key is never locked out.
  - `/docs` is disabled.
  - CORS only allows `CORS_ORIGINS`, and `*` is refused.
  - The test page has an access gate (sessionStorage) and a Lock button.
  - The CLI asks for or generates the key and asks for the allowed origins.
  - Documented in the README and the BridgeBot example.
- Tests: 51 passing (`backend/tests`, conftest cleans up runs).
