"""Sample tickets and a sample KB for local testing (instance "demo")."""

NIGHT_TX = "7f3a9c2e5b81d4f06a3c9e7b2d1f8a4c6e0b3d9f7a2c5e8b1d4f6a9c3e7b0d2f5a"
_LOG = "\n".join(f"{t} wallet-sync: block height {11873400 + i} ok, utxo set refreshed, 0 pending"
                 for i, t in enumerate([f"2026-11-0{(d % 9) + 1}T0{d % 10}:1{d % 6}:00Z" for d in range(40)]))

SAMPLE_TICKETS = [
    {
        "key": "night_ada_long",
        "label": "NIGHT redemption → unclear ADA/NIGHT transfer (long, chunked)",
        "chunk_chars": 2500,
        "linked_source_ids": ["kb-tn-transfer-not-received", "kb-web-holidays"],
        "ticket": {
            "id": 51877, "subject": "NIGHT redemption failed", "status": "open", "requester_id": 9001,
            "comments": [
                {"id": 101, "author_id": 9001, "public": True, "created_at": "2026-11-10T09:02:00Z",
                 "body": "Hi, I tried to redeem my NIGHT tokens from the Glacier Drop claim portal and it said "
                         "'Redemption failed: signature rejected'. My wallet is Lace. Can you help?"},
                {"id": 102, "author_id": 501, "public": True, "created_at": "2026-11-10T10:15:00Z",
                 "body": "Thanks for reaching out. Please update Lace to the latest version, reconnect the wallet "
                         "to the claim portal and sign the redemption again with the same address you used for "
                         "the claim."},
                {"id": 103, "author_id": 9001, "public": True, "created_at": "2026-11-10T12:40:00Z",
                 "body": "Updated Lace and retried - the redemption went through this time! I can see the NIGHT "
                         "in my wallet now. Here is my wallet sync log in case it helps:\n" + _LOG},
                {"id": 104, "author_id": 9001, "public": True, "created_at": "2026-11-11T08:05:00Z",
                 "body": "New problem: I sent 250 NIGHT to my Kraken account yesterday evening and it still "
                         "hasn't arrived after 12 hours."},
                {"id": 105, "author_id": 501, "public": True, "created_at": "2026-11-11T09:30:00Z",
                 "body": "Sorry about that. Could you share the transaction ID of the transfer?"},
                {"id": 106, "author_id": 9001, "public": True, "created_at": "2026-11-11T09:41:00Z",
                 "body": f"Sure, the transaction ID is {NIGHT_TX}"},
                {"id": 107, "author_id": 501, "public": False, "created_at": "2026-11-11T10:02:00Z",
                 "body": "Internal: explorer is lagging today, couldn't look up the tx yet. Will check later."},
                {"id": 108, "author_id": 9001, "public": True, "created_at": "2026-11-11T15:20:00Z",
                 "body": "Hmm, looking at my wallet history again, I'm not sure it was NIGHT. I had both ADA and "
                         "NIGHT selected in the send screen, it may have been the 250 ADA that went out. The "
                         "balance changes are confusing."},
                {"id": 109, "author_id": 501, "public": True, "created_at": "2026-11-11T16:00:00Z",
                 "body": "Understood, we'll look into it and get back to you."},
                {"id": 110, "author_id": 9001, "public": True, "created_at": "2026-11-12T11:10:00Z",
                 "body": "Any update? I already gave you the transaction ID, the funds are still not on Kraken."},
            ],
        },
    },
    {
        "key": "twofa_short",
        "label": "Lost phone, 2FA reset (short)",
        "ticket": {
            "id": 51902, "subject": "Can't log in - lost my phone", "status": "new", "requester_id": 9100,
            "comments": [
                {"id": 201, "author_id": 9100, "public": True, "created_at": "2026-11-12T07:00:00Z",
                 "body": "I lost my phone and now I can't get the 2FA code to log in. I still know my password."},
                {"id": 202, "author_id": 9100, "public": True, "created_at": "2026-11-12T07:04:00Z",
                 "body": "Correction: I do have my backup codes printed somewhere, but one of them already "
                         "failed with 'code already used'."},
            ],
        },
    },
    {
        "key": "no_kb_match",
        "label": "Unsupported request (expects Needs agent review)",
        "ticket": {
            "id": 51950, "subject": "Invoice in Portuguese for hardware shipment", "status": "open",
            "requester_id": 9200,
            "comments": [
                {"id": 301, "author_id": 9200, "public": True, "created_at": "2026-11-12T13:00:00Z",
                 "body": "Our accounting team in Lisbon needs the invoice for the Ledger hardware bundle "
                         "shipment #A-7781 reissued in Portuguese with our VAT number PT509876543."},
            ],
        },
    },
]

