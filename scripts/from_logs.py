"""Build a normalized trace from ABI logs, paired state reads and an independent journal."""

import argparse
import json
from pathlib import Path
import re

from model import ROUTE, normalize, parse
from verify import MAX_INPUT, _invalid_number, _object, _read, array, fields, integer, require


# Keccak-256 event topics. Source signatures are pinned by scripts/evm.mjs.
TRANSFER = "0xddf252ad1be2c89b69c2b068fc378daa952ba7f163c4a11628f55a4df523b3ef"
APPROVAL = "0x8c5be1e5ebec7d5bd14f71427d1e84f3dd0314c0f7b2291e5b200ac8c7c3b925"
SENT = "0x8c5261668696ce22758910d05bab8f186d6eb247ceac2af2e82c7dc17669b036"
DEPOSIT = "0x0c8c1cbdc5190613ebd485511d4e2812cfa45eecb79d845893331fedad5130a5"
RECEIVED = "0xff48c13eda96b1cceacc6b9edeedc9e9db9d6226afbc30146b720c19d3addb1c"
MINT = "0x50c55e915134d457debfa58eb6f4342956f8b0616d51a89a3659360178e1ab63"
ZERO = "0x" + "00" * 20


def raw_bytes(s, n=None):
    require(type(s) is str and re.fullmatch(r"0x(?:[a-fA-F0-9]{2})*", s), "hexadecimal bytes expected")
    require(n is None or len(s) == 2 + n * 2, f"expected {n} bytes")
    return bytes.fromhex(s[2:])


def number(word):
    return int.from_bytes(word, "big")


def address(word):
    require(len(word) in (20, 32) and not any(word[:-20]), "bad address padding")
    return "0x" + word[-20:].hex()


def uint(x):
    return integer(x, 0, (1 << 256) - 1)


def event(log, contract, signature, indexed, size, tail=None):
    """One canonical ABI event with at most one dynamic bytes argument at the end."""
    fields(log, "address", "topics", "data")
    require(address(raw_bytes(log["address"], 20)) == contract.lower(), "wrong log emitter")
    topics = array(log["topics"], indexed + 1, indexed + 1)
    require(topics[0] == signature, "wrong topic or event order")
    payload = raw_bytes(log["data"])
    end = 32 * size
    words = [payload[i:i + 32] for i in range(0, end, 32)]
    if tail is None:
        require(len(payload) == end, "unexpected fixed ABI length")
    else:
        start = end + 32
        pad = (-tail) % 32
        require(len(payload) == start + tail + pad and number(words.pop()) == end and
                number(payload[end:start]) == tail and not any(payload[start + tail:]),
                "noncanonical dynamic ABI data")
        words.append(payload[start:start + tail])
    return [raw_bytes(x, 32) for x in topics[1:]], words


def transfer(log, token):
    (payer, beneficiary), (amount,) = event(log, token, TRANSFER, 2, 1)
    return address(payer), address(beneficiary), number(amount)


def burn(calls, tx):
    fields(tx, "payer", "before", "after", "logs")
    a = calls["route"]
    token = a["burnToken"].lower()
    payer = address(raw_bytes(tx["payer"], 20))
    minter = address(raw_bytes(calls["sourceMinter"], 20))
    before, after = (fields(tx[k], "user", "supply") for k in ("before", "after"))
    logs = array(tx["logs"], 4, 5)
    if len(logs) == 5:
        (owner, spender), _ = event(logs[1], token, APPROVAL, 2, 1)
        require((address(owner), address(spender)) == (payer, a["sender"].lower()), "approval parties")
    _, (message,) = event(logs[-2], calls["sourceTransmitter"], SENT, 0, 1, 384)
    (asset, sender, minimum), details = event(logs[-1], a["sender"], DEPOSIT, 3, 7, 8)
    amount, to, destination, receiver, caller, cap, hook = details
    require((address(asset), address(sender), number(destination), address(receiver)) ==
            (token, payer, a["destination"], a["receiver"].lower()), "burn route")
    require(transfer(logs[0], token) == (payer, minter, number(amount)) and
            transfer(logs[-3], token) == (minter, ZERO, number(amount)), "transfer or destruction")
    return dict(message="0x" + message.hex(), order=number(hook), depositor=payer,
                beneficiary=address(to), amount=number(amount), maxFee=number(cap),
                minimum=number(minimum), caller=address(caller),
                debit=uint(before["user"]) - uint(after["user"]),
                destroyed=uint(before["supply"]) - uint(after["supply"]))


