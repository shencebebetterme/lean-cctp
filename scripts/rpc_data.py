"""Parse selected direct CCTP transactions, headers and raw receipt logs.

The extractor works from calldata. Its reconstruction is a hypothesis until
the kernel checks it against every observed event, location and readback.
No provider, credentials or external chain state are accessed here.
"""
from __future__ import annotations

from collections import defaultdict
import re

from from_logs import APPROVAL, raw_bytes
from model import BURN, POSTING, RECEIPT, ROUTE, normalize
from verify import array, fields, integer, require


class Pending(Exception):
    """An observation has not arrived or needs additional blocks."""


KEY = dict(chainId=256, blockNumber=256, blockHash=-32, transactionHash=-32,
           transactionIndex=256, logIndex=256)
LINK = dict(order=64, transactionHash=-32, nonce=-32)
CONTRACTS = dict(sourceChainId=256, sourceTransmitter=-20, destinationTransmitter=-20,
                 sourceMinter=-20, sourceDepth=16, destinationDepth=16, destinationMinter=-20)
NATIVE = ("chainId", "anchor", "blocks", "receipts", "transactions", "decimals", "balances")
ZERO = "0x" + "00" * 20


def rpc_int(x):
    require(type(x) is str and re.fullmatch("0x(?:0|[1-9A-Fa-f][0-9a-fA-F]{0,63})", x),
            "noncanonical JSON-RPC quantity")
    return int(x, 16)


def data(x, n=32):
    return int.from_bytes(raw_bytes(x, n), "big")


def blob(x):
    return dict(size=len(x), value=int.from_bytes(x, "big"))


def octets(x):
    return x["value"].to_bytes(x["size"], "big")


def render(schema, value):
    return {k: v if schema[k] > 0 else f"0x{v:0{-2*schema[k]}x}" for k, v in value.items()}


def policy(doc):
    require(type(doc) is dict, "deployment object required")
    raw = dict(doc)
    raw.setdefault("destinationMinter", ZERO)
    raw.setdefault("links", [])
    fields(raw, "version", "route", *CONTRACTS, "links")
    integer(raw["version"], 1, 1)
    contracts = normalize(CONTRACTS, {k: raw[k] for k in CONTRACTS})
    return dict(route=normalize(ROUTE, raw["route"]), **contracts,
                links=[normalize(LINK, x) for x in array(raw["links"], maximum=16)])


def point(item, header=False):
    n, h = ("number", "hash") if header else ("blockNumber", "blockHash")
    if item is None or item[n] is None or item[h] is None:
        raise Pending("missing block number or hash")
    return dict(number=rpc_int(item[n]), hash=data(item[h]))


def header(item):
    return dict(point=point(item, True), parent=data(item["parentHash"]),
                transactions=[data(h) for h in array(item["transactions"], maximum=4096)])


def description(item, transaction=False):
    return dict(point=point(item), hash=data(item["hash" if transaction else "transactionHash"]),
                index=rpc_int(item["transactionIndex"]), sender=data(item["from"], 20),
                target=data(item["to"], 20))


def log_record(raw, chain_id):
    require(type(raw.get("removed", False)) is bool, "invalid log removal marker")
    key = dict(chainId=chain_id, blockNumber=rpc_int(raw["blockNumber"]),
               blockHash=data(raw["blockHash"]), transactionHash=data(raw["transactionHash"]),
               transactionIndex=rpc_int(raw["transactionIndex"]), logIndex=rpc_int(raw["logIndex"]))
    payload = raw_bytes(raw["data"])
    require(len(payload) <= 2048, "unsupported receipt event size")
    event = dict(emitter=data(raw["address"], 20), topics=[data(x) for x in array(raw["topics"], 0, 4)],
                 data=blob(payload))
    return dict(key=key, removed=raw.get("removed", False), event=event)


