"""Check a pair of exported JSON-RPC branches and a keyed CCTP credit ledger.

Exit 0 accepted, 1 proved invalid, 2 malformed/unsupported input or failed
verification, 3 incomplete/pending evidence. No network or signer is used.
"""
from __future__ import annotations

import argparse
from collections import Counter
from hashlib import sha256
import json
from pathlib import Path
import subprocess

from audit import compare, load, run_local
from from_logs import APPROVAL, DEPOSIT, MINT, RECEIVED, SENT, TRANSFER
from model import POSTING, issue, parse
from rpc_data import KEY, Pending, blob, octets, project, render, word
from verify import MAX_PROOF, require

FIAT_BURN = "0xcc16f5dbb4873280815c1ee09dbd06736cffcc184412cf7a71a0fdb75d397ca5"
FIAT_MINT = "0xab8530f87dc9b59234c4623bf917212bb2536d647574c8e7e5da92c2ede0c9f8"
NAMES = ("deployment", "source", "destination", "journal")


def event(contract, topic, indexed, data):
    return dict(emitter=contract, topics=[int(topic, 16), *indexed], data=blob(data))


def transfer(asset, src, dst, amount):
    return event(asset, TRANSFER, (src, dst), word(amount))


def words(*numbers):
    return b"".join(word(n) for n in numbers)


def dynamic(raw):
    return word(len(raw)) + raw + bytes(-len(raw) % 32)


def branch_ok(b, chain, token):
    start = b["anchor"]
    hashes = {start["hash"]}
    prev = start
    for h in b["blocks"]:
        p = h["point"]
        if (p["number"] != prev["number"] + 1 or h["parent"] != prev["hash"] or
                not p["hash"] or p["hash"] in hashes):
            return False
        hashes.add(p["hash"])
        prev = p
    return (b["chainId"] == chain and start["hash"] > 0 and b["decimalToken"] == token
            and b["decimalHash"] == start["hash"] and b["precision"] == 6)


def deployment_ok(w):
    a = w["policy"]
    r = a["route"]
    src = (a["sourceTransmitter"], a["sourceMinter"], r["sender"], r["burnToken"])
    dst = (a["destinationTransmitter"], a["destinationMinter"], r["receiver"], r["mintToken"])
    return (0 < a["sourceChainId"] != r["destinationChainId"] and
            min(a["sourceTransmitter"], a["destinationTransmitter"], a["sourceMinter"]) > 0 and
            len(set(src)) == len(set(dst)) == 4 and min(a["sourceDepth"], a["destinationDepth"]) > 0 and
            branch_ok(w["source"], a["sourceChainId"], r["burnToken"]) and
            branch_ok(w["destination"], r["destinationChainId"], r["mintToken"]))


def unique(rows):
    txs = [x["call"]["transaction"]["hash"] for x in rows]
    slots = [(l["key"]["blockHash"], l["key"]["logIndex"]) for x in rows for l in x["call"]["logs"]]
    if len(txs) != len(set(txs)) or len(slots) != len(set(slots)):
        return False
    for i, row in enumerate(rows):
        p = row["call"]
        earlier = p["transaction"]
        after = (p["logs"][0]["key"]["logIndex"] if p["logs"] else 0) + len(p["logs"])
        for other in rows[i+1:]:
            q = other["call"]
            later = q["transaction"]
            if earlier["point"]["number"] < later["point"]["number"]:
                continue
            first = q["logs"][0]["key"]["logIndex"] if q["logs"] else 0
            gap = later["index"] - earlier["index"]
            if earlier["point"] != later["point"] or gap <= 0 or after > first or (gap == 1 and after != first):
                return False
    return True


def included(c, b, depth, sender, target):
    tx = c["transaction"]
    slot, p = tx["index"], tx["point"]
    count = sum(h["transactions"].count(tx["hash"]) for h in b["blocks"])
    seen = any(h["point"] == p and slot < len(h["transactions"]) and h["transactions"][slot] == tx["hash"]
               for h in b["blocks"])
    first = c["logs"][0]["key"]["logIndex"] if c["logs"] else 0
    positions = all(not l["removed"] and
                    l["key"] == dict(chainId=b["chainId"], blockNumber=p["number"], blockHash=p["hash"],
                                     transactionHash=tx["hash"], transactionIndex=slot, logIndex=first+i)
                    for i, l in enumerate(c["logs"]))
    return (count == 1 and seen and positions and (slot > 0 or first == 0) and c["chainId"] == b["chainId"]
            and tx["hash"] != 0 and tx == c["receipt"] and c["value"] == 0 and c["status"] == 1
            and tx["sender"] == sender and tx["target"] == target
            and p["number"] + depth <= b["anchor"]["number"] + len(b["blocks"]))


