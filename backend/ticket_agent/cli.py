"""Command line: asks for the database connection string and Anthropic key when they aren't set.

python -m ticket_agent serve [--port 8001]      run the HTTP API (asks for the access key and allowed sites)
python -m ticket_agent analyze ticket.json       analyze one ticket JSON (AnalyzeRequest shape)
python -m ticket_agent seed-demo                 load the sample KB into instance "demo"
"""
import argparse
import asyncio
import getpass
import json
import os
import sys


def _ask(name: str, prompt: str, secret: bool) -> None:
    if not os.environ.get(name) and sys.stdin.isatty():
        value = (getpass.getpass if secret else input)(prompt).strip()
        if value:
            os.environ[name] = value


def _load_env_files() -> None:
    """Same .env the uvicorn entry point reads (backend/.env), then ./.env; real env vars win."""
    from pathlib import Path
    from dotenv import load_dotenv
    for path in (Path(__file__).resolve().parent.parent / ".env", Path.cwd() / ".env"):
        if path.is_file():
            load_dotenv(path, override=False)


def main() -> None:
    parser = argparse.ArgumentParser(prog="ticket_agent")
    sub = parser.add_subparsers(dest="cmd", required=True)
    serve = sub.add_parser("serve")
    serve.add_argument("--host", default="0.0.0.0")
    serve.add_argument("--port", type=int, default=8001)
    analyze = sub.add_parser("analyze")
    analyze.add_argument("file")
    analyze.add_argument("--model")
    sub.add_parser("seed-demo")
    args = parser.parse_args()
    _load_env_files()

    _ask("DATABASE_URL", "PostgreSQL connection string (ParadeDB/pgvector): ", secret=True)
    if not os.environ.get("DATABASE_URL"):
        sys.exit("DATABASE_URL is not set. Export it or run interactively to be asked for it.")
    if args.cmd != "seed-demo":
        _ask("ANTHROPIC_API_KEY", "Anthropic API key (leave empty if callers pass api_key): ", secret=True)

    if args.cmd == "serve":
        import secrets
        import uvicorn
        from .api import create_app
        from .auth import parse_origins, validate_access_key
        # BridgeBot calls with each workspace's own key (kb_api_keys); the operator key is for the test page.
        _ask("TICKET_AGENT_ACCESS_KEY", "Operator key for the test page (X-Access-Key; empty = generate one, "
             "'-' = none, workspace keys only): ", secret=True)
        if os.environ.get("TICKET_AGENT_ACCESS_KEY") == "-":
            os.environ["TICKET_AGENT_ACCESS_KEY"] = ""
        elif not os.environ.get("TICKET_AGENT_ACCESS_KEY") and sys.stdin.isatty():
            os.environ["TICKET_AGENT_ACCESS_KEY"] = secrets.token_urlsafe(32)
            print("Generated operator key (shown once, for the test page operators):\n  "
                  + os.environ["TICKET_AGENT_ACCESS_KEY"])
        _ask("CORS_ORIGINS", "Sites allowed to call the agent, comma-separated "
             "(e.g. https://bridgebot.example.com,http://localhost:3000): ", secret=False)
        try:
            validate_access_key(os.environ.get("TICKET_AGENT_ACCESS_KEY", ""))
            parse_origins(os.environ.get("CORS_ORIGINS", ""))
        except ValueError as e:
            sys.exit(str(e))
        uvicorn.run(create_app(), host=args.host, port=args.port)
    elif args.cmd == "seed-demo":
        from .seed import seed
        print(f"Seeded {asyncio.run(seed(os.environ['DATABASE_URL']))} entries into instance 'demo'")
    else:
        from .agent import TicketAnalysisAgent
        from .config import AgentConfig

        async def run():
            agent = TicketAnalysisAgent(AgentConfig.from_env())
            await agent.initialize()
            try:
                with open(args.file) as f:
                    request = json.load(f)
                if args.model:
                    request["model"] = args.model
                result = await agent.analyze(request)
                print("SUMMARY\n" + result["summary"] + "\n\nSUGGESTED SOLUTION\n" + result["solution"]["draft"])
                print("\nSOURCES CONSIDERED")
                for g in result["source_groups"]:
                    print(f"  {g['priority']}. {g['label']}: " +
                          (", ".join(e["title"] for e in result["sources"][g["key"]]) or "none"))
                excluded = result["sources"]["linked_not_sent"]
                print("  Linked but not sent: " + (", ".join(e["title"] for e in excluded) or "none"))
            finally:
                await agent.close()
        asyncio.run(run())


if __name__ == "__main__":
    main()
