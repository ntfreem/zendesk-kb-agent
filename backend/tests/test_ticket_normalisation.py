"""Spec 068, stage 1: ticket retrieval and normalisation. Made-up data only; the address is the CIP-19 test vector."""
import pytest

from ticket_agent import guard, highlights, onchain, prompts
from ticket_agent.thread import (BRIDGEBOT_NOTE_ROLE, DESCRIPTION_REF, HISTORY_REF, OTHER_END_USER, adds_text,
                                 format_comment, normalize_comments, split_quote, thread_text, ticket_details)

ADDRESS = "addr1qx2fxv2umyhttkxyxp8x0dlpdt3k6cwng5pxj3jhsydzer3n0d3vllmyqwsx5wktcd8cc3sq835lu7drv2xwl2wywfgse35a3x"
TX = "9f" * 32


def comment(id_, body, author=7, public=True, role="end-user", at="2026-12-01T10:00:00Z", **extra):
    return {"id": id_, "author_id": author, "public": public, "role": role, "created_at": at, "body": body, **extra}


def ticket(*comments, description="", **extra):
    return {"id": 1, "requester_id": 7, "description": description, "comments": list(comments), **extra}


def refs(t):
    return [c["ref"] for c in normalize_comments(t)]


# ---- AT2: order ----

def test_comments_are_sorted_and_ties_keep_zendesk_order():
    t = ticket(comment(3, "third", at="2026-12-03T00:00:00Z"), comment(1, "first", at="2026-12-01T00:00:00Z"),
               comment(2, "second a", at="2026-12-02T00:00:00Z"), comment(4, "second b", at="2026-12-02T00:00:00Z"))
    out = normalize_comments(t)
    assert [c["ref"] for c in out] == ["c1", "c2", "c4", "c3"]
    assert [c["n"] for c in out] == [1, 2, 3, 4]


# ---- AT3: roles and provenance ----

PROVENANCE = {"custom": {"bridgebot": {"kind": "summary", "installation": "pve1"}}, "system": {}}


def test_roles():
    t = ticket(comment(1, "requester"),
               comment(2, f"cc here, my address {ADDRESS}", author=8),
               comment(3, "agent reply", author=20, role="agent"),
               comment(4, "admin reply", author=21, role="admin"),
               comment(5, "private", author=20, role="agent", public=False),
               comment(6, "★ BridgeBot AI-generated ticket summary\nThe customer...", author=20, role="agent",
                       public=False),
               comment(7, "★ BridgeBot AI suggested reply to customer\nHello", author=20, role="agent", public=False),
               comment(8, "no header at all", author=20, role="agent", public=False, metadata=PROVENANCE))
    roles = {c["ref"]: c["role"] for c in normalize_comments(t)}
    assert roles == {"c1": "Customer", "c2": OTHER_END_USER, "c3": "Agent", "c4": "Agent",
                     "c5": "Agent (internal note)", "c6": "Agent (internal note)", "c7": "Agent (internal note)",
                     "c8": BRIDGEBOT_NOTE_ROLE}


def test_header_text_alone_is_not_proof_of_authorship():
    out = normalize_comments(ticket(comment(6, "★ BridgeBot AI-generated ticket summary\nx", author=20,
                                            role="agent", public=False)))
    assert out[0]["role"] == "Agent (internal note)" and out[0]["bridgebot_header"] is True
    assert "BridgeBot AI header (authorship not confirmed)" in format_comment(out[0]).splitlines()[0]
    # The header in a public comment, or quoted further down a note, marks nothing.
    out = normalize_comments(ticket(comment(1, "★ BridgeBot AI-generated ticket summary"),
                                    comment(2, "see\n★ BridgeBot AI note", author=20, role="agent", public=False)))
    assert not any(c.get("bridgebot_header") for c in out)


def test_provenance_on_a_public_comment_or_without_a_kind_confirms_nothing():
    out = normalize_comments(ticket(
        comment(1, "x", author=20, role="agent", metadata=PROVENANCE),
        comment(2, "y", author=20, role="agent", public=False, metadata={"custom": {"bridgebot": {}}})))
    assert [c["role"] for c in out] == ["Agent", "Agent (internal note)"]


def test_lookup_eligibility_is_unchanged_for_other_end_users_and_excludes_bridgebot_notes():
    t = ticket(comment(2, f"my address {ADDRESS}", author=8),
               comment(8, f"checked {ADDRESS}", author=20, role="agent", public=False, metadata=PROVENANCE))
    out = normalize_comments(t)
    assert onchain.addresses_to_check(out) == [ADDRESS]  # an other end-user counts as before
    assert [c["address"] for c in highlights.customer_cardano_checks(out)] == [ADDRESS]
    assert [s["refs"] for s in guard.supplied_identifiers(out, {}) if s["value"] == ADDRESS] == [["c2"]]


