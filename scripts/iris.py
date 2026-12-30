"""Reconcile saved Circle GET responses with a merchant book and two EVM branches.

Exit 0 accepted, 1 proved invalid, 2 malformed/unsupported or verification
failure, 3 pending. Only accepted windows produce a deployment.json.
"""
from __future__ import annotations

import argparse
from collections import Counter
import json
from pathlib import Path
import subprocess

from audit import compare, fingerprint, load, run_local
from iris_data import SELECTORS, archive, propose
from model import decode, issue
import rpc
from rpc_data import Pending, project
from verify import MAX_PROOF, require

INPUTS = ("registration", "orders", "source", "destination", "journal")


def read_message(r):
    wire = r["message"]["value"] << 64
    intent, relay, body = decode(wire)
    (version, source, destination, sender, receiver, caller, minimum, body_version,
     token, beneficiary, amount, depositor, cap, _) = intent
    nonce, finality, fee, expiration = relay
    return dict(version=version, sourceDomain=source, destinationDomain=destination,
                nonce=nonce, sender=sender, recipient=receiver, destinationCaller=caller,
                minFinalityThreshold=minimum, finalityThresholdExecuted=finality, messageBody=body >> 64,
                bodyVersion=body_version, burnToken=token, mintRecipient=beneficiary, amount=amount,
                messageSender=depositor, maxFee=cap, feeExecuted=fee, expirationBlock=expiration,
                hookLength=0)


def coherent(r, f, w):
    sig = r["attestation"]["size"]
    return (r["httpStatus"] == 200 and r["complete"] and r["cctpVersion"] == 2 and
            r["requestDomain"] == w["policy"]["route"]["source"] and r["requestHash"] == r["sourceTxHash"] and
            r["message"]["size"] == 376 and 0 < sig and sig % 65 == 0 and r["eventNonce"] == f["nonce"] and
            f["finalityThresholdExecuted"] in (1000, 2000) and
            f["minFinalityThreshold"] <= f["finalityThresholdExecuted"] and
            all(f[k] == n for k, n in r["decoded"]))


def relates(r, w, inc):
    m = inc["receipt"]
    link = dict(order=m["message"] % (1 << 64), transactionHash=r["requestHash"], nonce=r["eventNonce"])
    if link not in w["policy"]["links"] or m["nonce"] != r["eventNonce"]:
        return False
    expected = m["message"].to_bytes(384, "big")[:376]
    raw = r["message"]["value"].to_bytes(376, "big")
    # Nonce is checked separately. Only executed finality and expiry may
    # be refreshed. Preserve the executed fee and all source terms.
    return (raw[:12] == expected[:12] and raw[44:144] == expected[44:144] and
            raw[148:312] == expected[148:312] and int.from_bytes(raw[312:344], "big") == m["fee"] and
            all(tx == inc["call"]["transaction"]["hash"] for tx in r["mintHashes"]))


def consumed(r, f, inc):
    m = inc["receipt"]
    block = inc["call"]["transaction"]["point"]["number"]
    return (r["message"]["value"] == m["message"] >> 64 and f["messageBody"] == m["body"] >> 64 and
            r["attestation"] == inc["attestation"] and
            (f["expirationBlock"] == 0 or block < f["expirationBlock"]))


def books(w, orders, credits):
    src = [(o["order"], o["transactionHash"], o["depositor"], o["maxFee"], o["beneficiary"]) for o in orders]
    burns = [(x["burn"]["order"], x["call"]["transaction"]["hash"], x["burn"]["depositor"],
              x["burn"]["maxFee"], x["burn"]["beneficiary"]) for x in w["outgoing"]]
    def terms(o):
        return o["order"], o["beneficiary"], o["net"], o["chainId"], o["token"]
    return (Counter(src) == Counter(burns) and
            Counter(map(terms, orders)) == Counter(terms(c["posting"]) for c in credits))