def effects(tx):
    before, after = (fields(tx[k], "user", "fees", "supply", "used") for k in ("before", "after"))
    return dict(credit=uint(after["user"]) - uint(before["user"]),
                collected=uint(after["fees"]) - uint(before["fees"]),
                issued=uint(after["supply"]) - uint(before["supply"]),
                before=before["used"], after=after["used"])


def receive(calls, tx):
    fields(tx, "message", "beneficiary", "before", "after", "logs", "block", "caller")
    a = calls["route"]
    token = a["mintToken"].lower()
    user = address(raw_bytes(tx["beneficiary"], 20))
    logs = array(tx["logs"], 3, 4)
    (to, asset), (net, fee) = event(logs[-2], a["receiver"], MINT, 2, 2)
    (caller, nonce, finality), (src, sender, body) = event(
        logs[-1], calls["destinationTransmitter"], RECEIVED, 3, 3, 236)
    require(address(raw_bytes(tx["caller"], 20)) == address(caller), "caller mismatch")
    require((address(to), address(asset)) == (user, token), "destination mint parties")
    expected = [(ZERO, user, number(net))]
    if number(fee):
        expected.append((ZERO, a["feeRecipient"].lower(), number(fee)))
    require([transfer(log, token) for log in logs[:-2]] == expected, "mint transfer events")
    return dict(message=tx["message"], block=tx["block"], caller=address(caller),
                source=number(src), sender=address(sender), nonce="0x" + nonce.hex(),
                finality=number(finality), body="0x" + body.hex(), beneficiary=user, token=token,
                net=number(net), fee=number(fee), **effects(tx))


def retry(tx, receipts):
    fields(tx, "message", "beneficiary", "before", "after", "logs", "revertData")
    user = address(raw_bytes(tx["beneficiary"], 20))
    require(any(r["message"] == tx["message"] and user == r["beneficiary"] for r in receipts),
            "unknown retry")
    msg = b"Nonce already used"
    expected = bytes.fromhex("08c379a0") + (32).to_bytes(32, "big") + len(msg).to_bytes(32, "big")
    require(raw_bytes(tx["revertData"]) == expected + msg.ljust(32, b"\0"), "different replay outcome")
    return dict(message=tx["message"], reason=msg.decode(), logs=len(array(tx["logs"], maximum=0)),
                **effects(tx))


def extract(calls, journal):
    fields(calls, "version", "route", "sourceTransmitter", "destinationTransmitter", "sourceMinter",
           "burns", "receipts", "retries")
    integer(calls["version"], 1, 1)
    normalize(ROUTE, calls["route"])
    for key in ("sourceTransmitter", "destinationTransmitter", "sourceMinter"):
        require(any(raw_bytes(calls[key], 20)), "zero contract")
    burns = [burn(calls, tx) for tx in array(calls["burns"], maximum=16)]
    receipts = [receive(calls, tx) for tx in array(calls["receipts"], maximum=16)]
    retries = [retry(tx, receipts) for tx in array(calls["retries"], maximum=16)]
    result = dict(version=1, route=calls["route"], burns=burns, receipts=receipts,
                  retries=retries, journal=journal)
    parse(result)
    return result


def read(path):
    return json.loads(_read(path, MAX_INPUT).decode("utf-8"), object_pairs_hook=_object,
                      parse_constant=_invalid_number, parse_float=_invalid_number)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("calls", type=Path)
    parser.add_argument("journal", type=Path)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    try:
        result = extract(read(args.calls), read(args.journal))
        with args.output.open("xb") as f:
            f.write((json.dumps(result, indent=2) + "\n").encode())
    except (OSError, ValueError, TypeError, KeyError, IndexError, RecursionError) as error:
        parser.error(str(error))


if __name__ == "__main__":
    main()
