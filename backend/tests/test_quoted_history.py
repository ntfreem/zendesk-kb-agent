"""Spec 063 / 068: the quoted email history in a follow-up ticket's description becomes its own thread entry.
Spec 068: only below a clear quote marker; other text the comments lack is the ticket description."""
from ticket_agent import highlights, onchain
from ticket_agent.thread import (DESCRIPTION_REF, HISTORY_REF, HISTORY_ROLE, adds_text, chunk_thread, format_comment,
                                 normalize_comments)

# CIP-19 test vector: a valid mainnet base address that belongs to no customer.
ADDRESS = "addr1qx2fxv2umyhttkxyxp8x0dlpdt3k6cwng5pxj3jhsydzer3n0d3vllmyqwsx5wktcd8cc3sq835lu7drv2xwl2wywfgse35a3x"

NEW_MESSAGE = ("This is a follow-up to your previous request #100 \"Conversation with Sam\"\n"
               "Sorry for the late reply.&nbsp; I use a hardware wallet with my app. How do I move to another wallet?")
QUOTED = (
    "________________________________\n"
    "From: Example Support <help@example.test>\n"
    "Sent: Wednesday, 09 December 2026 04:45:56\n"
    "To: Sam <sam@example.test>\n"
    "Subject: Re: Conversation with Sam\n\n"
    "Hello\n\nI checked the address and can see the allocation was sent to the correct address. "
    "Are you using the hardware wallet with another wallet app?\n\n"
    "On 8 December 2026 at 21:19:03 UTC, Sam wrote:\n\n"
    f"Destination address below:\n\n{ADDRESS}\n\nI redeemed successfully but don't see the tokens.\n"
)


def follow_up_ticket(description_extra: str = QUOTED) -> dict:
    return {"id": 1, "requester_id": 7,
            "description": NEW_MESSAGE.replace("&nbsp;", " ") + "\n" + description_extra,
            "comments": [{"id": 55, "author_id": 7, "public": True, "role": "end-user",
                          "created_at": "2026-12-30T19:27:03Z", "body": NEW_MESSAGE}]}


def test_follow_up_description_comes_first_as_quoted_history():
    comments = normalize_comments(follow_up_ticket())
    assert [c["ref"] for c in comments] == [HISTORY_REF, "c55"]
    history, comment = comments
    assert history["role"] == HISTORY_ROLE and history["history"] is True
    assert "Destination address below" in history["body"] and ADDRESS in history["body"]
    assert [(a["address"], a["ok"]) for a in history["address_checks"]] == [(ADDRESS, True)]
    assert comment["role"] == "Customer" and comment["n"] == 1  # the comments keep Zendesk's numbering


def test_lookup_eligibility_and_banner_are_unchanged():
    comments = normalize_comments(follow_up_ticket())
    assert onchain.addresses_to_check(comments) == []
    assert highlights.customer_cardano_checks(comments) == []


def test_description_equal_to_the_first_comment_adds_nothing():
    ticket = follow_up_ticket("")
    assert [c["ref"] for c in normalize_comments(ticket)] == ["c55"]


def test_spelled_out_emoji_and_list_numbers_add_nothing():
    body = "Hi 👋 I tried these steps:\n- open the wallet\n- connect the device\n- sign 🌘 it fails with an error"
    description = "Hi :wave: I tried these steps:\n1. open the wallet\n2. connect the device\n3. sign :waning_crescent_moon: it fails with an error"
    ticket = {"requester_id": 7, "description": description,
              "comments": [{"id": 1, "author_id": 7, "created_at": "2026-12-01T00:00:00Z", "body": body}]}
    assert [c["ref"] for c in normalize_comments(ticket)] == ["c1"]


def test_short_but_meaningful_extras_are_kept():
    # Spec 068: kept as the ticket description, not assumed to be history (none has a clear quote marker).
    for extra in (f"On 8 December 2026 at 21:19 UTC, Sam wrote: {ADDRESS}",  # a short quoted reply
                  "tx " + "ab" * 32,                                          # a transaction ID
                  "I sent it on 3 December.",                                 # a date
                  "Sorry, I meant NIGHT, not ADA.",                           # a correction
                  "2026-12-08"):
        description = NEW_MESSAGE + "\n" + extra
        assert adds_text(description, NEW_MESSAGE), extra
        ticket = follow_up_ticket("")
        ticket["description"] = description
        first = normalize_comments(ticket)[0]
        assert first["ref"] == DESCRIPTION_REF and not first.get("history") and extra in first["body"], extra


def test_only_the_known_formatting_differences_are_ignored():
    # Zendesk's description writes emoji as shortcodes and numbers list items; nothing else is ignored.
    assert not adds_text("Done :wave:\n1. one\n2) two", "Done 👋\n- one\n- two")
    assert adds_text("Done :wave: 3 NIGHT", "Done 👋")
    assert not adds_text("At 02:15:04 it failed", "At 02:15:04 it failed")  # times aren't shortcodes


def test_without_comments_the_description_is_used_as_before():
    comments = normalize_comments({"requester_id": 7, "description": NEW_MESSAGE + QUOTED})
    assert len(comments) == 1
    assert comments[0]["ref"] == "cdesc" and comments[0]["role"] == "Customer" and not comments[0].get("history")


def test_long_history_is_kept_whole_and_chunked_like_any_comment():
    long_history = QUOTED + "".join(f"Earlier message {i}: details of what happened on day {i}.\n" for i in range(800))
    comments = normalize_comments(follow_up_ticket(long_history))
    assert comments[0]["ref"] == HISTORY_REF
    assert comments[0]["body"].endswith("details of what happened on day 799.")  # no cap
    chunks = chunk_thread(comments, 4000)
    assert len(chunks) > 1
    text = "\n".join(c["text"] for c in chunks)
    assert "part 1 of" in text and "day 0." in text and "day 799." in text
    assert chunks[0]["refs"][0] == HISTORY_REF and chunks[-1]["refs"][-1] == "c55"


def test_history_entry_is_labelled_for_the_model_and_the_agent():
    comments = normalize_comments(follow_up_ticket())
    head = format_comment(comments[0]).splitlines()[0]
    assert head.startswith("[chistory] · Quoted history (quoted in the ticket description")
    assert "#" not in head.split("·")[0]
    assert "Address check (by the agent's code" in format_comment(comments[0])
    text = highlights.readable_refs("Redeemed earlier [chistory]; now asks [c55]. Both [chistory, c55].", comments)
    assert text == ("Redeemed earlier [quoted history]; now asks [#1, customer, 30 Dec]. "
                    "Both [quoted history; #1, customer, 30 Dec].")