def burn_ok(w, x):
    a, tx, b = w["policy"], x["call"], x["burn"]
    r = a["route"]
    token, src, dst, minter = r["burnToken"], b["depositor"], b["beneficiary"], a["sourceMinter"]
    q = b["amount"]
    hook = b"" if a["links"] else word(b["order"], 8)
    expected = words(q, r["destination"], dst, token, b["caller"], b["maxFee"], b["minimum"])
    if hook:
        expected = bytes.fromhex("779b432d") + expected + word(256) + dynamic(hook)
    else:
        expected = bytes.fromhex("8e0250ee") + expected
    msg = word(b["message"], 384)[:376 + len(hook)]
    events = [transfer(token, src, minter, q)]
    if x["allowance"] is not None:
        events.append(event(token, APPROVAL, (src, r["sender"]), word(x["allowance"])))
    if a["destinationMinter"]:
        events.append(event(token, FIAT_BURN, (minter,), word(q)))
    events.append(transfer(token, minter, 0, q))
    events.append(event(a["sourceTransmitter"], SENT, (), word(32) + dynamic(msg)))
    fields = words(q, dst, r["destination"], r["receiver"], b["caller"], b["maxFee"], 224)
    events.append(event(r["sender"], DEPOSIT, (token, src, b["minimum"]), fields + dynamic(hook)))
    return (included(tx, w["source"], a["sourceDepth"], src, r["sender"]) and
            octets(tx["input"]) == expected and [l["event"] for l in tx["logs"]] == events)


def credit(a, item):
    m = item["receipt"]
    posting = dict(order=m["message"] % (1 << 64), nonce=m["nonce"], beneficiary=m["beneficiary"],
                   net=m["net"], chainId=a["route"]["destinationChainId"], token=m["token"])
    return dict(key=item["payout"], posting=posting)


def mint_ok(w, x):
    a, tx, m = w["policy"], x["call"], x["receipt"]
    r = a["route"]
    token, receiver, minter = r["mintToken"], m["beneficiary"], a["destinationMinter"]
    events = []
    amounts = [(receiver, m["net"])]
    if m["fee"]:
        amounts.append((r["feeRecipient"], m["fee"]))
    for account, amount in amounts:
        if minter:
            events.append(event(token, FIAT_MINT, (minter, account), word(amount)))
        events.append(transfer(token, 0, account, amount))
    events.append(event(r["receiver"], MINT, (receiver, m["token"]), words(m["net"], m["fee"])))
    msg = word(m["message"], 384)[:376 if a["links"] else 384]
    body = word(m["body"], 236)[:228 if a["links"] else 236]
    events.append(event(a["destinationTransmitter"], RECEIVED, (m["caller"], m["nonce"], m["finality"]),
                        words(m["source"], m["sender"], 96) + dynamic(body)))
    sig = octets(x["attestation"])
    expected = bytes.fromhex("57ecfd28") + words(64, 480) + dynamic(msg) + dynamic(sig)
    payout = dict(key=x["payout"], removed=False, event=transfer(m["token"], 0, receiver, m["net"]))
    return (included(tx, w["destination"], a["destinationDepth"], m["caller"], a["destinationTransmitter"])
            and m["block"] == tx["transaction"]["point"]["number"] and len(sig) > 0 and len(sig) % 65 == 0
            and octets(tx["input"]) == expected and [l["event"] for l in tx["logs"]] == events
            and tx["logs"][int(bool(minter))] == payout)


def covered(w, credits):
    points = [w["destination"]["anchor"]] + [h["point"] for h in w["destination"]["blocks"]]
    if {c["posting"]["beneficiary"] for c in credits} != {a["account"] for a in w["balances"]}:
        return False
    for a in w["balances"]:
        reads = a["reads"]
        if [r["point"] for r in reads] != points:
            return False
        for r in reads:
            due = sum(c["posting"]["net"] for c in credits if c["posting"]["beneficiary"] == a["account"]
                      and c["key"]["blockNumber"] <= r["point"]["number"])
            if (r["token"] != w["policy"]["route"]["mintToken"] or
                    r["amount"] != reads[0]["amount"] + due):
                return False
    return True


def linked(w, credits):
    links = w["policy"]["links"]
    return not links or (
        Counter((l["order"], l["transactionHash"]) for l in links) ==
        Counter((x["burn"]["order"], x["call"]["transaction"]["hash"]) for x in w["outgoing"]) and
        Counter((l["order"], l["nonce"]) for l in links) ==
        Counter((x["posting"]["order"], x["posting"]["nonce"]) for x in credits))


def row(c):
    return tuple(c["key"].values()), tuple(c["posting"].values())


