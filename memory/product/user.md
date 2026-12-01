# User
- Purpose: own business tool. Builds BridgeBot (ican-group/discord-pro), a support bot for Zendesk/Discord/web widget; this agent is a standalone module like gridscan-api-agent.
- Technical, detail-oriented; verifies with their own Claude on a local VM.
- DB (ParadeDB + pgvector) runs locally on their network; the agent will run self-hosted.
- Deployment: same server as BridgeBot for now, later separate servers.
- Decisions: Docker optional; access key + restricted origins; "don't save" test mode.
- Suggested: Zendesk ticket import, side-by-side comparison, Slack/Discord alerts for "Needs agent review", regression test cases in GitHub, private network/HTTPS between servers.
