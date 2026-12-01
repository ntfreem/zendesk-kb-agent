"""Command line: asks for the database connection string and Anthropic key when they aren't set.

python -m ticket_agent serve [--port 8001]      run the HTTP API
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

    _ask("DATABASE_URL", "PostgreSQL connection string (ParadeDB/pgvector): ", secret=True)
    if not os.environ.get("DATABASE_URL"):
        sys.exit("DATABASE_URL is not set. Export it or run interactively to be asked for it.")
    if args.cmd != "seed-demo":
        _ask("ANTHROPIC_API_KEY", "Anthropic API key (leave empty if callers pass api_key): ", secret=True)

    if args.cmd == "serve":
        import uvicorn
        from .api import create_app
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
