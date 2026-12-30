"""Reconcile one CCTP accounting window and generate the corresponding Lean terms."""

from collections import Counter
import re
import struct

from verify import array, fields, integer, require


# Field order here is the Lean constructor order. Positive widths count
# integral bits and negative widths denote fixed-length hexadecimal bytes.
ROUTE = dict(source=32, destination=32, destinationChainId=256,
             sender=-20, receiver=-20, burnToken=-20, mintToken=-20, feeRecipient=-20)
BURN = dict(message=-384, order=64, depositor=-20, beneficiary=-20, amount=256,
            maxFee=256, minimum=32, caller=-20, debit=256, destroyed=256)
EFFECTS = dict(credit=256, collected=256, issued=256, before=1, after=1)
RECEIPT = dict(message=-384, block=256, caller=-20, source=32, sender=-20, nonce=-32,
               finality=32, body=-236, beneficiary=-20, token=-20, net=256, fee=256, **EFFECTS)
REASONS = {"Nonce already used": ".nonceUsed", "other revert": ".otherRevert", "success": ".success"}
RETRY = dict(message=-384, reason=0, logs=32, **EFFECTS)
POSTING = dict(order=64, nonce=-32, beneficiary=-20, net=256, chainId=256, token=-20)
TABLES = dict(burns=BURN, receipts=RECEIPT, retries=RETRY, journal=POSTING)


def normalize(schema, row):
    fields(row, *schema)
    data = {}
    for key, width in schema.items():
        x = row[key]
        if width > 0:
            data[key] = integer(x, 0, (1 << width) - 1)
        elif width == 0:
            require(type(x) is str and x in REASONS, "unknown replay outcome")
            data[key] = REASONS[x]
        else:
            require(type(x) is str and len(x) == 2 - 2 * width and
                    re.fullmatch(r"0x[0-9a-fA-F]+", x), f"{key} expects {-width} hex bytes")
            data[key] = int(x, 16)
    return data


def parse(data):
    fields(data, "version", "route", *TABLES)
    integer(data["version"], 1, 1)
    sample = {"route": normalize(ROUTE, data["route"])}
    for name, schema in TABLES.items():
        sample[name] = [normalize(schema, r) for r in array(data[name], maximum=16)]
    return sample


# Decode sequentially rather than translating the Lean offsets. The same
# packed word reaches Lean so the kernel independently checks every field.
MESSAGE = struct.Struct(">III32s32s32s32sIII32s32s32s32s32s32s32sQ")


def decode(w):
    raw = w.to_bytes(384, "big")
    parts = (int.from_bytes(x, "big") if type(x) is bytes else x for x in MESSAGE.unpack(raw))
    (version, src, dst, nonce, sender, receiver, caller, minimum, finality,
     body_version, asset, beneficiary, amount, depositor, cap, fee, expiry, order) = parts
    intent = (version, src, dst, sender, receiver, caller, minimum, body_version,
              asset, beneficiary, amount, depositor, cap, order)
    return intent, (nonce, finality, fee, expiry), int.from_bytes(raw[148:], "big")


def subtract(wanted, actual):
    rows = wanted.copy()
    for row in actual:
        if row in rows:
            rows.remove(row)
    return rows


def format_row(row):
    result = {}
    for (key, width), n in zip(POSTING.items(), row, strict=True):
        result[key] = n if width > 0 else "0x" + n.to_bytes(-width, "big").hex()
    return result


