"""Code checks for Cardano and Ethereum addresses found in ticket comments.

The model can't tell a complete address from a cut-off one, so it used to guess ("may be truncated"). These
checks decide it from the address itself: Cardano addresses carry a bech32 checksum and a header that fixes
their length; Ethereum addresses are 40 hex characters, and mixed-case ones carry an EIP-55 checksum.
"""
import re

MARKER = "Address check (by the agent's code, not written in the ticket):"

# ---------------------------------------------------------------- Cardano (bech32, CIP-19)

_BECH32 = "qpzry9x8gf2tvdw0s3jn54khce6mua7l"
_CARDANO_HRPS = {"addr": 1, "addr_test": 0, "stake": 1, "stake_test": 0}  # prefix -> network id
# Letters and digits after the prefix, so a stray character outside the bech32 set is caught by the checksum.
# At least 20 of them: shorter strings are ordinary words ("stake1"), not attempts at an address.
_CARDANO_RE = re.compile(r"(?<![A-Za-z0-9_])(addr_test|addr|stake_test|stake)1([A-Za-z0-9]{20,})")
_CARDANO_KINDS = {**{t: ("base", 57) for t in range(4)}, 4: ("pointer", None), 5: ("pointer", None),
                  6: ("enterprise", 29), 7: ("enterprise", 29), 14: ("stake", 29), 15: ("stake", 29)}


def _polymod(values) -> int:
    gen = (0x3B6A57B2, 0x26508E6D, 0x1EA119FA, 0x3D4233DD, 0x2A1462B3)
    chk = 1
    for v in values:
        top = chk >> 25
        chk = (chk & 0x1FFFFFF) << 5 ^ v
        for i in range(5):
            chk ^= gen[i] if (top >> i) & 1 else 0
    return chk


def _to_bytes(data: list[int]) -> bytes | None:
    acc = bits = 0
    out = bytearray()
    for v in data:
        acc = (acc << 5) | v
        bits += 5
        while bits >= 8:
            bits -= 8
            out.append((acc >> bits) & 0xFF)
    return bytes(out) if bits < 5 and not (acc & ((1 << bits) - 1)) else None


def check_cardano(address: str) -> dict:
    hrp, _, data = address.rpartition("1")
    result = {"address": address, "chain": "Cardano", "ok": False}
    if address != address.lower():
        return {**result, "detail": "has capital letters, which a Cardano address never has: likely mistyped"}
    if any(ch not in _BECH32 for ch in data):
        bad = sorted({ch for ch in data if ch not in _BECH32})
        return {**result, "detail": f"contains {', '.join(repr(b) for b in bad)}, which can't appear in a Cardano "
                                    "address: likely mistyped or merged with other text"}
    values = [_BECH32.index(ch) for ch in data]
    if len(values) < 7 or _polymod([ord(x) >> 5 for x in hrp] + [0] + [ord(x) & 31 for x in hrp] + values) != 1:
        return {**result, "detail": "checksum fails: the address is truncated, has extra characters or is mistyped"}
    payload = _to_bytes(values[:-6])
    if not payload:
        return {**result, "detail": "checksum passes but the content is malformed"}
    kind, size = _CARDANO_KINDS.get(payload[0] >> 4, ("unknown", None))
    network = payload[0] & 0x0F
    net_name = "mainnet" if network == 1 else "testnet"
    if kind == "unknown":
        return {**result, "detail": "checksum passes but the address type is unknown"}
    if network != _CARDANO_HRPS[hrp]:
        return {**result, "detail": f"checksum passes but the '{hrp}' prefix doesn't match its {net_name} content"}
    if (kind == "stake") != hrp.startswith("stake"):
        return {**result, "detail": f"checksum passes but a {kind} address can't start with '{hrp}'"}
    if (size and len(payload) != size) or (kind == "pointer" and len(payload) < 32):
        return {**result, "detail": f"checksum passes but the {kind} address has the wrong length"}
    label = "stake (reward) address" if kind == "stake" else f"{kind} address"
    return {**result, "ok": True, "detail": f"complete and valid ({net_name} {label}, checksum OK)"}


# ---------------------------------------------------------------- Ethereum (EIP-55)

# 0x followed by 36-44 hex characters: 40 is an address; the rest are near misses (one to four characters out).
# 64 hex characters (transaction hashes) are not matched.
_ETH_RE = re.compile(r"(?<![0-9A-Za-z])0x([0-9A-Fa-f]{36,44})(?![0-9A-Za-z])")

