# Saved ticket solutions sent as issue text + reviewed solution (no DB, no network).
# BridgeBot saves new entries as "Ticket summary:" (its spec 028); older ones as "Ticket description:".
import asyncio

from ticket_agent.kb import SOLUTION_SEPARATOR as SEP, KnowledgeBase

TAGS = ["zendesk", "zendesk-ticket-42", "zendesk-reviewed-solution"]


class FakePool:
    def __init__(self, sources):
        self.sources = sources

    def acquire(self):
        pool = self

        class Conn:
            async def __aenter__(self):
                return self

            async def __aexit__(self, *a):
                return False

            async def fetch(self, sql, instance_id, ids):
                return [s for s in pool.sources if s["id"] in ids]
        return Conn()


def pair(content, ranked=None):
    kb = KnowledgeBase.__new__(KnowledgeBase)
    kb.pool = FakePool([{"id": "s1", "content": content}])
    ranked = ranked or [{"id": "s1:2", "source_id": "s1", "part": 2, "parts": 3, "content": "part", "tags": TAGS}]
    return asyncio.run(kb.pair_solution_evidence("inst", ranked))


def test_summary_entry_is_sent_with_its_solution():
    out = pair("Ticket summary:\n" + "Lace showed 0 ADA after the update. " * 80 + SEP + "Resync the wallet.")
    issue, solution = out[0]["content"].split(SEP)
    assert issue.startswith("Ticket summary:\n") and issue.endswith("…") and len(issue) == 2001
    assert solution == "Resync the wallet." and (out[0]["part"], out[0]["parts"]) == (1, 1)


def test_description_entry_is_still_sent_with_its_solution():
    out = pair("Ticket description:\n" + "x" * 1500 + SEP + "Fix.")
    issue, solution = out[0]["content"].split(SEP)
    assert issue.startswith("Ticket description:\n") and len(issue) == 1001 and solution == "Fix."


def test_other_entries_are_left_as_they_are():
    ranked = [{"id": "s1:1", "source_id": "s1", "part": 1, "parts": 1, "content": "Solution only", "tags": TAGS}]
    assert pair("Solution only, saved before issue text was included.", ranked) == ranked