def test_without_a_requester_end_users_stay_customers():
    out = normalize_comments({"comments": [comment(1, "hi", author=8)]})
    assert out[0]["role"] == "Customer"


# ---- New requirements: description comparison ----

@pytest.mark.parametrize("same, extra", [
    ("我的钱包没有收到代币。", "我昨天已经兑换了。"),                      # Chinese
    ("トークンが届きません。", "昨日送金しました。"),                        # Japanese
    ("Я не получил токены.", "Я отправил их вчера."),                    # Russian
    ("لم أستلم الرموز", "أرسلتها أمس"),                                  # Arabic
    ("ฉันไม่ได้รับโทเค็น", "เมื่อวาน"),                                   # Thai
    ("토큰을 받지 못했습니다.", "어제 보냈습니다."),                        # Korean
])
def test_non_latin_descriptions_are_compared(same, extra):
    assert not adds_text(same, same)
    assert adds_text(same + "\n" + extra, same)
    out = normalize_comments(ticket(comment(1, same), description=same + "\n" + extra))
    assert out[0]["ref"] == DESCRIPTION_REF and extra in out[0]["body"]


def test_a_changed_character_in_unspaced_script_counts():
    assert adds_text("我在三号发送了", "我在二号发送了")


def test_case_counts_in_identifiers_but_not_in_plain_words():
    solana = "7xKXtg2CW87d97TXJSDpbD5jBkheTqA83TZRuJosgAsU"
    assert adds_text(f"Send to {solana}", f"Send to {solana.lower()}")
    assert adds_text("tx 0xAbCdEf12", "tx 0xabcdef12")
    assert not adds_text("Hello I NEED help", "hello i need HELP")
    assert not adds_text("Я НЕ получил", "я не получил")


@pytest.mark.parametrize("description, first_comment", [
    ("I sent 1,000 NIGHT", "I sent 1.000 NIGHT"),
    ("It cost €100", "It cost $100"),
    ("I sent 0.5 ADA", "I sent 05 ADA"),
    ("Fee was 50%", "Fee was 50"),
    ("See ticket #9692", "See ticket 9692"),
    ("Mail me at a.b@example.test", "Mail me at ab@example.test"),
    ("Time 10:30", "Time 1030"),
])
def test_meaningful_punctuation_counts(description, first_comment):
    assert adds_text(description, first_comment)


def test_formatting_punctuation_does_not_count():
    assert not adds_text("* open the wallet\n* sign!!!", "- open the wallet\n- sign.")
    assert not adds_text("Hello &amp; thanks", "Hello & thanks")
    assert not adds_text("“Quoted” — text", '"Quoted" - text')


# ---- New requirements: current and historical information in the description ----

NEW = "I still can't see my NIGHT. Can you check again?"
OUTLOOK = ("________________________________\nFrom: Example Support <help@example.test>\n"
           "Sent: Wednesday, 09 December 2026 04:45:56\nTo: Sam <sam@example.test>\nSubject: Re: tokens\n\n"
           f"We checked {ADDRESS}; the allocation was sent.")


def test_unmarked_unique_description_text_is_the_ticket_description_not_history():
    t = ticket(comment(55, NEW), description=NEW + "\nI redeemed on 8 December with tx " + TX)
    out = normalize_comments(t)
    assert [c["ref"] for c in out] == [DESCRIPTION_REF, "c55"]
    desc = out[0]
    assert desc["role"] == "Ticket description" and not desc.get("history")
    assert TX in desc["body"] and desc["n"] is None
    assert "Quoted history" not in thread_text(out)


def test_current_information_only_in_the_description_is_kept():
    t = ticket(comment(55, "(screenshot attached)", attachments=[{"file_name": "s.png"}]),
               description="My wallet shows 0 NIGHT after redeeming. What should I do?",
               created_at="2026-12-30T19:00:00Z")
    out = normalize_comments(t)
    assert out[0]["ref"] == DESCRIPTION_REF and "What should I do?" in out[0]["body"]
    assert out[0]["created_at"] == "2026-12-30T19:00:00Z"
    assert format_comment(out[0]).startswith("[cdesc] · Ticket description · 2026-12-30T19:00:00Z")


def test_a_quote_marker_separates_current_text_from_history():
    # The description's own text adds to comment #1, and a clear marker starts the history.
    t = ticket(comment(55, NEW), description=NEW + "\nAlso, my tx was " + TX + "\n" + OUTLOOK)
    out = normalize_comments(t)
    assert [c["ref"] for c in out] == [DESCRIPTION_REF, HISTORY_REF, "c55"]
    current, history = out[0], out[1]
    assert TX in current["body"] and "From:" not in current["body"]
    assert history["body"].startswith("________________________________\nFrom: Example Support")
    assert "up to the quoted history that follows" in format_comment(current)