def evaluate(w, orders, observations, credits, base):
    incoming = w["incoming"]
    fields = list(map(read_message, observations))
    matched = [[relates(r, w, x) for x in incoming] for r in observations]
    used = [[k and consumed(r, f, x) for k, x in zip(row, incoming, strict=True)]
            for row, r, f in zip(matched, observations, fields, strict=True)]
    checks = dict(rpc=all(base.values()), plain=bool(w["policy"]["links"]), orders=books(w, orders, credits),
                  messages=all(coherent(r, f, w) for r, f in zip(observations, fields, strict=True)),
                  revisions=all(map(any, matched)),
                  consumed=all(any(row[i] for row in used) for i in range(len(incoming))))
    return checks, used


def observation_literal(row):
    parts = []
    for key, value in row.items():
        if key == "decoded":
            require(all(k in SELECTORS for k, _ in value), "nonstandard decoded field")
            pairs = ["⟨." + k + ", " + rpc.literal(n) + "⟩" for k, n in value]
            parts.append("[" + ", ".join(pairs) + "]")
        else:
            parts.append(rpc.literal(value))
    return "⟨" + ", ".join(parts) + "⟩"


def proof(prefix, ids, orders, observations, checks, used):
    observations_term = "[" + ",\n".join(map(observation_literal, observations)) + "]"
    source = f"""
-- iris-inputs-sha256 {rpc.digest(rpc.encoded(ids))}
namespace IrisReplay
open CCTP.Iris
set_option maxRecDepth 65536
set_option maxHeartbeats 80000000

def sample : Batch := ⟨RPCReplay.sample, {rpc.literal(orders)}, {observations_term}⟩

theorem projection : sample.window = RPCReplay.sample := rfl

theorem diagnostics : checks sample = {rpc.literal(list(checks.values()))} := by decide +kernel

theorem matched :
    sample.observations.map (fun s => sample.window.incoming.map
      (fun m => decide (s.Consumed sample.window m))) = {rpc.literal(used)} := by decide +kernel
"""
    if all(checks.values()):
        source += """
theorem checked : check sample = true := by decide +kernel

theorem result : Valid sample := sound checked
"""
    else:
        source += """
theorem rejected : check sample = false := by decide +kernel

theorem refuted : ¬ Valid sample :=
  fun h => Bool.false_ne_true (rejected.symm.trans (complete h))
"""
    return prefix + (source + "\nend IrisReplay\n").encode()


def seal(docs, ids, feed):
    origin, archive_ids, observations, files, last = feed
    ids = {**ids, "responses": archive_ids}
    deployment, orders = propose(docs["registration"], docs["orders"], observations, last)
    config = rpc.encoded(deployment)
    w, trace = project(deployment, docs["source"], docs["destination"], docs["journal"])
    business, legacy = issue(trace)
    credits, base = rpc.evaluate(w, trace, business["accepted"])
    rpc_ids = dict(deployment=fingerprint(config), source=ids["source"], destination=ids["destination"],
                   journal=ids["journal"])
    prefix = rpc.proof(legacy, w, rpc_ids, credits, base)
    checks, used = evaluate(w, orders, observations, credits, base)
    source = proof(prefix, ids, orders, observations, checks, used)
    require(len(source) <= MAX_PROOF, "proof too large")
    outputs = {"Proof.lean": source}
    accepted = all(checks.values())
    if accepted:
        outputs["deployment.json"] = config
    report = dict(format="cctp-iris-v1", origin=origin, inputs=ids, accepted=accepted, verified=True,
                  checks=checks, rpcChecks=base, completedResponses=files,
                  destinationTransactions=[f'0x{x["call"]["transaction"]["hash"]:064x}' for x in w["incoming"]],
                  matched=used, outputs={k: rpc.digest(v) for k, v in outputs.items()})
    outputs["report.json"] = rpc.encoded(report)
    return report, outputs


def build(paths, responses):
    docs, ids = {}, {}
    for name, path in zip(INPUTS, paths, strict=True):
        docs[name], ids[name] = load(path)
    return seal(docs, ids, archive(responses))


def run(paths, responses, write=None, verify=None):
    require(write is None or not write.exists(), "output must be a fresh directory")
    report, files = build(paths, responses)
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
    for name in INPUTS + ("responses",):
        parser.add_argument(name, type=Path)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--write", type=Path, metavar="NEW_DIR")
    mode.add_argument("--verify", type=Path, metavar="DIR")
    args = parser.parse_args()
    try:
        report = run([getattr(args, k) for k in INPUTS], args.responses, args.write, args.verify)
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