def call(tx, receipt, chain):
    # Typed transactions normally supply chainId. Ganache's legacy response
    # supplies only the standard EIP-155 v field. Never inspect a signing key.
    explicit = rpc_int(tx["chainId"]) if tx.get("chainId") is not None else None
    if rpc_int(tx.get("type", "0x0")) == 0 and tx.get("v") is not None:
        v = rpc_int(tx["v"])
        require(v >= 35, "unprotected legacy transaction")
        derived = (v - 35) // 2
        require(explicit is None or explicit == derived, "conflicting transaction chain IDs")
        explicit = derived
    require(explicit is not None, "transaction chain ID unavailable")
    calldata = raw_bytes(tx["input"])
    require(4 <= len(calldata) <= 2048, "unsupported calldata size")
    return dict(chainId=explicit, transaction=description(tx, True), receipt=description(receipt),
                value=rpc_int(tx["value"]), input=blob(calldata), status=rpc_int(receipt["status"]),
                logs=[log_record(x, chain) for x in array(receipt["logs"], maximum=12)])


def chain_data(doc, depth, side):
    fields(doc, *NATIVE)
    decimals = fields(doc["decimals"], "token", "blockHash", "result")
    branch = dict(chainId=rpc_int(doc["chainId"]), anchor=point(doc["anchor"], True),
                  blocks=[header(h) for h in array(doc["blocks"], maximum=64)],
                  decimalToken=data(decimals["token"], 20), decimalHash=data(decimals["blockHash"]),
                  precision=data(decimals["result"]))
    require(sum(len(b["transactions"]) for b in branch["blocks"]) <= 4096, "too many header slots")
    txs = array(doc["transactions"], maximum=16)
    receipts = array(doc["receipts"], maximum=16)
    require(len(receipts) <= len(txs), side + " receipt without a selected transaction")
    if (not txs or len(txs) != len(receipts) or
            any(x is None or x["blockHash"] is None or x["blockNumber"] is None
                or x["transactionIndex"] is None for x in txs + receipts)):
        raise Pending(side + " transaction or receipt not available")
    # Independent arrays can arrive in arbitrary provider order. Sort both by
    # canonical slot and hash, retaining duplicates for the proven rejection.
    def order(x, key):
        return rpc_int(x["blockNumber"]), rpc_int(x["transactionIndex"]), data(x[key])

    calls = [call(tx, r, branch["chainId"]) for tx, r in
             zip(sorted(txs, key=lambda t: order(t, "hash")),
                 sorted(receipts, key=lambda t: order(t, "transactionHash")), strict=True)]
    tip = branch["anchor"]["number"] + len(branch["blocks"])
    if any(c["transaction"]["point"]["number"] + depth > tip for c in calls):
        raise Pending(side + " requires more descendant blocks")
    return branch, calls


def holdings(rows):
    accounts = defaultdict(list)
    for row in array(rows, maximum=16 * 65):
        fields(row, "account", "token", "blockNumber", "blockHash", "result")
        accounts[data(row["account"], 20)].append(
            dict(point=point(row), token=data(row["token"], 20), amount=data(row["result"])))
    require(len(accounts) <= 16, "too many observed accounts")
    return [dict(account=account, reads=sorted(reads, key=lambda r: r["point"]["number"]))
            for account, reads in sorted(accounts.items())]


def word(n, width=32):
    return n.to_bytes(width, "big")


def business_id(links, field, key):
    possible = [x["order"] for x in links if x[field] == key]
    require(len(possible) == 1, f"need one plain-message link for {field}")
    return possible[0]


