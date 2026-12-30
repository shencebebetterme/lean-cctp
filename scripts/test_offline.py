"""Replay actual captures and controlled changes without an EVM, npm or an RPC endpoint."""

from copy import deepcopy
from hashlib import sha256
import itertools
import json
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest

from from_logs import extract, read
from model import issue
from verify import ROOT, replay


EXAMPLES = ROOT / "examples"
RAW = EXAMPLES / "raw"
CASES = ("good", "bad", "baseline", "alternate")


def fixture(name="good"):
    return read(EXAMPLES / (name + ".json"))


def cli(tmp, *args):
    return subprocess.run([sys.executable, "-S", ROOT / "scripts/verify.py", *args],
                          cwd=tmp, capture_output=True, timeout=120)


def edit(word, offset, length, n):
    data = bytearray.fromhex(word[2:])
    data[offset:offset + length] = n.to_bytes(length, "big")
    return "0x" + data.hex()


def update_receipt(t, i, offset, length, value):
    """Change calldata, duplicate call and received body together."""
    r = t["receipts"][i]
    wire = edit(r["message"], offset, length, value)
    t["retries"][i]["message"] = r["message"] = wire
    r["body"] = "0x" + wire[298:]


def reject_categories(t):
    return [k for k, v in issue(t)[0]["checks"].items() if not v]


