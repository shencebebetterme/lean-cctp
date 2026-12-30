"""Bounded offline input for direct, unhooked GET /v2/messages exports."""
from __future__ import annotations

from collections import defaultdict
import re

from audit import load
from from_logs import address, raw_bytes
from model import normalize
from rpc_data import LINK, Pending, blob, data, policy, render
from verify import MAX_INPUT, array, fields, integer, require

ORDER = dict(order=64, transactionHash=-32, depositor=-20, maxFee=256,
             beneficiary=-20, net=256, chainId=256, token=-20)
REQUEST = re.compile(r"/v2/messages/(0|[1-9][0-9]{0,9})\?transactionHash=(0x[0-9a-fA-F]{64})")
BASENAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,95}\.json")
ORIGINS = ("synthetic-local", "iris-api.circle.com", "iris-api-sandbox.circle.com")
MESSAGE = {"message", "eventNonce", "attestation", "decodedMessage", "cctpVersion", "status",
           "delayReason", "forwardState", "forwardTxHash", "destinationMintTxHash"}
HEADER = ("version", "sourceDomain", "destinationDomain", "nonce", "sender", "recipient",
          "destinationCaller", "minFinalityThreshold", "finalityThresholdExecuted", "messageBody")
BODY = ("version", "burnToken", "mintRecipient", "amount", "messageSender", "maxFee",
        "feeExecuted", "expirationBlock", "hookData")
ADDRESSES = {"sender", "recipient", "destinationCaller", "burnToken", "mintRecipient", "messageSender"}
# Sole whitelist for the Lean Field constructors embedded in generated terms.
SELECTORS = set(HEADER).union(BODY, {"bodyVersion", "hookLength"}) - {"hookData"}


def number(x):
    require(type(x) is str and re.fullmatch("0|[1-9][0-9]{0,77}", x), "expected a decimal string")
    return integer(int(x), 0, 2**256 - 1)


def nonce(x):
    return data(x) if type(x) is str and x.startswith("0x") else number(x)


def disclosures(item):
    """Optional API views are redundant and never the authority for links."""
    decoded = item["decodedMessage"] if item.get("decodedMessage") is not None else {}
    require(type(decoded) is dict and decoded.keys() <= set(HEADER) | {"decodedMessageBody"},
            "unknown decoded header")
    body = decoded.get("decodedMessageBody")
    if body is None:
        body = {}
    require(type(body) is dict and body.keys() <= set(BODY), "unknown decoded burn field")
    claims = []
    for raw, names in [(decoded, HEADER), (body, BODY)]:
        for name in names:
            if name not in raw or raw[name] is None:
                continue
            x = raw[name]
            if name in ADDRESSES:
                value = int(address(raw_bytes(x)), 16)
            elif name == "nonce":
                value = nonce(x)
            elif name == "messageBody":
                value = data(x, 228)
            elif name == "hookData":
                value = 0 if x == "" else len(raw_bytes(x))
                name = "hookLength"
            elif name == "version":
                value = integer(x, 0, 2**32 - 1) if type(x) is int else number(x)
                if names is BODY:
                    name = "bodyVersion"
            else:
                value = number(x)
            claims.append((name, value))
    return claims