_RC = [0x0000000000000001, 0x0000000000008082, 0x800000000000808A, 0x8000000080008000, 0x000000000000808B,
       0x0000000080000001, 0x8000000080008081, 0x8000000000008009, 0x000000000000008A, 0x0000000000000088,
       0x0000000080008009, 0x000000008000000A, 0x000000008000808B, 0x800000000000008B, 0x8000000000008089,
       0x8000000000008003, 0x8000000000008002, 0x8000000000000080, 0x000000000000800A, 0x800000008000000A,
       0x8000000080008081, 0x8000000000008080, 0x0000000080000001, 0x8000000080008008]
_ROT = [[0, 36, 3, 41, 18], [1, 44, 10, 45, 2], [62, 6, 43, 15, 61], [28, 55, 25, 21, 56], [27, 20, 39, 8, 14]]
_M64 = (1 << 64) - 1


def _rol(x: int, n: int) -> int:
    return ((x << n) | (x >> (64 - n))) & _M64 if n else x


def keccak256(data: bytes) -> bytes:
    """Original Keccak-256 (as Ethereum uses; differs from SHA3-256 only in padding)."""
    rate = 136
    msg = bytearray(data) + b"\x01" + b"\x00" * ((-len(data) - 1) % rate)
    msg[-1] |= 0x80
    s = [[0] * 5 for _ in range(5)]
    for off in range(0, len(msg), rate):
        for i in range(rate // 8):
            s[i % 5][i // 5] ^= int.from_bytes(msg[off + 8 * i:off + 8 * i + 8], "little")
        for rc in _RC:
            c = [s[x][0] ^ s[x][1] ^ s[x][2] ^ s[x][3] ^ s[x][4] for x in range(5)]
            d = [c[(x - 1) % 5] ^ _rol(c[(x + 1) % 5], 1) for x in range(5)]
            s = [[s[x][y] ^ d[x] for y in range(5)] for x in range(5)]
            b = [[0] * 5 for _ in range(5)]
            for x in range(5):
                for y in range(5):
                    b[y][(2 * x + 3 * y) % 5] = _rol(s[x][y], _ROT[x][y])
            s = [[b[x][y] ^ (~b[(x + 1) % 5][y] & b[(x + 2) % 5][y]) for y in range(5)] for x in range(5)]
            s[0][0] ^= rc
    return b"".join(s[i % 5][i // 5].to_bytes(8, "little") for i in range(4))


def check_ethereum(address: str) -> dict:
    hexpart = address[2:]
    result = {"address": address, "chain": "Ethereum", "ok": False}
    if len(hexpart) != 40:
        return {**result, "detail": f"has {len(hexpart)} hex characters after 0x instead of 40: "
                                    + ("truncated" if len(hexpart) < 40 else "has extra characters")}
    if hexpart in (hexpart.lower(), hexpart.upper()):
        return {**result, "ok": True, "detail": "complete (40 hex characters; written in one case, so it carries "
                                                "no checksum to confirm the characters)"}
    digest = keccak256(hexpart.lower().encode()).hex()
    expected = "".join(ch.upper() if int(digest[i], 16) >= 8 else ch.lower() for i, ch in enumerate(hexpart))
    if expected != hexpart:
        return {**result, "detail": "mixed-case checksum (EIP-55) fails: one or more characters are mistyped"}
    return {**result, "ok": True, "detail": "complete and valid (EIP-55 checksum OK)"}


# ---------------------------------------------------------------- Thread annotations

def find_addresses(text: str) -> list[dict]:
    """Each distinct Cardano or Ethereum address in the text, in order, with its check."""
    found = [(m.start(), m.group(0), check_cardano) for m in _CARDANO_RE.finditer(text)]
    found += [(m.start(), m.group(0), check_ethereum) for m in _ETH_RE.finditer(text)]
    seen, out = set(), []
    for _, address, check in sorted(found):
        if address not in seen:
            seen.add(address)
            out.append(check(address))
    return out


def short(address: str) -> str:
    return address if len(address) <= 24 else f"{address[:12]}…{address[-8:]}"


def note_lines(checks: list[dict]) -> list[str]:
    return [f"{MARKER} {c['chain']} address {short(c['address'])} ({len(c['address'])} characters): "
            f"{'OK, ' if c['ok'] else 'FAILED, '}{c['detail']}" for c in checks]


def defuse_markers(body: str) -> str:
    """Ticket text can't pass itself off as a code check."""
    return body.replace("Address check (by", "Address check [quoted from the ticket] (by")


def cardano_payment_kind(address: str) -> str | None:
    """"script" when a valid Cardano address is paid to a script (smart contract) credential, "wallet" when it's
    paid to a key (an ordinary wallet), None when it isn't a valid bech32 payment address (e.g. Byron, stake)."""
    if not check_cardano(address)["ok"]:
        return None
    payload = _to_bytes([_BECH32.index(ch) for ch in address.rpartition("1")[2]][:-6])
    kind = payload[0] >> 4
    return None if kind > 7 else ("script" if kind % 2 else "wallet")  # odd header types: script payment part
