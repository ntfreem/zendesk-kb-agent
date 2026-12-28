# Ticket Analysis Agent (zendesk-kb-agent)

A standalone service that reads a whole support ticket and returns two things written from the same reading:

1. **A summary**: what happened and where the ticket stands now.
2. **A suggested solution** from the Knowledge Base for the issue that is still open. If the KB doesn't support a fix, it returns exactly `Needs agent review` and stops. It never makes up follow-up questions.

[BridgeBot](https://github.com/ican-group/discord-pro) calls it for Zendesk tickets. Any other app that can send a ticket as JSON over HTTP can use it too.

## Why it exists

BridgeBot's built-in Zendesk analysis writes the summary and the draft in two separate calls. The draft sees only the subject, the description and the customer's latest update, and long threads lose their middle. That loses the facts that change the answer:

- a correction an agent made halfway through;
- a transaction ID the customer already gave;
- a problem that was solved, followed by a different one that wasn't.

This agent reads the thread once, oldest comment first, and keeps one structured account of it. Long threads are read in chunks, with the account carried from chunk to chunk. Both outputs are written from that account.

## What it does with a ticket

```
ticket + comments ──► read in order (chunked if long) ──► one account of the ticket
                                                            │
                         ┌──────────────────────────────────┴──────────────────┐
                         ▼                                                     ▼
                      summary                          KB search for the current open issue
                                                                               │
                                                 suggested solution, or "Needs agent review"
```

- **Reading the thread.**
  - Every comment is labelled `[c<id>]` with its author's role: customer, agent or internal note.
  - The account records resolved issues, the current issue, what is unverified, key facts, what the customer has already supplied, later corrections and unresolved conflicts.
  - Every item cites the comments it came from.
- **Searching the KB.** It uses the same retrieval as BridgeBot, over the same ParadeDB tables (`knowledge_sources_index`, `knowledge_chunks`):
  - BM25 plus bge-small-en-v1.5 embeddings, combined with reciprocal rank fusion.
  - Four source groups in priority order: FAQs and Tech Notes, Past ticket solutions, Web pages, Documents.
  - KB entries linked to the ticket get a boost.
- **Checks done in code, not just in the prompt:**
  - The draft is never allowed to ask for an ID the customer already gave (`guard.py`).
  - Cardano and Ethereum addresses are validated (`addresses.py`).
  - Optionally, customer Cardano addresses are looked up through the GridScan agent (`onchain.py`). The NIGHT check uses its direct, read-only tool calls (the address's 20 newest transactions and each one's UTxOs) and reads them in code: no model is involved.
- **Debug output.** Every response includes the prompts, the KB query with per-part scores, token usage and timings. You can see exactly why it answered the way it did.
- **Run log.** Runs are saved to its own `ticket_agent_runs` table in the same database, unless you use test mode (`dry_run`). API keys are never stored. The agent never writes to Zendesk, and it only writes to the KB when you run `seed-demo`, which loads sample entries into a `demo` workspace.

## What's in this repo

| Path | What it is |
| --- | --- |
| `backend/ticket_agent/` | The agent as a pip-installable Python package. It has an HTTP API (FastAPI) and a CLI (`python -m ticket_agent serve \| analyze \| seed-demo`). |
| `backend/ticket_agent/README.md` | Reference for the package: request and response fields, warning codes, the access key, and the error codes. |
| `backend/server.py` | A thin `uvicorn server:app` entry point around the same app. |
| `backend/tests/` | Tests: offline pipeline, ID guard, addresses, on-chain parsing, and the API. |
| `backend/Dockerfile`, `docker-compose.yml` | Optional container setup. The agent runs fine without Docker. |
| `frontend/` | An optional React test page with three views: Operator (run a ticket or query against the KB and see the debug output), Knowledge Base (browse and search entries) and Run history. |
| `memory/` | The product requirements and decision log the agent was built from. |
| `mobile/` | An unused Expo starter. It isn't part of the agent. |

## Main modules

| Module | Job |
| --- | --- |
| `agent.py` | The pipeline: read the thread, build the account, write the summary, search the KB, write the draft, run the guard. |
| `thread.py` | Puts comments in order, labels their roles and splits long threads into chunks. |
| `kb.py` | BridgeBot's KB retrieval, ported: BM25 and vector search, RRF, groups and linked entries. |
| `prompts.py` | The reading, summary and draft prompts. |
| `llm.py` | Claude calls through the official `anthropic` SDK. |
| `guard.py` | Stops the draft asking for IDs the customer already supplied. |
| `addresses.py`, `onchain.py` | Address checks and the optional GridScan NIGHT-receipt lookup. |
| `api.py`, `auth.py` | HTTP API, access key, rate limit on failed attempts, and CORS. |
| `store.py` | The `ticket_agent_runs` log table. |

## Requirements

- Python 3.10 or later.
- PostgreSQL holding BridgeBot's KB tables. Use ParadeDB for BM25 (`pg_search`) and pgvector. Plain Postgres with pgvector works for local testing; it falls back to full-text ranking.
- An Anthropic API key, either on the server or sent with each request.
- Optional: Node 18 or later and Yarn for the test page, and Docker.

## Documentation

- **Build and run:** [`docs/build-and-run.md`](docs/build-and-run.md)
- **Connect it to BridgeBot** (Zendesk tickets in, summary and solution out): [`docs/bridgebot-integration.md`](docs/bridgebot-integration.md)
- **API and behaviour reference:** [`backend/ticket_agent/README.md`](backend/ticket_agent/README.md)
