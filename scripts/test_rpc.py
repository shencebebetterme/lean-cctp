"""Offline tests of the native EVM evidence path, including both token event layouts."""
from copy import deepcopy
from hashlib import sha256
import json
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest

from audit import run_local
from model import issue
from rpc import NAMES, evaluate, proof
from rpc_data import Pending, project
from rpc_fault import positional
from verify import ROOT

BASE = ROOT / "examples"
HOOK = BASE / "rpc"
PLAIN = BASE / "rpc-plain"
SWAP = BASE / "rpc-swapped.json"


def paths(folder=HOOK):
    return [folder / (k + ".json") for k in NAMES]


def read(folder=HOOK):
    return [json.loads(path.read_bytes()) for path in paths(folder)]


def cli(cwd, *args):
    return subprocess.run([sys.executable, "-S", ROOT / "scripts/rpc.py", *args],
                          cwd=cwd, timeout=180, capture_output=True)


def edit(data, offset, n, value):
    raw = bytearray.fromhex(data[2:])
    raw[offset:offset+n] = value.to_bytes(n, "big")
    return "0x" + raw.hex()


def generated(docs):
    w, trace = project(*docs)
    old, legacy = issue(trace)
    credits, checks = evaluate(w, trace, old["accepted"])
    return checks, proof(legacy, w, [], credits, checks).decode()


def combined(samples):
    parts = ["import CCTP"]
    for name, text in samples:
        parts += ["namespace " + name, text.removeprefix("import CCTP"), "end " + name]
    return "\n".join(parts)


def compile_source(source):
    run_local(["lake", "env", "lean", "--trust=0", "-s64000", "-DwarningAsError=true", "--stdin"],
              source.encode())


