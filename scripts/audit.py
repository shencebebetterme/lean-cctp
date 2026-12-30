"""Seal or recheck CCTP imports against independently supplied deployment registrations.

Every --window takes three original files. Verification rebuilds all outputs
locally and treats a supplied bundle as untrusted comparison data.
"""
from __future__ import annotations

import argparse
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import subprocess

from from_logs import extract
from model import ROUTE, issue, literal, normalize
from verify import (MAX_INPUT, MAX_PROOF, ROOT, _invalid_number, _object, _read,
                    fields, integer, require)

CONTRACTS = dict(sourceTransmitter=-20, destinationTransmitter=-20, sourceMinter=-20)
SOURCES = ("lean-toolchain", "lakefile.toml", "lake-manifest.json", "CCTP.lean", "CCTP/Settlement.lean",
           "CCTP/Wire.lean", "CCTP/Model.lean", "CCTP/Audit.lean", "scripts/verify.py",
           "scripts/from_logs.py", "scripts/model.py", "scripts/audit.py")


def digest(data):
    return sha256(data).hexdigest()


def encoded(value):
    return (json.dumps(value, indent=2, sort_keys=True, allow_nan=False) + "\n").encode()


def fingerprint(data):
    return dict(bytes=len(data), sha256=digest(data))


def checkout_head():
    # A source archive may have no .git directory. The source digest below is
    # authoritative even when local changes are present on top of a checkout.
    if not (ROOT / ".git").exists():
        return None
    try:
        result = subprocess.run(["git", "rev-parse", "--verify", "HEAD"], cwd=ROOT,
                                timeout=10, capture_output=True)
    except FileNotFoundError:
        return None
    head = result.stdout.strip()
    require(result.returncode == 0 and re.fullmatch(rb"[0-9a-f]{40}(?:[0-9a-f]{24})?", head),
            "could not identify checkout revision")
    return head.decode("ascii")


def revision():
    hashes = {name: digest(_read(ROOT / name, MAX_INPUT)) for name in SOURCES}
    return dict(checkoutHead=checkout_head(), revisionSha256=digest(encoded(hashes)), sources=hashes)


def load(path):
    raw = _read(path, MAX_INPUT)
    value = json.loads(raw.decode("utf-8"), object_pairs_hook=_object,
                       parse_constant=_invalid_number, parse_float=_invalid_number)
    return value, fingerprint(raw)


def deployment(registration):
    fields(registration, "version", "route", *CONTRACTS)
    integer(registration["version"], 1, 1)
    route = normalize(ROUTE, registration["route"])
    contracts = normalize(CONTRACTS, {k: registration[k] for k in CONTRACTS})
    require(all(contracts.values()), "zero deployment contract")
    return dict(route=route, **contracts)


def deployment_term(d):
    return "⟨" + literal(ROUTE, d["route"]) + ", " + ", ".join(hex(d[k]) for k in CONTRACTS) + "⟩"


def snapshot_terms(calls):
    # extract() checked the absolute uint256 observations and both used flags.
    # Pass all of them independently of the computed deltas to the kernel.
    def state(x):
        return "⟨%d, %d, %d, %d⟩" % (x["user"], x["fees"], x["supply"], x["used"])

    def read(table, tx):
        a, b = tx["before"], tx["after"]
        if table == "burns":
            return "⟨%d, %d, %d, %d⟩" % (a["user"], b["user"], a["supply"], b["supply"])
        return f"⟨{state(a)}, {state(b)}⟩"

    return ", ".join("[" + ", ".join(read(t, tx) for tx in calls[t]) + "]"
                     for t in ("burns", "receipts", "retries"))


def import_window(index, paths):
    (registration, expected_id), (calls, calls_id), (journal, journal_id) = map(load, paths)
    expected = deployment(registration)
    fields(calls, "version", "route", *CONTRACTS, "burns", "receipts", "retries")
    observed = deployment({k: calls[k] for k in registration})
    for k in (*ROUTE, *CONTRACTS):
        a, b = (expected["route"], observed["route"]) if k in ROUTE else (expected, observed)
        require(a[k] == b[k], f"window {index}: deployment mismatch at {k}")

    trace = extract(calls, journal)
    # Preserve the legacy importer's exact JSON rendering, including route key order.
    normalized = (json.dumps(trace, indent=2) + "\n").encode()
    require(len(normalized) <= MAX_INPUT, "normalized trace too large")
    report, proof = issue(trace)
    require(proof.startswith("import CCTP\n"), "unexpected proof template")
    ns = f"Window{index}"
    body = f"namespace {ns}\n" + proof.removeprefix("import CCTP\n") + f"end {ns}\n"
    term = (f"⟨{deployment_term(expected)}, {deployment_term(observed)}, "
            f"{ns}.Replay.sample, {snapshot_terms(calls)}⟩")
    name = f"window-{index}.json"
    record = dict(expected=expected_id, calls=calls_id, journal=journal_id,
                  normalized=dict(name=name, **fingerprint(normalized)), deployment=registration,
                  checks=report["checks"], accepted=report["accepted"])
    scope = (observed["route"]["destinationChainId"], observed["destinationTransmitter"])
    keys = [(*scope, int(r["nonce"], 16)) for r in trace["receipts"]]
    return record, normalized, body, term, keys


def key_term(key):
    return "⟨%d, %#x, %#x⟩" % key