def audit(sample):
    route = sample["route"]
    burns = sample["burns"]
    receipts = sample["receipts"]
    journal = sample["journal"]
    checks = {
        "route": (route["source"] != route["destination"] and route["destinationChainId"] > 0 and
                  all(route[k] > 0 for k in ("sender", "receiver", "burnToken", "mintToken", "feeRecipient"))),
        "nonempty": bool(burns),
        "burn": True,
        "envelope": True,
        "mint": True,
        "balances": True,
        "replay": True,
    }
    sources, deliveries, projected = [], [], []
    for b in burns:
        intent, relay, _ = decode(b["message"])
        expected = (1, route["source"], route["destination"], route["sender"],
                    route["receiver"], b["caller"], b["minimum"], 1, route["burnToken"],
                    b["beneficiary"], b["amount"], b["depositor"], b["maxFee"], b["order"])
        sources.append(expected)
        checks["burn"] &= (intent == expected and relay == (0, 0, 0, 0)
                           and b["order"] > 0 and b["depositor"] > 0 and b["beneficiary"] > 0
                           and b["beneficiary"] != route["feeRecipient"] and b["minimum"] in (1000, 2000)
                           and b["maxFee"] < b["amount"] == b["debit"] == b["destroyed"])
    for r in receipts:
        intent, (nonce, finality, fee, expiry), body = decode(r["message"])
        deliveries.append(intent)
        (_, _, _, _, _, caller, minimum, _, _, beneficiary, amount, _, cap, order) = intent
        checks["envelope"] &= (r["source"] == route["source"] and r["sender"] == route["sender"]
                               and r["body"] == body and r["nonce"] == nonce > 0
                               and r["finality"] == finality and r["caller"] > 0
                               and caller in (0, r["caller"]) and finality in (1000, 2000)
                               and minimum <= finality and (expiry == 0 or r["block"] < expiry))
        checks["mint"] &= (r["beneficiary"] == beneficiary and r["token"] == route["mintToken"]
                           and r["fee"] == fee <= cap and r["net"] + fee == amount)
        checks["balances"] &= (r["credit"] == r["net"] and r["collected"] == r["fee"]
                               and r["issued"] == amount and (r["before"], r["after"]) == (0, 1))
        projected.append((order, r["nonce"], r["beneficiary"], r["net"],
                          route["destinationChainId"], r["token"]))
    for x in sample["retries"]:
        checks["replay"] &= (any(r["message"] == x["message"] for r in receipts)
                             and x["reason"] == ".nonceUsed" and x["logs"] == 0
                             and x["credit"] == x["collected"] == x["issued"] == 0
                             and x["before"] == x["after"] == 1)
    rows = [tuple(row.values()) for row in journal]
    checks["order_uniqueness"] = len({b["order"] for b in burns}) == len(burns)
    checks["nonce_uniqueness"] = len({r["nonce"] for r in receipts}) == len(receipts)
    checks["burn_pairing"] = Counter(sources) == Counter(deliveries)
    checks["posting_pairing"] = Counter(rows) == Counter(projected)
    burned = sum(b["amount"] for b in burns)
    posted = sum(p["net"] for p in journal)
    fees = sum(r["collected"] for r in receipts)
    return dict(accepted=all(checks.values()), checks=checks, burned=burned, posted=posted, fees=fees,
                balanced=burned == posted + fees, low64=[r["nonce"] % (1 << 64) for r in receipts],
                missing=[format_row(r) for r in subtract(projected, rows)],
                unexpected=[format_row(r) for r in subtract(rows, projected)])


def literal(schema, data):
    return "⟨" + ", ".join(hex(data[k]) if w < 0 else str(data[k]) for k, w in schema.items()) + "⟩"


def sequence(schema, rows):
    return "[" + ",\n    ".join(literal(schema, row) for row in rows) + "]"


POSITIVE = """theorem checked : CCTP.check sample = true := by decide +kernel

theorem result : CCTP.Valid sample := CCTP.sound checked
"""

NEGATIVE = """theorem rejected : CCTP.check sample = false := by decide +kernel

theorem refuted : ¬ CCTP.Valid sample := by
  intro h
  exact Bool.false_ne_true (rejected.symm.trans (CCTP.complete h))
"""


def issue(data):
    sample = parse(data)
    report = audit(sample)
    route = literal(ROUTE, sample["route"])
    rows = "\n".join("  " + name + " := " + sequence(schema, sample[name]) for name, schema in TABLES.items())
    checks = ", ".join("true" if x else "false" for x in report["checks"].values())
    missing = sequence(POSTING, [normalize(POSTING, x) for x in report["missing"]])
    unexpected = sequence(POSTING, [normalize(POSTING, x) for x in report["unexpected"]])
    source = f"""import CCTP
set_option maxRecDepth 65536
set_option maxHeartbeats 20000000
namespace Replay

def sample : CCTP.Trace where
  route := {route}
{rows}

theorem diagnostics :
    CCTP.checks sample = [{checks}] ∧
    sample.burned = {report["burned"]} ∧ sample.posted = {report["posted"]} ∧
    sample.fees = {report["fees"]} ∧ sample.low64 = {report["low64"]} ∧
    sample.burned {'=' if report["balanced"] else '≠'} sample.posted + sample.fees ∧
    sample.missing = {missing} ∧
    sample.unexpected = {unexpected} := by decide +kernel

"""
    source += POSITIVE if report["accepted"] else NEGATIVE
    return report, source + "\nend Replay\n"