_HANDBOOK = (
    "Wallet support handbook. Section 1: Wallet basics. Lace and Eternl are the supported wallets. Always confirm "
    "the customer's wallet name and version before troubleshooting. Never ask for seed phrases or private keys.\n\n"
    "Section 2: Transfers. A transfer is final once it has at least 15 confirmations. Agents check a transaction "
    "ID on the explorer for the asset's network: Cardano transactions (ADA) on cardanoscan.io, Midnight "
    "transactions (NIGHT) on the Midnight explorer. A transaction ID only exists on one network, so looking it up "
    "on both explorers tells you which asset was sent.\n\n"
    "Section 3: Exchanges. If the explorer shows the transfer confirmed to the exchange deposit address, the "
    "funds left the wallet and the exchange is responsible for crediting them. The customer must contact the "
    "exchange with the transaction ID. Some exchanges do not support NIGHT deposits yet; NIGHT sent to an "
    "unsupported exchange address can only be recovered by the exchange.\n\n"
    "Section 4: Escalation. Escalate to tier 2 when a transaction ID is not found on either explorer after 2 "
    "hours, or when the wallet shows a pending transaction for more than 24 hours. " * 1
)

SAMPLE_KB = [
    {"id": "kb-faq-redeem-night", "type": "faq", "priority": 1, "title": "How to redeem NIGHT from the Glacier Drop",
     "content": "To redeem NIGHT, open the claim portal, connect the wallet used for the claim (Lace or Eternl), "
                "and sign the redemption transaction. 'Signature rejected' usually means an outdated wallet: "
                "update the wallet, reconnect and sign again with the same address."},
    {"id": "kb-tn-transfer-not-received", "type": "tech_note", "priority": 1,
     "title": "Transfer to an exchange not received",
     "content": "When a customer reports that a transfer of ADA or NIGHT to an exchange has not arrived: "
                "1. Use the transaction ID the customer already supplied; do not ask for it again. "
                "2. Look it up on cardanoscan.io (ADA) and on the Midnight explorer (NIGHT). The network where it "
                "is found tells you which asset was sent. 3. If it is confirmed to the exchange deposit address, "
                "tell the customer the transfer completed on-chain and that the exchange must credit it; they "
                "should contact the exchange with the transaction ID. 4. If it is not found on either explorer "
                "after 2 hours, escalate to tier 2."},
    {"id": "kb-faq-2fa-reset", "type": "faq", "priority": 0, "title": "Reset two-factor authentication (2FA)",
     "content": "If a customer lost the device used for 2FA, they can sign in with one of their unused backup codes. "
                "Each backup code works once; a used code shows 'code already used'. If no unused backup codes "
                "remain, the agent starts an identity-verified 2FA reset from the admin console, which takes up to "
                "48 hours."},
    {"id": "kb-faq-email-change", "type": "faq", "priority": 0, "title": "Change the account email address",
     "content": "Customers change their email under Settings > Account. A confirmation link is sent to both the "
                "old and the new address."},
    {"id": "kb-sol-4821", "type": "faq", "priority": 0, "title": "ADA sent to Binance not credited",
     "url": "https://ican.zendesk.com/agent/tickets/4821",
     "tags": ["zendesk", "zendesk-ticket-4821", "zendesk-reviewed-solution"],
     "content": "Ticket description:\nI sent 400 ADA to my Binance account 1 day ago and it is still not credited. "
                "I gave you the tx hash already.\n\nReviewed solution:\nVerified the transaction on cardanoscan: "
                "confirmed to the Binance deposit address with 40+ confirmations. Told the customer the transfer "
                "completed on-chain and to open a Binance deposit inquiry with the tx hash. Binance credited it "
                "within 24 hours."},
    {"id": "kb-web-midnight-explorer", "type": "url", "priority": 0, "title": "Midnight explorer guide",
     "url": "https://docs.example.com/midnight/explorer",
     "content": "Use the Midnight explorer to look up NIGHT transactions by transaction ID. A confirmed transaction "
                "shows the destination address and the number of confirmations."},
    {"id": "kb-web-holidays", "type": "url", "priority": 0, "title": "Office holiday schedule",
     "url": "https://docs.example.com/company/holidays",
     "content": "The office is closed on public holidays. Support replies may be slower during the winter break."},
    {"id": "kb-doc-handbook", "type": "document", "priority": 0, "title": "Wallet support handbook.pdf",
     "filename": "Wallet support handbook.pdf", "content": _HANDBOOK},
]