def batch_proof(terms, keys, accepted, collisions):
    verdict = str(accepted).lower()
    literals = ",\n  ".join(terms)
    key_list = ", ".join(map(key_term, keys))
    source = f"""
namespace Batch
open CCTP.Audit
set_option maxRecDepth 65536
set_option maxHeartbeats 80000000

def sample : List Window := [
  {literals}]

theorem registrations : sample.all (fun w => decide w.Aligned) = true := by decide +kernel

theorem measurements : sample.all (fun w => decide w.Measured) = true := by decide +kernel

theorem receipt_keys : keys sample = [{key_list}] := by decide +kernel

theorem freshness : decide (keys sample).Nodup = {str(not collisions).lower()} := by decide +kernel
"""
    for i, (first, again, key) in enumerate(collisions):
        source += f"""
theorem collision_{i} :
    {first} < {again} ∧ (keys sample)[{first}]? = some {key_term(key)} ∧
    (keys sample)[{again}]? = some {key_term(key)} := by decide +kernel
"""
    source += f"""
theorem verdict : check sample = {verdict} := by decide +kernel
"""
    if accepted:
        source += """
theorem result : Valid sample := checked_iff.mp verdict
"""
    else:
        source += """
theorem refuted : ¬ Valid sample := fun h =>
  Bool.false_ne_true (verdict.symm.trans (checked_iff.mpr h))
"""
    return source + "\nend Batch\n"


def rebuild(inputs):
    require(1 <= len(inputs) <= 8, "expected 1..8 windows")
    code = revision()
    records, bodies, terms, keys, collisions = [], [], [], [], []
    files, seen = {}, {}
    for index, paths in enumerate(inputs, 1):
        record, normalized, body, term, claims = import_window(index, paths)
        files[record["normalized"]["name"]] = normalized
        records.append(record)
        bodies.append(body)
        terms.append(term)
        for key in claims:
            if key in seen:
                collisions.append((seen[key], len(keys), key))
            else:
                seen[key] = len(keys)
            keys.append(key)
    require(len(keys) <= 64, "at most 64 successful receipt rows")
    accepted = all(w["accepted"] for w in records) and not collisions
    failures = [dict(first=i, again=j, chainId=k[0], destinationTransmitter=f"0x{k[1]:040x}",
                     nonce=f"0x{k[2]:064x}") for i, j, k in collisions]
    manifest = dict(format="cctp-import-v1", code=code, windows=records,
                    duplicates=failures, receipts=len(keys), accepted=accepted)
    source = f"import CCTP.Audit\n-- evidence-sha256 {digest(encoded(manifest))}\n"
    source += "\n".join(bodies) + batch_proof(terms, keys, accepted, collisions)
    files["Batch.lean"] = source.encode()
    require(len(files["Batch.lean"]) <= MAX_PROOF, "batch proof too large")
    manifest["proof"] = dict(name="Batch.lean", **fingerprint(files["Batch.lean"]))
    files["manifest.json"] = encoded(manifest)
    return manifest, files


def compare(directory, files):
    require(directory.is_dir() and not directory.is_symlink(), "expected a bundle directory")
    require({p.name for p in directory.iterdir()} == files.keys(), "unexpected bundle contents")
    for name, data in files.items():
        path = directory / name
        require(not path.is_symlink() and _read(path, MAX_PROOF) == data, f"audit mismatch: {name}")


def run_local(command, data=None):
    result = subprocess.run(command, cwd=ROOT, input=data, capture_output=True, timeout=240,
                            env={**os.environ, "LEAN_NUM_THREADS": os.environ.get("LEAN_NUM_THREADS", "4")})
    require(result.returncode == 0, "Lean build or replay failed: " +
            (result.stdout + result.stderr).decode("utf-8", "replace")[-2000:])


def audit(inputs, write=None, verify=None, pin=None):
    require((write is None) != (verify is None), "choose one output mode")
    require(write is None or not write.exists(), "output must be a new directory")
    manifest, files = rebuild(inputs)
    seal = digest(files["manifest.json"])
    if pin is not None:
        require(verify is not None and pin == seal, "manifest SHA-256 mismatch")
    if verify is not None:
        compare(verify, files)
    # Neither file names nor source code from a supplied bundle reach Lake.
    run_local(["lake", "--wfail", "build", "CCTP.Audit"])
    run_local(["lake", "env", "lean", "--trust=0", "-s64000", "-DwarningAsError=true", "--stdin"],
              files["Batch.lean"])
    require(manifest["code"] == revision(), "source revision changed during audit")
    if write is not None:
        write.mkdir(mode=0o700)
        for name, data in files.items():  # Publish the manifest last.
            with (write / name).open("xb") as f:
                f.write(data)
    return dict(accepted=manifest["accepted"], verified=True, manifestSha256=seal,
                windows=[w["accepted"] for w in manifest["windows"]],
                receipts=manifest["receipts"], duplicates=manifest["duplicates"])


def main():
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--window", action="append", required=True, type=Path, nargs=3,
                        metavar=("EXPECTED", "CALLS", "JOURNAL"))
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--write", type=Path, metavar="NEW_DIR")
    mode.add_argument("--verify", type=Path, metavar="DIR")
    parser.add_argument("--expect-sha256", metavar="PIN", help="independent manifest digest for --verify")
    args = parser.parse_args()
    try:
        report = audit(args.window, args.write, args.verify, args.expect_sha256)
        print(json.dumps(report, sort_keys=True))
        return 0 if report["accepted"] else 1
    except (OSError, ValueError, TypeError, ImportError, KeyError, IndexError, ArithmeticError,
            AttributeError, RuntimeError, subprocess.TimeoutExpired) as exc:
        parser.error(str(exc))


if __name__ == "__main__":
    raise SystemExit(main())
