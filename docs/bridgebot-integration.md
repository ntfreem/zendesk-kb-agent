# Connecting the agent to BridgeBot

When the two are connected, BridgeBot pulls a Zendesk ticket and its full comment history, sends it to this agent, and shows what comes back on the Zendesk page: the summary, plus a KB-backed suggested solution or "Needs agent review". BridgeBot's side is spec 027 in the [discord-pro](https://github.com/ican-group/discord-pro) repo (`specs/027-external-ticket-agent/`, `backend/ticket_agent_connection.py`).

```
 Zendesk ──(ticket + comments + author roles)──► BridgeBot backend ──POST /api/analyze──► Ticket Analysis Agent
                                                   │  X-Access-Key                               │
                                                   │                                             │ reads KB, logs run
                                                   ▼                                             ▼
                                    Zendesk page: summary, suggested        ParadeDB: knowledge_sources_index,
                                    solution, sources considered            knowledge_chunks, ticket_agent_runs
                                                   │
                                   "Add to KB" ────┘  saves the AI summary + reviewed solution as a
                                                       Past ticket solution, which later analyses can find
```

The agent never talks to Zendesk. BridgeBot fetches tickets and posts any notes, and the agent reads the same KB BridgeBot writes to.

**In BridgeBot's own deployment** (its spec 066), the agent is a service in BridgeBot's `docker-compose.yml`, with its own database login, and BridgeBot calls it with each workspace's own key. Each key works only for its own workspace. You don't need the steps below for that; they are for running the agent separately.

## 1. Point the agent at BridgeBot's Knowledge Base

BridgeBot keeps its KB in ParadeDB, at the database in `PARADEDB_URL` in BridgeBot's `backend/.env`. Set the agent's `DATABASE_URL` to that same database.

- Reusing BridgeBot's login works, but a read-only role is better. See *Database permissions* in [build-and-run.md](build-and-run.md#database-permissions).
- If the agent runs on the same machine as BridgeBot, use the same host and port BridgeBot uses, for example `localhost:5433`.

The agent searches by `instance_id`, which is the BridgeBot workspace ID. BridgeBot fills it in automatically for each ticket.

## 2. Start the agent

Follow [build-and-run.md](build-and-run.md) and keep the agent on the loopback address:

```bash
python3 -c 'import secrets; print(secrets.token_urlsafe(32))'     # optional operator key: TICKET_AGENT_ACCESS_KEY
backend/.venv/bin/python -m ticket_agent serve --host 127.0.0.1 --port 8001
```

Before going further, check that `/api/health` returns `"ok": true`, and that `/api/kb/status?instance_id=<workspace id>` shows entries for your workspace.

## 3. Tell BridgeBot where the agent is

In BridgeBot's `backend/.env`, on the server side only:

```bash
TICKET_AGENT_URL=http://127.0.0.1:8001
```

From spec 066, BridgeBot sends each workspace's own key, issued in `kb_api_keys` (scope `ticket.analyze`), so the agent's database login needs `SELECT` on that table. Older BridgeBot versions send `TICKET_AGENT_ACCESS_KEY` instead, which must then equal the agent's operator key.

Restart BridgeBot's backend. Workspaces can't enter the URL themselves; only the server operator sets it. Without `TICKET_AGENT_URL`, the option is hidden and every workspace uses BridgeBot's built-in analysis.

Never put the key in BridgeBot's frontend or in any `REACT_APP_*` variable.

## 4. Turn it on for a workspace

From spec 066, the agent is on for every workspace by default, and a superadmin can turn it off for one on Zendesk Settings. (Before that, spec 032 sent every workspace to the agent once `TICKET_AGENT_URL` was set.)

## 5. Use it

Open BridgeBot's **Zendesk** page, then find a ticket in the ticket list or by search.

- **Summary** (`POST /api/zendesk/tickets/{id}/summary`): the agent's summary of the whole thread, for a ticket in any status.
- **Draft** (`POST /api/zendesk/tickets/{id}/draft`): the agent's suggested solution, or exactly `Needs agent review`, along with the KB sources it considered in the usual four groups.
- The summary and the draft come from **one agent run**:
  - BridgeBot caches the result for 30 minutes per combination of ticket thread, settings, linked KB entries and API key.
  - A new comment, a changed setting or a newly linked KB entry starts a fresh run.
  - Two requests that arrive at the same time share one run.
- Each run is recorded in BridgeBot's `llm_usage` under the `zendesk` platform. It is also saved in the agent's own `ticket_agent_runs` table, which the agent's Run history page shows.

## What BridgeBot sends ("ingesting" a ticket)

For each ticket, BridgeBot:

1. Loads the ticket and its full comment history from Zendesk, with `include=users`, so it knows each author's Zendesk role.
2. Builds this request (`build_payload` in `ticket_agent_connection.py`):