def test_ats7_text_shared_with_comment_one_is_not_repeated():
    t = ticket(comment(55, NEW), description=NEW + "\n" + OUTLOOK)
    out = normalize_comments(t)
    assert [c["ref"] for c in out] == [HISTORY_REF, "c55"]
    assert thread_text(out).count(NEW) == 1


def test_follow_up_evidence_is_shown_without_deciding_for_the_model():
    t = ticket(comment(55, NEW), description=NEW + "\nThanks for your help last week.",
               via={"channel": "email", "source": {"from": {"ticket_id": 9600}, "rel": "follow_up"}})
    out = normalize_comments(t)
    assert out[0]["ref"] == DESCRIPTION_REF  # being a follow-up doesn't make unmarked text history
    assert ticket_details(t) == ["Ticket channel: email", "Follow-up of ticket #9600"]


# ---- AT8a: quotes inside comments ----

MARKERS = {
    "gmail": "On Mon, 8 Dec 2026 at 21:19, Sam <sam@example.test> wrote:\n> I redeemed",
    "gmail wrapped": "On Mon, 8 Dec 2026 at 21:19, Sam Example\n<sam@example.test> wrote:\nI redeemed",
    "french": "Le lun. 8 déc. 2026 à 21:19, Sam a écrit :\nJ'ai échangé",
    "german": "Am Mo., 8. Dez. 2026 um 21:19 Uhr schrieb Sam <sam@example.test>:\nIch habe",
    "original": "-----Original Message-----\nFrom: Sam\nI redeemed",
    "forwarded": "---------- Forwarded message ---------\nFrom: Sam\nI redeemed",
    "apple forward": "Begin forwarded message:\n\nFrom: Sam\nI redeemed",
    "outlook": "From: Sam <sam@example.test>\nSent: Monday, 8 December 2026 21:19\nTo: Support\nI redeemed",
    "zendesk": "##- Please type your reply above this line -##\nPrevious message",
    "chevrons": "> I redeemed on 8 December\n> and saw nothing\n>",
}


@pytest.mark.parametrize("kind", MARKERS)
def test_quoted_part_of_a_comment_follows_it(kind):
    own = f"Thanks, here is my address: {ADDRESS}"
    body = own + "\n\n" + MARKERS[kind]
    out = normalize_comments(ticket(comment(1, "first"), comment(9, body, at="2026-12-02T00:00:00Z")))
    assert [c["ref"] for c in out] == ["c1", "c9", "c9q"]
    current, quoted = out[1], out[2]
    assert current["body"] == own and current["n"] == 2
    assert quoted["role"] == "Quoted in #2" and quoted["n"] is None and quoted["author_id"] is None
    assert quoted["body"] == MARKERS[kind].strip()
    assert " ".join((current["body"] + "\n" + quoted["body"]).split()) == " ".join(body.split())  # nothing lost


@pytest.mark.parametrize("body", [
    "I sent > 5 ADA yesterday\n> only one quoted line",                # a single ">" line
    "My friend wrote: send it to the new wallet.",                     # "wrote:" inside a sentence
    "On Monday I wrote:\nplease check",                                # "On ... wrote:" without a date
    "From: my old wallet\nto the new one",                             # "From:" without "Sent:"
    "> quoted one\n> quoted two\nmy answer in between\n> quoted three",  # an inline reply
    "Thanks\n--\nSam Example\nExample Ltd",                            # a signature
    "Hi, I copied what you said before: the allocation was sent.",     # pasted text without headers
])
def test_ambiguous_quotes_stay_with_the_comment(body):
    assert split_quote(body) is None
    out = normalize_comments(ticket(comment(9, body)))
    assert [c["ref"] for c in out] == ["c9"] and out[0]["body"] == body


def test_a_comment_that_is_only_a_forward_keeps_its_entry():
    body = "---------- Forwarded message ---------\nFrom: Sam\nI redeemed"
    out = normalize_comments(ticket(comment(9, body)))
    assert [c["ref"] for c in out] == ["c9", "c9q"] and out[0]["body"] == ""


def test_chat_transcripts_are_not_split():
    body = "Conversation with Sam\n(10:00:01) Sam: hi\n> pasted\n> text"
    out = normalize_comments(ticket(comment(1, body, author=-1, role="agent")))
    assert [c["ref"] for c in out] == ["c1"]