def evaluate(w, trace, accepted):
    credits = [credit(w["policy"], x) for x in w["incoming"]]
    projected = dict(route=w["policy"]["route"], burns=[x["burn"] for x in w["outgoing"]],
                     receipts=[x["receipt"] for x in w["incoming"]], retries=[],
                     journal=[x["posting"] for x in w["journal"]])
    checks = dict(deployment=deployment_ok(w), projection=projected == parse(trace),
                  links=linked(w, credits), sourceUnique=unique(w["outgoing"]),
                  destinationUnique=unique(w["incoming"]), burns=all(burn_ok(w, b) for b in w["outgoing"]),
                  mints=all(mint_ok(w, m) for m in w["incoming"]),
                  creditKeys=len({row(c)[0] for c in credits}) == len(credits),
                  journal=Counter(map(row, credits)) == Counter(map(row, w["journal"])),
                  balances=covered(w, credits), bridge=accepted)
    return credits, checks


def literal(x):
    if type(x) is dict:
        parts = []
        for k, v in x.items():
            if k == "allowance":
                parts.append("none" if v is None else "(some " + literal(v) + ")")
            else:
                parts.append(literal(v))
        return "⟨" + ", ".join(parts) + "⟩"
    if type(x) is list:
        return "[" + ", ".join(map(literal, x)) + "]"
    if type(x) is bool:
        return str(x).lower()
    require(type(x) is int and x >= 0, "invalid Lean numeral")
    return hex(x) if x.bit_length() > 80 else str(x)


def encoded(value):
    return (json.dumps(value, indent=2, allow_nan=False) + "\n").encode()


def digest(raw):
    return sha256(raw).hexdigest()


def proof(legacy, w, ids, credits, checks):
    source = legacy + f"""
-- rpc-inputs-sha256 {digest(encoded(ids))}
namespace RPCReplay
open CCTP.RPC
set_option maxRecDepth 65536
set_option maxHeartbeats 80000000

def sample : Window := ⟨{", ".join(literal(x) for x in w.values())}, Replay.sample⟩

theorem projection : sample.trace = Replay.sample := rfl

theorem diagnostics : checks sample = {literal(list(checks.values()))} := by decide +kernel

theorem records : sample.credits = {literal(credits)} := by decide +kernel

"""
    if all(checks.values()):
        source += """theorem checked : check sample = true := by decide +kernel

theorem result : Valid sample := sound checked
"""
    else:
        source += """theorem rejected : check sample = false := by decide +kernel

theorem refuted : ¬ Valid sample :=
  fun h => Bool.false_ne_true (rejected.symm.trans (complete h))
"""
    return (source + "\nend RPCReplay\n").encode()


def build(paths):
    documents, ids = [], {}
    for name, path in zip(NAMES, paths, strict=True):
        document, info = load(path)
        documents.append(document)
        ids[name] = info
    w, trace = project(*documents)
    business, legacy = issue(trace)
    credits, checks = evaluate(w, trace, business["accepted"])
    source = proof(legacy, w, ids, credits, checks)
    require(len(source) <= MAX_PROOF, "proof too large")
    exports = [dict(posting=render(POSTING, c["posting"]), key=render(KEY, c["key"])) for c in credits]
    files = {"trace.json": encoded(trace), "credits.json": encoded(exports), "Proof.lean": source}
    report = dict(format="cctp-rpc-v1", inputs=ids, accepted=all(checks.values()), verified=True,
                  checks=checks, legacy=business, transfers=len(credits),
                  outputs={k: digest(v) for k, v in files.items()})
    files["report.json"] = encoded(report)
    return report, files


def run(paths, write=None, verify=None):
    require(write is None or not write.exists(), "output must be a fresh directory")
    report, files = build(paths)
    if verify is not None:
        compare(verify, files)
    run_local(["lake", "env", "lean", "--trust=0", "-s64000", "-DwarningAsError=true", "--stdin"],
              files["Proof.lean"])
    if write is not None:
        write.mkdir(mode=0o700)
        for name, content in files.items():
            with (write / name).open("xb") as out:
                out.write(content)
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    for name in NAMES:
        parser.add_argument(name, type=Path)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--write", type=Path, metavar="NEW_DIR")
    mode.add_argument("--verify", type=Path, metavar="DIR")
    args = parser.parse_args()
    try:
        report = run([getattr(args, k) for k in NAMES], args.write, args.verify)
        print(json.dumps(report, sort_keys=True))
        return 0 if report["accepted"] else 1
    except Pending as p:
        print(json.dumps(dict(accepted=False, verified=False, pending=True, reason=str(p))))
        return 3
    except (ValueError, OSError, TypeError, KeyError, IndexError, ArithmeticError, ImportError,
            RuntimeError, AttributeError, subprocess.TimeoutExpired) as exc:
        parser.error(str(exc))


if __name__ == "__main__":
    raise SystemExit(main())