def outgoing(a, tx):
    raw, t = octets(tx["input"]), tx["transaction"]
    require(len(raw) >= 228 and raw[:4].hex() in ("779b432d", "8e0250ee"),
            "expected a direct depositForBurn or depositForBurnWithHook call")
    q, destination, to, token, restricted, cap, threshold = (
        int.from_bytes(raw[i:i+32], "big") for i in range(4, 228, 32))
    require(max(token, to, restricted) < 2**160 and max(destination, threshold) < 2**32,
            "non-EVM deposit fields")
    hook = (business_id(a["links"], "transactionHash", t["hash"]) if a["links"] else
            int.from_bytes(raw[292:300], "big"))
    route = a["route"]
    # The legacy proof uses the same 8-byte business label in both modes.
    # With plain messages this suffix is off-chain. ABI.lean removes exactly
    # eight bytes before comparison with the original MessageSent event.
    message = b"".join((word(1, 4), word(route["source"], 4), word(destination, 4), bytes(32),
                        word(route["sender"]), word(route["receiver"]), word(restricted),
                        word(threshold, 4), bytes(4), word(1, 4), word(token), word(to), word(q),
                        word(t["sender"]), word(cap), bytes(64), word(hook, 8)))
    burn = dict(message=int.from_bytes(message, "big"), order=hook, depositor=t["sender"],
                beneficiary=to, amount=q, maxFee=cap, minimum=threshold, caller=restricted, debit=q, destroyed=q)
    allowances = [l["event"]["data"]["value"] for l in tx["logs"]
                  if l["event"]["topics"][:1] == [int(APPROVAL, 16)] and l["event"]["data"]["size"] == 32]
    return dict(call=tx, burn=burn, allowance=allowances[0] if allowances else None)


def incoming(a, tx):
    raw, t = octets(tx["input"]), tx["transaction"]
    require(raw[:4].hex() == "57ecfd28" and len(raw) >= 516, "expected direct receiveMessage calldata")
    size = 376 if a["links"] else 384
    message = raw[100:100 + size]
    length = int.from_bytes(raw[484:516], "big")
    require(length <= 1040, "unsupported attestation length")
    attestation = blob(raw[516:516 + length])

    def get(i, n=32):
        return int.from_bytes(message[i:i+n], "big")

    nonce, recipient, amount, fee = get(12), get(184), get(216), get(312)
    require(max(get(44), recipient) < 2**160, "non-EVM receipt fields")
    if a["links"]:
        message += word(business_id(a["links"], "nonce", nonce), 8)
    net = max(0, amount - fee)
    # The legacy projection describes event-implied effects, not historical
    # state reads. Actual destination holder balances are checked separately.
    r = dict(message=int.from_bytes(message, "big"), block=t["point"]["number"], caller=t["sender"],
             source=get(4, 4), sender=get(44), nonce=nonce, finality=get(144, 4),
             body=get(148, 236), beneficiary=recipient, token=a["route"]["mintToken"],
             net=net, fee=fee, credit=net, collected=fee, issued=amount, before=0, after=1)
    i = int(a["destinationMinter"] != 0)
    # A missing payout cannot pass Incoming.OK, even if the journal is empty.
    key = tx["logs"][i]["key"] if i < len(tx["logs"]) else dict.fromkeys(KEY, 0)
    return dict(call=tx, receipt=r, attestation=attestation, payout=key)


def project(deployment, source, destination, journal):
    a = policy(deployment)
    src, burns = chain_data(source, a["sourceDepth"], "source")
    dst, mints = chain_data(destination, a["destinationDepth"], "destination")
    require(source["balances"] == [], "unexpected source balance rows")
    rows = []
    for item in array(journal, maximum=16):
        fields(item, "key", "posting")
        rows.append(dict(key=normalize(KEY, item["key"]), posting=normalize(POSTING, item["posting"])))
    out = [outgoing(a, c) for c in burns]
    inc = [incoming(a, c) for c in mints]
    normalized = dict(version=1, route=render(ROUTE, a["route"]),
                      burns=[render(BURN, x["burn"]) for x in out],
                      receipts=[render(RECEIPT, x["receipt"]) for x in inc], retries=[],
                      journal=[render(POSTING, item["posting"]) for item in rows])
    w = dict(policy=a, source=src, destination=dst, outgoing=out, incoming=inc,
             balances=holdings(destination["balances"]), journal=rows)
    return w, normalized
