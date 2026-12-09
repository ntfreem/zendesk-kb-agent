# Build and run

This guide sets up the Ticket Analysis Agent on one machine, checks that it can reach the Knowledge Base, and runs a ticket through it. To connect it to BridgeBot afterwards, see [bridgebot-integration.md](bridgebot-integration.md).

## 1. What you need

- Python 3.10 or later.
- A PostgreSQL database holding BridgeBot's KB tables, `knowledge_sources_index` and `knowledge_chunks`. Normally this is BridgeBot's own ParadeDB, the database in BridgeBot's `PARADEDB_URL`.
  - ParadeDB provides `pg_search`, which BM25 search needs, and pgvector.
  - Plain Postgres with pgvector also works for local testing. The agent then falls back to full-text ranking and reports a `bm25_fallback` warning.
- An Anthropic API key. Set it on the agent, or let the caller send one with each request; BridgeBot sends one.
- For the optional test page: Node 18 or later and Yarn.

## 2. Install

```bash
git clone git@github.com:ntfreem/zendesk-kb-agent.git
cd zendesk-kb-agent/backend
python3 -m venv .venv
.venv/bin/pip install -e .            # the agent and its CLI
# or pin every version, including the test tools:
# .venv/bin/pip install -r requirements.txt && .venv/bin/pip install -e . --no-deps
```

The first time the agent starts, it downloads the `bge-small-en-v1.5` embedding model (about 65 MB) into `backend/.cache/fastembed`. Set `FASTEMBED_CACHE` to keep it somewhere else.

## 3. Configure `backend/.env`

```bash
cp .env.example .env
chmod 600 .env
```

Fill in the values. Both the `serve` command and `uvicorn server:app` read this file. Real environment variables take precedence over it.