class Replay(unittest.TestCase):
    def test_certificates_and_relocations(self):
        with TemporaryDirectory() as tmp:
            proofs, copies = {}, {}
            for name in CASES:
                p = proofs[name] = Path(tmp, name + ".lean")
                source = EXAMPLES / (name + ".json")
                c = copies[name] = Path(tmp, name + ".json")
                c.write_bytes(source.read_bytes())
                issued = cli(tmp, source, "--write", p)
                expected = int(name == "bad")
                self.assertEqual(issued.returncode, expected, issued.stderr)
                checked = cli(tmp, c, "--verify", p)
                self.assertEqual(checked.returncode, expected, checked.stderr)
                self.assertEqual(checked.stdout, issued.stdout)
                report = json.loads(checked.stdout)
                self.assertTrue(report["verified"] and report["balanced"])
                self.assertEqual(report["accepted"], not expected)
                self.assertIn(sha256(c.read_bytes()).hexdigest(), p.read_text().splitlines()[0])
                if expected:
                    self.assertEqual(reject_categories(fixture(name)), ["posting_pairing"])
                    self.assertEqual(report["low64"], [17, 17])
                    self.assertEqual([p["order"] for p in report["missing"]], [4102, 4101])
                    self.assertEqual([p["order"] for p in report["unexpected"]], [4101, 4102])
                    self.assertIn("theorem refuted", p.read_text())
            for x, y in itertools.permutations(CASES, 2):
                crossed = cli(tmp, copies[x], "--verify", proofs[y])
                self.assertEqual(crossed.returncode, 2)
                self.assertIn(b"certificate mismatch", crossed.stderr)
            existing = proofs["good"].read_bytes()
            self.assertEqual(cli(tmp, copies["good"], "--write", proofs["good"]).returncode, 2)
            self.assertEqual(existing, proofs["good"].read_bytes())
            marker = Path(tmp, "executed")
            tampered = existing + f'\n#eval IO.FS.writeFile "{marker}" "bad"\n'.encode()
            for proof in [tampered, existing[:-1]]:
                with self.assertRaisesRegex(ValueError, "certificate mismatch"):
                    replay(copies["good"].read_bytes(), proof)
            self.assertFalse(marker.exists())
            equivalent = json.dumps(fixture(), sort_keys=True, separators=(",", ":")).encode()
            with self.assertRaisesRegex(ValueError, "certificate mismatch"):
                replay(equivalent, existing)
            _, equivalent_proof = replay(equivalent)
            self.assertEqual(existing.split(b"\n", 1)[1], equivalent_proof.split(b"\n", 1)[1])

    def test_bad_inputs(self):
        original = (EXAMPLES / "good.json").read_bytes()
        duplicate = original.replace(b'"before": 0', b'"be\\u0066ore": 1, "before": 0')
        self.assertNotEqual(duplicate, original)
        for raw in [b'[]', b'null', b'{', b"\xff", original + b"{}", duplicate,
                    b"NaN",
                    original.replace(b'"minimum": 1000', b'"minimum": 1e3')]:
            with self.assertRaises(ValueError):
                replay(raw)
        for action in [
            lambda t: t.update(other=[]),
            lambda t: t.update(version=True),
            lambda t: t["burns"][0].update(order=1 << 64),
            lambda t: t["route"].update(source=False),
            lambda t: t["route"].pop("sender"),
            lambda t: t["retries"][0].update(reason="success\n#eval 1"),
            lambda t: t["burns"][0].update(amount=-1),
            lambda t: t["receipts"][0].update(message="0xff"),
            lambda t: t["receipts"][0].update(caller="0x" + " " * 40),
            lambda t: t["receipts"][0].update(block=True),
            lambda t: t["journal"][0].update(nonce="0x" + "00" * 8),
            lambda t: t["journal"].extend(t["journal"] * 8),
            lambda t: t["journal"][0].update(net=1 << 256),
        ]:
            t = fixture()
            action(t)
            with self.assertRaises(ValueError):
                issue(t)

    def test_all_wire_bytes(self):
        for table in ("burns", "receipts"):
            t = fixture()
            original = t[table][0]["message"]
            raw = bytes.fromhex(original[2:])
            for i, b in enumerate(raw):
                t[table][0]["message"] = edit(original, i, 1, b ^ 1)
                self.assertFalse(issue(t)[0]["accepted"], (table, i))

    def test_joint_certificate_and_synchronized_mutations(self):
        cases = [(fixture(), []), (fixture("bad"), ["posting_pairing"])]
        for action, category in [
            (lambda t: t["journal"].reverse(), None),
            (lambda t: t["receipts"].reverse(), None),
            (lambda t: t["burns"].reverse(), None),
            (lambda t: t.update(retries=[]), None),
            (lambda t: t["burns"][0].update(debit=1), "burn"),
            (lambda t: t["receipts"][1].update(block=108), "envelope"),
            (lambda t: t["receipts"][1].update(block=107), None),
            (lambda t: t["receipts"][1].update(caller=t["route"]["sender"]), "envelope"),
            (lambda t: t["receipts"][0].update(net=999999, credit=999999), "mint"),
            (lambda t: t["receipts"][0].update(issued=0), "balances"),
            (lambda t: t["retries"][0].update(before=0, credit=1), "replay"),
            (lambda t: t["retries"][0].update(reason="success"), "replay"),
            (lambda t: t["journal"].pop(), "posting_pairing"),
            (lambda t: t["journal"][0].update(chainId=6), "posting_pairing"),
            (lambda t: t["journal"].append(t["journal"][1]), "posting_pairing"),
            (lambda t: t["burns"].append(t["burns"][0]), "order_uniqueness"),
            (lambda t: t["route"].update(source=6), "route"),
            (lambda t: t.update(burns=[], receipts=[], retries=[], journal=[]), "nonempty"),
        ]:
            t = fixture()
            action(t)
            if category is None:
                self.assertEqual(reject_categories(t), [])
            else:
                self.assertIn(category, reject_categories(t))
            cases.append((t, reject_categories(t)))

        # A lower declared and executed finality still violates the original minimum.
        t = fixture()
        update_receipt(t, 0, 144, 4, 1000)
        t["receipts"][0]["finality"] = 1000
        cases.append((t, ["envelope"]))

        # Change the body, receipt and journal hook together. The source still disagrees.
        t = fixture()
        update_receipt(t, 1, 376, 8, 9999)
        t["journal"][0]["order"] = 9999
        cases.append((t, ["burn_pairing"]))

        # Charge one unit above the cap while preserving both total and supply.
        t = fixture("alternate")
        update_receipt(t, 0, 312, 32, 41)
        t["receipts"][0].update(fee=41, net=298, credit=298, collected=41)
        t["journal"][0]["net"] = 298
        self.assertTrue(issue(t)[0]["balanced"])
        cases.append((t, ["mint"]))

        # A complete nonce collision, even with the matching event and journal.
        t = fixture()
        same = t["receipts"][0]["nonce"]
        update_receipt(t, 1, 12, 32, int(same, 16))
        t["receipts"][1]["nonce"] = t["journal"][0]["nonce"] = same
        cases.append((t, ["nonce_uniqueness"]))

        # Accept the largest uint256 gross value when the fee is one less.
        t = fixture("baseline")
        b, m, p = t["burns"][0], t["receipts"][0], t["journal"][0]
        full = 2**256 - 1
        for offset, n in [(216, full), (280, full - 1)]:
            b["message"] = edit(b["message"], offset, 32, n)
            update_receipt(t, 0, offset, 32, n)
        update_receipt(t, 0, 312, 32, full - 1)
        b.update(amount=full, debit=full, destroyed=full, maxFee=full - 1)
        m.update(fee=full - 1, collected=full - 1, net=1, credit=1, issued=full)
        p["net"] = 1
        cases.append((t, []))

        source = ["import CCTP"]
        for i, (t, failed) in enumerate(cases):
            self.assertEqual(reject_categories(t), failed)
            report, generated = issue(t)
            self.assertEqual(report["accepted"], not failed)
            source.append(generated.removeprefix("import CCTP").replace("Replay", f"Case{i}"))
        source.append((ROOT / "scripts/pair.lean.in").read_text())
        result = subprocess.run(["lake", "env", "lean", "--trust=0", "-DwarningAsError=true",
                                 "-s64000", "--stdin"], input="\n".join(source).encode(),
                                cwd=ROOT, timeout=180, capture_output=True)
        self.assertEqual(result.returncode, 0, (result.stdout + result.stderr)[-2500:])

    def test_raw_evm_calls(self):
        original = read(RAW / "good.calls.json")
        for name in ("good", "bad"):
            book = read(RAW / (name + ".journal.json"))
            self.assertEqual(extract(original, book), fixture(name))
        for change in [
            lambda x: x["burns"][0]["logs"][3].update(address=x["route"]["sender"]),
            lambda x: x["burns"][0]["logs"].pop(),
            lambda x: x["burns"][0].update(payer=x["route"]["sender"]),
            lambda x: x["receipts"][0]["logs"].reverse(),
            lambda x: x["receipts"][1]["logs"][0].update(data="0x" + "00" * 32),
            lambda x: x["receipts"][0]["logs"][-1].update(topics=["0x00"]),
            lambda x: x["retries"][0].update(revertData="0x"),
            lambda x: x["retries"][0].update(logs=[{}]),
        ]:
            raw = deepcopy(original)
            change(raw)
            with self.assertRaises(ValueError):
                extract(raw, [])
        for tx, offset in [(original["burns"][0], 32*6), (original["receipts"][0], 32*2)]:
            # Reject alternate dynamic offsets even if the contents look valid.
            event = tx["logs"][-1]
            data = event["data"]
            for corrupt in [edit(data, offset, 32, 0), data[:-2] + "01", data + "00"]:
                event["data"] = corrupt
                with self.assertRaises(ValueError):
                    extract(original, [])
            event["data"] = data


if __name__ == "__main__":
    unittest.main(verbosity=2)
