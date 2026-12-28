"""SecondFi incident tickets: the SecondFi Tech Note comes first and the destination address is only an option."""
from ticket_agent import highlights
from ticket_agent.thread import SYSTEM_AUTHOR

NOTE = {"source_id": "sf", "kind": "tech_note",
        "title": "SecondFi security incident — Glacier Drop redemption from affected wallets — part 2 of 3"}
OTHER = {"source_id": "x", "kind": "tech_note", "title": "Lost destination address or recovery phrase"}


def _c(role, body, author="7"):
    return {"role": role, "body": body, "author_id": author}


def test_customer_or_chat_transcript_mention_triggers():
    assert highlights.mentions_secondfi([_c("Customer", "My Yoroi wallet was hit by the SecondFi incident")])
    assert highlights.mentions_secondfi([_c("Agent", "(07:37) yuki: affected by the Second Fi hack", SYSTEM_AUTHOR)])
    assert highlights.mentions_secondfi([_c("Customer", "secondfi wallet")])


def test_agent_mentions_and_lookalikes_do_not_trigger():
    assert not highlights.mentions_secondfi([_c("Agent", "Is this about SecondFi?")])
    assert not highlights.mentions_secondfi([_c("Agent (internal note)", "SecondFi incident?")])
    assert not highlights.mentions_secondfi([_c("Customer", "my second file upload failed")])
    assert not highlights.mentions_secondfi([])


def test_secondfi_note_is_found_by_title_without_the_part_suffix():
    picked = highlights.secondfi_note([OTHER, NOTE])
    assert picked == {"source_id": "sf", "why": "secondfi",
                      "title": "SecondFi security incident — Glacier Drop redemption from affected wallets"}
    assert highlights.secondfi_note([OTHER]) is None
    assert highlights.secondfi_note([{**NOTE, "kind": "faq"}]) is None  # only Tech Notes


def test_section_heading_and_order_in_the_summary():
    texts = {"sf": {"title": "SecondFi security incident", "content": "Support position\nThe address is fixed."}}
    lead = highlights.tech_note_section([highlights.secondfi_note([NOTE])], texts)
    assert lead.startswith("**SecondFi incident: Tech Note for this ticket: SecondFi security incident**")
    summary = highlights.cap_summary("Body of the summary.", "", top=(None, lead, highlights.SECONDFI_ADDRESS_NOTE))
    assert summary.index("Support position") < summary.index("Destination address optional") \
        < summary.index("Body of the summary.")
    assert "⚠ Destination address needed" not in summary


def test_draft_lead_names_the_note_and_keeps_the_address_optional():
    lead = highlights.SECONDFI_DRAFT_LEAD.format(title="SecondFi security incident")
    assert '"SecondFi security incident"' in lead and "precondition" in lead and "addr1" in lead