On a machine that already runs BridgeBot, `scripts/connect_bridgebot.py` does this for you instead: it writes `backend/.env` with BridgeBot's `PARADEDB_URL`, its Anthropic key if it has one, a new access key and the test page origin, and puts `TICKET_AGENT_URL` and the same access key in BridgeBot's `backend/.env` (keeping a backup). Run `backend/.venv/bin/python scripts/connect_bridgebot.py` (add `--bridgebot <path>` if BridgeBot isn't in `~/discord-pro`, and `--force` to replace an existing `backend/.env`), then restart BridgeBot. It prints no secrets.

| Setting | Required | What it is |
| --- | --- | --- |
| `DATABASE_URL` | yes | `postgresql://user:password@host:port/database` for the database holding the KB tables. |
| `TICKET_AGENT_ACCESS_KEY` | yes | The shared secret every caller sends as `X-Access-Key`. It must be at least 32 characters. Generate one with `python3 -c 'import secrets; print(secrets.token_urlsafe(32))'`. |
| `CORS_ORIGINS` | yes | A comma-separated list of the browser sites allowed to call the agent, such as the test page `http://localhost:3001`. `*` is refused. BridgeBot calls server to server, so it doesn't need to be listed. |
| `ANTHROPIC_API_KEY` | no | Used when a request doesn't include `api_key`. Without it, every caller must send its own key. |
| `TICKET_AGENT_DEFAULT_MODEL` | no | The model used when a request doesn't name one: `claude-haiku-5-5`, `claude-sonnet-5-5` (the default) or `claude-opus-5-5`. |
| `KB_MIN_SIMILARITY` | no | The minimum similarity for a semantic match. The default is `0.52`, the same as BridgeBot. |
| `TRUSTED_PROXY_HOPS` | no | The number of reverse proxies in front of the agent, such as `1` behind nginx. The failed-key lockout uses it to find the real client address. The default is `0`. |
| `GRIDSCAN_AGENT_URL` | no | The address of the GridScan agent, such as `http://127.0.0.1:8099`, for NIGHT-receipt lookups on customers' Cardano addresses. Leave it empty to turn the lookups off. |
| `MIDNIGHT_THAW_URL` | no | The Midnight redemption API's thaw-schedule URL, with `{address}` in it. The default is `https://mainnet.prod.gd.midnighttge.io/thaws/{address}/schedule`. Set it empty to stop fetching redemption schedules. |
| `OPERATOR_URL` | no | This agent's operator page, e.g. `http://localhost:3001`. When set, every saved run's summary ends with "Replay this analysis: <OPERATOR_URL>/?run=<run id>", which opens the run's ticket and result on the operator page; press Run there to analyse it again. Not added to dry runs. A localhost URL only works on the machine running the frontend. |
| `FASTEMBED_CACHE` | no | Where the embedding model is stored. |

### Database permissions

The agent reads the KB and writes only to its own run log. If you'd rather not give it BridgeBot's admin login, create a role for it:

```sql
CREATE ROLE ticket_agent LOGIN PASSWORD '...';
GRANT CONNECT ON DATABASE <kb database> TO ticket_agent;
GRANT USAGE ON SCHEMA public TO ticket_agent;
GRANT SELECT ON knowledge_sources_index, knowledge_chunks TO ticket_agent;
-- The run log. Either let the agent create it on its first start:
GRANT CREATE ON SCHEMA public TO ticket_agent;
-- or create ticket_agent_runs yourself (see backend/ticket_agent/store.py)
-- and grant SELECT, INSERT on it.
```

## 4. Start it

```bash
cd backend
.venv/bin/python -m ticket_agent serve --host 127.0.0.1 --port 8001
```

- Use `--host 127.0.0.1` when BridgeBot runs on the same machine. Use `0.0.0.0` only if another machine has to reach the agent, and then put TLS in front of it (see the integration guide).
- When run in a terminal, `serve` prompts for any required setting that is missing. If you leave the access key empty, it generates one and prints it once.
- Without a terminal (systemd, Docker, nohup), `serve` refuses to start when the access key is missing or shorter than 32 characters, or when `CORS_ORIGINS` is empty or `*`.
- An equivalent entry point is `.venv/bin/uvicorn server:app --host 127.0.0.1 --port 8001`, run from `backend/`.

### Keep it running (systemd)

`~/.config/systemd/user/ticket-agent.service`:

```ini
[Unit]
Description=Ticket Analysis Agent
After=network-online.target

[Service]
WorkingDirectory=%h/zendesk-kb-agent/backend
ExecStart=%h/zendesk-kb-agent/backend/.venv/bin/python -m ticket_agent serve --host 127.0.0.1 --port 8001
Restart=on-failure

[Install]
WantedBy=default.target
```

```bash
systemctl --user daemon-reload
systemctl --user enable --now ticket-agent
journalctl --user -u ticket-agent -f      # logs
loginctl enable-linger "$USER"            # keep it running when you're logged out
```

Without systemd:

```bash
nohup .venv/bin/python -m ticket_agent serve --host 127.0.0.1 --port 8001 \
  >> ~/.local/state/zendesk-kb-agent/agent.log 2>&1 &
```

Create `~/.local/state/zendesk-kb-agent/` first.

## 5. Check it

```bash
KEY=$(grep '^TICKET_AGENT_ACCESS_KEY=' backend/.env | cut -d= -f2-)
curl -s -H "X-Access-Key: $KEY" http://127.0.0.1:8001/api/health | python3 -m json.tool
```

A healthy agent shows the following:

- `"ok": true` and `"database": {"connected": true, ...}`.
- `"bm25_mode": "paradedb"`. `fulltext` means BM25 isn't available, and `unavailable` means keyword search is off.
- `"vector_search": true` and an embedder status of `ready`. `not_loaded` means the model hasn't loaded yet, which is normal just after a start, and `failed` means it couldn't load.
- `warnings` explain anything degraded. The full list of codes is in [`backend/ticket_agent/README.md`](../backend/ticket_agent/README.md).

Check one workspace's KB by passing its BridgeBot instance ID. Add `?instance_id=<id>` to `/api/health` to get warnings for that workspace, such as `empty_kb`. Or count its entries per group:

```bash
curl -s -H "X-Access-Key: $KEY" "http://127.0.0.1:8001/api/kb/status?instance_id=<workspace id>" | python3 -m json.tool
```

`/api/kb/status` also returns `instances`: up to 50 workspace IDs that have KB entries.

## 6. Run a ticket against the KB

**From the command line.** Write a request file, then run it:

```json
{
  "instance_id": "<workspace id>",
  "ticket": {
    "id": 123, "subject": "Transfer not received", "status": "open", "requester_id": 9001,
    "comments": [
      {"id": 1, "author_id": 9001, "role": "end-user", "public": true,
       "created_at": "2026-12-01T10:00:00Z", "body": "My redemption worked but the transfer never arrived. Tx: ..."},
      {"id": 2, "author_id": 42, "role": "agent", "public": true,
       "created_at": "2026-12-01T11:00:00Z", "body": "Thanks, checking now."}
    ]
  }
}
```

```bash
.venv/bin/python -m ticket_agent analyze request.json [--model claude-opus-5-5]
```

It prints the summary, the suggested solution and the sources it considered. A run started this way is saved to `ticket_agent_runs`. Add `"dry_run": true` to the file to save nothing.

**Over HTTP**, the way BridgeBot calls it:

```bash
curl -s -X POST http://127.0.0.1:8001/api/analyze \
  -H "X-Access-Key: $KEY" -H "Content-Type: application/json" \
  -d @request.json | python3 -m json.tool
```

**From the test page.** See the next section. It can also load built-in sample tickets.

You can also send a single customer message instead of a ticket: `{"instance_id": "...", "query": "..."}`.

## 7. The test page (optional)

```bash
cd frontend
cp .env.example .env        # set REACT_APP_BACKEND_URL and the instance ID
yarn install
yarn start                  # http://localhost:3001
```

- The page's address must be listed in the agent's `CORS_ORIGINS`.
- The page asks for the access key when it opens and keeps it only in that browser tab. "Lock" forgets it.
- Set `REACT_APP_DEFAULT_INSTANCE_ID` to the workspace you test most, so the instance ID field starts with it.
- The Operator view runs a ticket or query and shows the summary, the solution, the sources and every debug detail. Turn on **Test mode** to save nothing.
- For a static build, run `yarn build`. `REACT_APP_*` values are fixed at build time, and no secrets go into the build.

## 8. Docker (optional)

```bash
DATABASE_URL=postgresql://user:pass@host:5432/db ANTHROPIC_API_KEY=sk-ant-... \
TICKET_AGENT_ACCESS_KEY=$(python3 -c 'import secrets; print(secrets.token_urlsafe(32))') \
CORS_ORIGINS=http://localhost:3001 docker compose up --build
```

The image includes the embedding model. For a throwaway ParadeDB with sample data, run `docker compose --profile local-db up --build`, then `docker compose exec agent python -m ticket_agent seed-demo`.

Inside a container, `127.0.0.1` means the container itself. If ParadeDB runs on the host, use the host's address in `DATABASE_URL`.

## 9. Tests

```bash
cd backend
# Unit tests. No database, no network, no Claude calls:
.venv/bin/pytest --noconftest -n 0 tests/test_guard_unit.py tests/test_addresses.py \
  tests/test_onchain.py tests/test_solution_pairing_unit.py
# Full suite. Needs DATABASE_URL in backend/.env and a running agent.
# test_pipeline_offline.py uses a fake Claude but the real database, with the demo KB from seed-demo.
REACT_APP_BACKEND_URL=http://127.0.0.1:8001 .venv/bin/pytest
```

- The full suite deletes the runs it created when it finishes.
- `pytest.ini` runs two workers through pytest-xdist. To run serially, use `-n 0`.

## 10. Update

```bash
git pull
backend/.venv/bin/pip install -e backend
```

Then restart the agent, for example with `systemctl --user restart ticket-agent`. There's no separate migration step: the agent creates its run table if it is missing.