class RPCReplay(unittest.TestCase):
    def test_bundles_and_same_trace(self):
        with TemporaryDirectory() as d:
            samples = []
            for folder, name, exit_code in [(HOOK, "Good", 0), (PLAIN, "Plain", 0), (HOOK, "Swapped", 1)]:
                src = paths(folder)
                bundle = Path(d) / name
                if exit_code:
                    src[-1] = SWAP
                issued = cli(d, *src, "--write", bundle)
                self.assertEqual(issued.returncode, exit_code, issued.stderr)
                report = json.loads(issued.stdout)
                self.assertTrue(report["verified"])
                self.assertTrue(report["legacy"]["accepted"])
                self.assertEqual(report["accepted"], exit_code == 0)
                self.assertEqual(report["legacy"]["fees"], 27)
                self.assertEqual(report["legacy"]["posted"], 2_000_000)
                self.assertEqual([k for k, ok in report["checks"].items() if not ok],
                                 ["journal"] if exit_code else [])
                for key, path in zip(NAMES, src, strict=True):
                    self.assertEqual(report["inputs"][key]["sha256"], sha256(path.read_bytes()).hexdigest())
                for key, value in report["outputs"].items():
                    self.assertEqual(sha256((bundle / key).read_bytes()).hexdigest(), value)
                credits = json.loads((bundle / "credits.json").read_bytes())
                self.assertEqual([r["posting"]["order"] for r in credits], [4102, 4101])
                self.assertEqual([r["key"]["logIndex"] for r in credits], [int(folder == PLAIN)] * 2)
                cert = (bundle / "Proof.lean").read_text()
                samples.append((name, cert))
                rerun = cli(d, *src, "--verify", bundle)
                self.assertEqual(rerun.returncode, exit_code, rerun.stderr)
                self.assertEqual(rerun.stdout, issued.stdout)
                self.assertEqual(cli(d, *src, "--write", bundle).returncode, 2)
                # The old CLI still replays the exact projected trace independently.
                legacy = subprocess.run([sys.executable, "-S", ROOT / "scripts/verify.py", bundle / "trace.json"],
                                        cwd=d, timeout=120, capture_output=True)
                self.assertEqual(legacy.returncode, 0, legacy.stderr)
                self.assertEqual(json.loads(legacy.stdout), dict(report["legacy"], verified=True))
            compile_source(combined(samples) + "\n" + (ROOT / "scripts/rpc_pair.lean.in").read_text())
            valid, refused = Path(d, "Good"), Path(d, "Swapped")
            self.assertEqual((valid / "trace.json").read_bytes(), (refused / "trace.json").read_bytes())
            self.assertEqual((valid / "credits.json").read_bytes(), (refused / "credits.json").read_bytes())
            self.assertEqual(positional(read()[3]), json.loads(SWAP.read_bytes()))
            self.assertEqual(cli(d, *paths(), "--verify", refused).returncode, 2)
            for i, original in enumerate(paths()):
                changed = Path(d, original.name)
                changed.write_bytes(original.read_bytes()+b"\n")
                modified = paths()
                modified[i] = changed
                self.assertEqual(cli(d, *modified, "--verify", valid).returncode, 2)
            marker = Path(d, "stale")
            for name in ["Proof.lean", "report.json", "credits.json", "trace.json"]:
                file = valid / name
                saved = file.read_bytes()
                file.write_bytes(saved + f'\n#eval IO.FS.writeFile "{marker}" "bad"\n'.encode())
                self.assertEqual(cli(d, *paths(), "--verify", valid).returncode, 2)
                self.assertFalse(marker.exists())
                file.write_bytes(saved)

    def test_pending_and_reorg(self):
        docs = read()
        for mutate in [
            lambda d: d["blocks"].pop(),
            lambda d: d["receipts"].pop(),
            lambda d: d["transactions"].__setitem__(1, None),
            lambda d: d["receipts"][0].update(blockNumber=None),
        ]:
            sample = deepcopy(docs)
            mutate(sample[2])
            with self.assertRaises(Pending):
                project(*sample)
        for folder in (HOOK, PLAIN):
            alt = json.loads((folder / "rollback.json").read_bytes())
            normal = read(folder)[2]
            self.assertEqual(alt["anchor"], normal["anchor"])
            self.assertNotEqual(alt["blocks"][0]["hash"], normal["blocks"][0]["hash"])
            self.assertTrue(alt["blocks"])
            self.assertTrue(all(not b["transactions"] for b in alt["blocks"]))
            self.assertTrue(all(int(r["result"], 16) == 0 for r in alt["balances"]))
            with TemporaryDirectory() as d:
                cfg, source, _, book = paths(folder)
                new = Path(d, "evidence")
                result = cli(d, cfg, source, folder / "rollback.json", book, "--write", new)
                self.assertEqual(result.returncode, 3, result.stderr)
                self.assertFalse(json.loads(result.stdout)["verified"])
                self.assertFalse(new.exists())

    def test_strict_formats(self):
        for mutate in [
            lambda a, s, d, j: a.update(extra="unknown"),
            lambda a, s, d, j: a.update(destinationDepth=True),
            lambda a, s, d, j: d.update(chainId="0x07a69"),
            lambda a, s, d, j: s["receipts"][0].update(status="0x01"),
            lambda a, s, d, j: d["transactions"][0].update(input="0x" + "00" * 4),
            lambda a, s, d, j: d["transactions"][0].update(chainId="0x1"),
            lambda a, s, d, j: d["transactions"][0].update(v="0x1b"),
            lambda a, s, d, j: s["blocks"][0].update(parentHash="0x"),
            lambda a, s, d, j: d["receipts"][1]["logs"][1].update(removed=0),
            lambda a, s, d, j: d["receipts"][1]["logs"][1].update(topics=["0x0"]),
            lambda a, s, d, j: d["balances"][0].update(account="0x" + "22"*20 + "\n#eval 1"),
            lambda a, s, d, j: j[0]["key"].update(logIndex=False),
            lambda a, s, d, j: j[0]["posting"].update(net=2**256),
            lambda a, s, d, j: s["decimals"].update(result="0x06"),
            lambda a, s, d, j: s["transactions"].extend(s["transactions"] * 8),
            lambda a, s, d, j: s["receipts"].append(s["receipts"][0]),
        ]:
            docs = read()
            mutate(*docs)
            with self.assertRaises(ValueError):
                project(*docs)
        plain = read(PLAIN)
        plain[0]["links"].pop()
        with self.assertRaisesRegex(ValueError, "plain-message link"):
            project(*plain)
        with TemporaryDirectory() as tmp:
            for text in [b'[]', b'{', b'null', b'{"field":2,"field":3}', b'{"field":NaN}', b'{"field":1e2}']:
                p = Path(tmp, "bad.json")
                p.write_bytes(text)
                self.assertEqual(cli(tmp, p, *paths()[1:]).returncode, 2)

    def test_kernel_interventions(self):
        cases = []
        def add(doc, field):
            checks, text = generated(doc)
            if field:
                self.assertFalse(checks[field], checks)
            else:
                self.assertTrue(all(checks.values()), checks)
            cases.append((f"Trial{len(cases)}", text))

        for mutate, field in [
            (lambda a, s, d, j: j.reverse(), None),
            (lambda a, s, d, j: s["transactions"].reverse(), None),
            (lambda a, s, d, j: d["receipts"].reverse(), None),
            (lambda a, s, d, j: d["balances"].reverse(), None),
            (lambda a, s, d, j: d["receipts"][0]["logs"][0].pop("removed"), None),
            (lambda a, s, d, j: a.update(destinationDepth=0), "deployment"),
            (lambda a, s, d, j: d.update(chainId="0x1"), "deployment"),
            (lambda a, s, d, j: d["decimals"].update(result="0x" + "00"*31 + "12"), "deployment"),
            (lambda a, s, d, j: d["blocks"][1].update(parentHash=d["anchor"]["hash"]), "deployment"),
            (lambda a, s, d, j: d["blocks"][3]["transactions"].append(d["transactions"][0]["hash"]), "mints"),
            (lambda a, s, d, j: s["transactions"][0].update(value="0x1"), "burns"),
            (lambda a, s, d, j: s["receipts"][0]["logs"].pop(), "burns"),
            (lambda a, s, d, j: s["receipts"][0]["logs"][-2].update(address=a["sourceMinter"]), "burns"),
            (lambda a, s, d, j: s["receipts"][0].update(transactionIndex="0x2"), "burns"),
            (lambda a, s, d, j: s["receipts"][1]["logs"][0].update(removed=True), "burns"),
            (lambda a, s, d, j: d["transactions"][0].update(blockHash=d["anchor"]["hash"]), "mints"),
            (lambda a, s, d, j: d["receipts"][0].update(status="0x0", logs=[]), "mints"),
            (lambda a, s, d, j: d["receipts"][0]["logs"][0].update(address=a["route"]["burnToken"]), "mints"),
            (lambda a, s, d, j: d["receipts"][0]["logs"][1].update(logIndex="0x2"), "mints"),
            (lambda a, s, d, j: d["receipts"][1]["logs"][1].update(data="0x" + "00"*32), "mints"),
            (lambda a, s, d, j: d["receipts"][1]["logs"][0].update(removed=True), "mints"),
            (lambda a, s, d, j: d["receipts"][1]["logs"].pop(-1), "mints"),
            (lambda a, s, d, j: d["balances"].pop(), "balances"),
            (lambda a, s, d, j: d["balances"][0].update(blockHash=d["blocks"][0]["hash"]), "balances"),
            (lambda a, s, d, j: d["balances"][-1].update(result="0x"+"00"*32), "balances"),
            (lambda a, s, d, j: j[0]["key"].update(logIndex=1), "journal"),
            (lambda a, s, d, j: j[0]["key"].update(blockHash=d["anchor"]["hash"]), "journal"),
            (lambda a, s, d, j: j[0]["posting"].update(net=999999), "bridge"),
            (lambda a, s, d, j: j.append(j[0]), "journal"),
        ]:
            docs = read()
            mutate(*docs)
            add(docs, field)

        # A different selected transaction shares the block with a prior user.
        # Selected receipt log offsets begin at three and transactionIndex at one.
        docs = read()
        d = docs[2]
        d["blocks"][0]["transactions"].insert(0, "0x" + "07" * 32)
        d["transactions"][0]["transactionIndex"] = d["receipts"][0]["transactionIndex"] = "0x1"
        for i, log in enumerate(d["receipts"][0]["logs"]):
            log.update(logIndex=hex(i + 3), transactionIndex="0x1")
        docs[3][1]["key"].update(transactionIndex=1, logIndex=3)
        add(docs, None)

        # Synthetic placement of both source calls in the same block.
        # Adjacent slots require adjacent events. Nonselected transactions
        # permit a gap, never a reversal, even for disjoint log ranges.
        for slots, starts, field in [
            ((0, 1), (0, 5), None),
            ((0, 1), (0, 6), "sourceUnique"),
            ((0, 2), (0, 6), None),
            ((1, 3), (7, 1), "sourceUnique"),
        ]:
            docs = read()
            s = docs[1]
            b = s["blocks"][0]
            b["transactions"] = ["0x" + f"{i+1:02x}" * 32 for i in range(slots[-1]+1)]
            s["blocks"][1]["transactions"] = []
            for tx, r, slot, start in zip(s["transactions"], s["receipts"], slots, starts, strict=True):
                b["transactions"][slot] = tx["hash"]
                for raw in (tx, r, *r["logs"]):
                    raw.update(transactionIndex=hex(slot), blockNumber=b["number"], blockHash=b["hash"])
                for i, log in enumerate(r["logs"]):
                    log["logIndex"] = hex(start + i)
            add(docs, field)

        # The receipt, transaction, all of its logs and the book agree.
        # The hash does not occupy the claimed slot in the exported header.
        docs = read()
        d, wrong = docs[2], "0x" + "c0" * 32
        d["transactions"][0]["hash"] = wrong
        d["receipts"][0]["transactionHash"] = wrong
        for log in d["receipts"][0]["logs"]:
            log["transactionHash"] = wrong
        docs[3][1]["key"]["transactionHash"] = wrong
        add(docs, "mints")

        for slot, label in [(1, "destinationUnique"), (0, "sourceUnique")]:
            docs = read()
            for table in ("transactions", "receipts"):
                docs[1 + slot][table].append(docs[1 + slot][table][0])
            add(docs, label)

        # Duplicate the complete nonce while preserving both distinct payments,
        # the event payloads, journal amounts and all observed balances.
        docs = read()
        d, j = docs[2:]
        tx = d["transactions"][1]
        nonce = j[1]["posting"]["nonce"]
        tx["input"] = edit(tx["input"], 100+12, 32, int(nonce, 16))
        d["receipts"][1]["logs"][-1]["topics"][2] = nonce
        j[0]["posting"]["nonce"] = nonce
        add(docs, "bridge")

        # Expiration at the receipt block. Alter calldata and MessageReceived
        # together. All independently encoded events and balances still agree.
        docs = read()
        d = docs[2]
        tx = d["transactions"][1]
        number = int(tx["blockNumber"], 16)
        tx["input"] = edit(tx["input"], 100+344, 32, number)
        log = d["receipts"][1]["logs"][-1]
        log["data"] = edit(log["data"], 128+196, 32, number)
        add(docs, "bridge")

        docs = read(PLAIN)
        docs[0]["destinationMinter"] = docs[0]["sourceMinter"]
        add(docs, "mints")
        docs = read(PLAIN)
        a, b = docs[0]["links"]
        a["nonce"], b["nonce"] = b["nonce"], a["nonce"]
        add(docs, "bridge")

        # Verify every changed input and its entire diagnostic vector in the kernel.
        for i in range(0, len(cases), 8):
            compile_source(combined(cases[i:i+8]))


if __name__ == "__main__":
    unittest.main(verbosity=2)