```json
{
  "instance_id": "<workspace id>",
  "ticket": {
    "id": 123, "subject": "...", "status": "open", "requester_id": 9001, "description": "...",
    "comments": [{"id": 1, "author_id": 9001, "role": "end-user", "public": true,
                  "created_at": "...", "body": "...", "attachments": [...]}]
  },
  "model": "<the bot's model, if it's one the agent allows>",
  "api_key": "<the workspace's Anthropic key, else BridgeBot's server key>",
  "persona": "...", "bot_name": "...",
  "custom_instructions": "...", "summary_instructions": "<Zendesk summary instructions>",
  "linked_source_ids": ["<KB entries linked to this ticket in BridgeBot>"]
}
```

- The `role` field matters. Without it, only the requester counts as the customer, so a CC'd user would be read as an agent.
- The agent sees attachments only by name, type and size. It never receives their download URLs.
- The API key is used for that request only. Neither side stores it.
- BridgeBot waits up to 600 seconds for an answer, because a long thread is read in several model calls.

## Feeding solutions back into the KB

On BridgeBot's Zendesk page, **Add to KB** saves the reviewed AI summary together with the solution the support agent confirmed. The entry is saved as a *Past ticket solution* in the workspace's KB, and BridgeBot splits it into parts and indexes them.

On later tickets, the agent searches that group (priority 2) and sends the model each match as a pair: the ticket summary or description, and the reviewed solution. The model can then compare the earlier problem with the current one. The more tickets are saved this way, the more often the agent finds a supported fix instead of `Needs agent review`.

## Running a ticket against the KB without BridgeBot

Use any of these to test the KB, or to compare results, before switching a workspace over:

- **Test page, Operator view:** paste a ticket's JSON, or load a sample. Set the instance ID to the BridgeBot workspace ID and turn on Test mode. Test mode makes the same KB queries and Claude calls but saves nothing. Every prompt, every KB part with its BM25 and similarity scores, and the final draft prompt are in the debug tabs.
- **curl:** send the JSON above to `/api/analyze` with `"dry_run": true` (see [build-and-run.md](build-and-run.md#6-run-a-ticket-against-the-kb)).
- **KB only:** `POST /api/kb/search` with `{"instance_id": "...", "query": "..."}` shows what the KB returns for a query, without calling Claude.

## Running the agent on a different machine

- Set `TICKET_AGENT_URL` to an address BridgeBot can reach, and start the agent with `--host 0.0.0.0`, or on that machine's private address.
- Put TLS in front of the agent, for example nginx or Caddy, or keep both machines on a private network or a WireGuard tunnel. Keys travel in a header, so it must not cross the internet in plain HTTP.
- Behind a reverse proxy, set `TRUSTED_PROXY_HOPS=1`, so the failed-key lockout counts the real client address and not the proxy's.
- The agent also needs to reach ParadeDB from its own machine.

## Troubleshooting

BridgeBot shows agent problems as a 502 with a readable message. It never silently switches to the built-in analysis.

| What you see | Cause and fix |
| --- | --- |
| No **Zendesk Ticket Analysis** card in Bot Settings | `TICKET_AGENT_URL` isn't set in BridgeBot's environment, or the backend wasn't restarted after you set it. |
| "Ticket Analysis Agent isn't reachable" | The agent isn't running, or it is on a different host or port. Check with `curl http://127.0.0.1:8001/api/health`: without a key, a running agent answers 401. |
| "rejected BridgeBot's access key" | The workspace's key was revoked or can't be read (check `workspace_keys` in the agent's `/api/health`: its login needs `SELECT` on `kb_api_keys`), or the failed-key lockout (20 failures in 5 minutes) is active. With an older BridgeBot, `TICKET_AGENT_ACCESS_KEY` must equal the agent's operator key. |
| "didn't answer within 600 seconds" | A very long thread or a slow model. Check the agent's log and the run in Run history. |
| "error 424: …" | The agent couldn't reach Anthropic or the database. The message says which. Check the agent's `/api/health`. |
| Every ticket returns `Needs agent review` | The KB has nothing for that workspace, or the wrong one. Run `/api/health?instance_id=<id>` to see warnings such as `empty_kb`, and check `/api/kb/status` for that workspace. Then check the draft's `reason`, and the KB scores in the debug output on the test page. |
| Warning `bm25_fallback` or `bm25_failed` | The database has no working ParadeDB `pg_search` BM25 index, so keyword search is weaker. Point `DATABASE_URL` at BridgeBot's ParadeDB. |
| Warning `partial_embeddings` | Some KB parts don't have embeddings yet. BridgeBot fills them in when its backend starts. |

To roll back, switch the workspace to **Built-in** in Bot Settings. Or remove `TICKET_AGENT_URL` from BridgeBot's `.env` and restart its backend, which moves every workspace back to the built-in analysis.
