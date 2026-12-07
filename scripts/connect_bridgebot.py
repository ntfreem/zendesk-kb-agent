"""One-time local setup: point the Ticket Analysis Agent at BridgeBot's ParadeDB and share an access key.

    backend/.venv/bin/python scripts/connect_bridgebot.py [--bridgebot ~/discord-pro] [--force]

- Writes backend/.env for the agent (mode 600): DATABASE_URL copied from BridgeBot's PARADEDB_URL,
  ANTHROPIC_API_KEY copied if BridgeBot has one, a new TICKET_AGENT_ACCESS_KEY, and CORS_ORIGINS for
  the agent's own test page.
- Sets TICKET_AGENT_URL and the same TICKET_AGENT_ACCESS_KEY in BridgeBot's backend/.env (a backup is
  kept next to it). BridgeBot reads them after its next restart.
Prints no secrets.
"""
import argparse
import os
import re
import secrets
import shutil
import sys
import time
from pathlib import Path
from urllib.parse import urlparse

from dotenv import dotenv_values

AGENT_ROOT = Path(__file__).resolve().parent.parent
AGENT_PORT = 8001
TEST_PAGE_ORIGIN = "http://localhost:3001"


def set_vars(path: Path, values: dict) -> None:
    """Replace or append KEY=value lines, keeping everything else in the file as it is."""
    text = path.read_text() if path.exists() else ""
    for key, value in values.items():
        line = f"{key}={value}"
        pattern = re.compile(rf"^{re.escape(key)}=.*$", re.M)
        if pattern.search(text):
            text = pattern.sub(lambda _: line, text)
        else:
            text = text + ("" if not text or text.endswith("\n") else "\n") + line + "\n"
    path.write_text(text)


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--bridgebot", default=str(Path.home() / "discord-pro"))
    parser.add_argument("--force", action="store_true", help="overwrite an existing agent backend/.env")
    args = parser.parse_args()

    bb_env_path = Path(args.bridgebot).expanduser() / "backend" / ".env"
    agent_env_path = AGENT_ROOT / "backend" / ".env"
    if not bb_env_path.is_file():
        sys.exit(f"BridgeBot settings not found at {bb_env_path}")
    if agent_env_path.exists() and not args.force:
        sys.exit(f"{agent_env_path} already exists; rerun with --force to replace it")

    bb = dotenv_values(bb_env_path)
    database_url = (bb.get("PARADEDB_URL") or "").strip()
    if not database_url:
        sys.exit("BridgeBot's backend/.env has no PARADEDB_URL")
    anthropic_key = (bb.get("ANTHROPIC_API_KEY") or bb.get("CLAUDE_API_KEY") or "").strip()
    access_key = secrets.token_urlsafe(32)

    agent_values = {"DATABASE_URL": database_url, "TICKET_AGENT_ACCESS_KEY": access_key,
                    "CORS_ORIGINS": TEST_PAGE_ORIGIN}
    if anthropic_key:
        agent_values["ANTHROPIC_API_KEY"] = anthropic_key
    agent_env_path.write_text("")
    os.chmod(agent_env_path, 0o600)
    set_vars(agent_env_path, agent_values)

    backup = bb_env_path.with_name(f".env.backup-{time.strftime('%Y%m%dT%H%M%S')}")
    shutil.copy2(bb_env_path, backup)
    set_vars(bb_env_path, {"TICKET_AGENT_URL": f"http://127.0.0.1:{AGENT_PORT}",
                           "TICKET_AGENT_ACCESS_KEY": access_key})

    db = urlparse(database_url)
    print(f"Agent settings written: {agent_env_path}")
    print(f"  database: {db.hostname}:{db.port}{db.path} (BridgeBot's PARADEDB_URL)")
    print(f"  Anthropic key: {'copied from BridgeBot' if anthropic_key else 'not set; BridgeBot sends the workspace key'}")
    print(f"  access key: new, 43 characters; test page origin {TEST_PAGE_ORIGIN}")
    print(f"BridgeBot settings updated: {bb_env_path} (backup: {backup.name})")
    print(f"  TICKET_AGENT_URL=http://127.0.0.1:{AGENT_PORT} and the same access key")


if __name__ == "__main__":
    main()