def test_historical_lookup_eligibility_is_unchanged():
    # Deferred to the validation stage: an address quoted in the customer's comment is still looked up, and one
    # quoted in an agent's comment or in the description's history still isn't.
    customer = comment(1, "see below\n\nOn Mon, 8 Dec 2026 at 21:19, Sam wrote:\n" + ADDRESS)
    agent = comment(2, "noted\n\nOn Mon, 8 Dec 2026 at 21:19, Sam wrote:\n" + ADDRESS.replace("x2f", "x2F"),
                    author=20, role="agent", at="2026-12-02T00:00:00Z")
    out = normalize_comments(ticket(customer, agent, description="see below\n" + OUTLOOK))
    assert onchain.addresses_to_check(out) == [ADDRESS]
    assert [c["address"] for c in highlights.customer_cardano_checks(out)] == [ADDRESS]
    assert any(c["ref"] == HISTORY_REF for c in out)


# ---- AT9: identifiers verbatim ----

def test_identifiers_are_kept_verbatim_in_every_entry():
    ident = f"{ADDRESS} {TX} 1,234.56 NIGHT sam.example+1@example.test"
    t = ticket(comment(1, f"mine: {ident}\n\nOn Mon, 8 Dec 2026 at 21:19, Sam wrote:\n{ident}"),
               description=f"mine: {ident}\nextra {ident}\n" + OUTLOOK)
    for c in normalize_comments(t):
        assert ident in c["body"] or ADDRESS in c["body"], c["ref"]
        assert any(a["address"] == ADDRESS for a in c["address_checks"]), c["ref"]


# ---- AT10: traceable references ----

def test_readable_references_for_every_kind_of_entry():
    t = ticket(comment(1, NEW, at="2026-12-04T10:00:00Z"),
               comment(2, "reply\n\nOn Mon, 8 Dec 2026 at 21:19, Sam wrote:\nold", author=8, at="2026-12-05T10:00:00Z"),
               comment(3, "summary", author=20, role="agent", public=False, metadata=PROVENANCE,
                       at="2026-12-22T10:00:00Z"),
               comment(4, "★ BridgeBot AI suggested reply to customer\nHi", author=20, role="agent", public=False,
                       at="2026-12-22T11:00:00Z"),
               description=NEW + "\nextra words\n" + OUTLOOK)
    out = normalize_comments(t)
    assert [c["ref"] for c in out] == ["cdesc", "chistory", "c1", "c2", "c2q", "c3", "c4"]
    text = highlights.readable_refs("a [cdesc] b [chistory] c [c1] d [c2] e [c2q] f [c3] g [c4]", out)
    assert text == ("a [ticket description] b [quoted history] c [#1, customer, 4 Dec] d [#2, other end-user, 5 Dec] "
                    "e [quoted in #2] f [#3, BridgeBot AI note, 22 Dec] "
                    "g [#4, internal note, BridgeBot AI header (not confirmed), 22 Dec]")


# ---- AT11: attachments ----

def test_attachments_are_listed_and_marked_unread_without_urls():
    att = {"file_name": "wallet.png", "content_type": "image/png", "size": 20480,
           "content_url": "https://example.zendesk.com/attachments/token/SECRET/?name=wallet.png"}
    out = normalize_comments(ticket(comment(1, "see attached", attachments=[att])))
    text = thread_text(out)
    assert "Attachments (contents not read): wallet.png (image/png, 20 KB)" in text
    assert "SECRET" not in text and "content_url" not in text


# ---- AT12: ticket details ----

def test_ticket_details_are_shown_when_present_and_omitted_when_absent():
    t = ticket(comment(1, "x"), created_at="2026-12-30T19:00:00Z",
               via={"channel": "web", "source": {"rel": "follow_up", "from": {}}})
    assert ticket_details(t) == ["Ticket created: 2026-12-30T19:00:00Z", "Ticket channel: web",
                                 "Follow-up of an earlier ticket"]
    assert ticket_details(ticket(comment(1, "x"))) == []
    assert ticket_details(ticket(comment(1, "x"), via="email")) == []
    user = prompts.understanding_user("Subj", "open", None, "<thread>", ticket_details(t))
    assert "Ticket channel: web" in user and user.index("Ticket channel") < user.index("<ticket_comments>")


def test_label_explanations_are_in_the_prompts():
    for label in ("Ticket description", "Quoted history", "Quoted in #n", "Other end-user", "BridgeBot (AI note)",
                  "BridgeBot AI header (authorship not confirmed)", "Attachments (contents not read)"):
        assert label in prompts.UNDERSTANDING_SYSTEM, label
    assert "Quoted in #n" in prompts.SUMMARY_SYSTEM and "BridgeBot AI note" in prompts.SUMMARY_SYSTEM