def observation(status, domain, tx_hash, doc):
    if status == 404:
        require(type(doc) is dict and not doc.get("messages"), "unexpected 404 payload")
        return None
    require(status == 200, "unsupported HTTP status")
    require(type(doc) is dict and doc.keys() <= {"sourceTxHash", "messages"}, "invalid response")
    rows = array(doc["messages"], maximum=1)
    if not rows:
        if "sourceTxHash" in doc:
            require(data(doc["sourceTxHash"]) == tx_hash, "empty result for another transaction")
        return None
    item = rows[0]
    require(type(item) is dict and item.keys() <= MESSAGE, "unknown CCTP message field")
    if item["status"] in ("pending", "pending_confirmations"):
        if "sourceTxHash" in doc:
            require(data(doc["sourceTxHash"]) == tx_hash, "pending result for another transaction")
        require(item.get("attestation") in (None, "PENDING", "0x") and item.get("message") in (None, "0x"),
                "unexpected payload for pending observation")
        return None
    require(item["status"] == "complete", "unknown attestation status")
    require(item.get("forwardState") in (None, "COMPLETE"), "unsupported forwarding state")
    require(item.get("delayReason") in (None, "insufficient_fee", "amount_above_max",
                                        "insufficient_allowance_available"), "unknown delay reason")
    attestation = raw_bytes(item["attestation"])
    require(len(attestation) <= 1040, "attestation too large")
    hashes = [data(item[k]) for k in ("forwardTxHash", "destinationMintTxHash") if item.get(k) is not None]
    return dict(httpStatus=status, requestDomain=domain, requestHash=tx_hash, sourceTxHash=data(doc["sourceTxHash"]),
                cctpVersion=integer(item["cctpVersion"], 1, 2), complete=item["status"] == "complete",
                eventNonce=nonce(item["eventNonce"]), message=blob(raw_bytes(item["message"], 376)),
                attestation=blob(attestation), decoded=disclosures(item), mintHashes=hashes)


def archive(directory):
    require(directory.is_dir() and not directory.is_symlink(), "expected a response directory")
    manifest = directory / "manifest.json"
    require(not manifest.is_symlink(), "symlinked manifest")
    cfg, meta = load(manifest)
    fields(cfg, "version", "origin", "requests")
    integer(cfg["version"], 1, 1)
    require(cfg["origin"] in ORIGINS, "unknown export origin")
    ids = {manifest.name: meta}
    records, files, last = [], [], {}
    total = meta["bytes"]
    for req in array(cfg["requests"], maximum=64):
        fields(req, "method", "path", "httpStatus", "file")
        require(req["method"] == "GET" and type(req["path"]) is str, "expected a GET observation")
        match = REQUEST.fullmatch(req["path"])
        require(match, "expected the transactionHash query of /v2/messages")
        domain = integer(int(match[1]), 0, 2**32 - 1)
        tx_hash = data(match[2])
        name = req["file"]
        require(type(name) is str and BASENAME.fullmatch(name) and name not in ids, "invalid response file")
        path = directory / name
        require(not path.is_symlink(), "symlinked response")
        doc, ids[name] = load(path)
        total += ids[name]["bytes"]
        require(total <= MAX_INPUT, "response archive exceeds 4 MiB")
        row = observation(integer(req["httpStatus"], 100, 599), domain, tx_hash, doc)
        last[domain, tx_hash] = row is not None
        if row is not None:
            records.append(row)
            files.append(name)
    require({p.name for p in directory.iterdir()} == ids.keys(), "unlisted archive files")
    return cfg["origin"], ids, records, files, last


def propose(registration, order_doc, records, last):
    """Only propose the map. Lean must check every revision and both chains."""
    require(type(registration) is dict and "links" not in registration, "omit manual links from registration")
    domain = policy(registration)["route"]["source"]
    orders = [normalize(ORDER, row) for row in array(order_doc, 1, 16)]
    requested = {(domain, o["transactionHash"]) for o in orders}
    require(last.keys() <= requested, "unexpected request domain or source transaction")
    if last.keys() != requested or not all(last.values()):
        raise Pending("missing or pending last GET for a merchant burn")
    nonces = defaultdict(set)
    for r in records:
        # Take all 32 nonce bytes from the native message, never the API
        # display string, the order sequence or the destination journal.
        n = (r["message"]["value"] >> (8 * (376 - 44))) % (1 << 256)
        nonces[r["requestHash"]].add(n)
    links = []
    for o in sorted(orders, key=lambda row: row["order"]):
        tx_hash = o["transactionHash"]
        require(len(nonces[tx_hash]) == 1, "ambiguous native nonce across completed revisions")
        row = dict(order=o["order"], transactionHash=tx_hash, nonce=next(iter(nonces[tx_hash])))
        links.append(render(LINK, row))
    return {**registration, "links": links}, orders
