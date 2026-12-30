"""Exercise independent deployment, raw evidence binding and batch claims."""
from hashlib import sha256
import json
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import audit
from from_logs import extract, read
from verify import ROOT

EXAMPLES = ROOT / "examples"
EXPECTED = ROOT / "config/local-deployment.json"
CALLS = EXAMPLES / "raw/good.calls.json"
JOURNAL = EXAMPLES / "raw/good.journal.json"
GOOD = (EXPECTED, CALLS, JOURNAL)
BAD = (EXPECTED, CALLS, EXAMPLES / "raw/bad.journal.json")
SUBSTITUTE = "0x" + "aa" * 20


def rewrite_contract(raw, field):
    """Change the registered contract and every impacted actual event together."""
    raw[field] = SUBSTITUTE
    if field == "sourceTransmitter":
        for b in raw["burns"]:
            b["logs"][-2]["address"] = SUBSTITUTE
    elif field == "destinationTransmitter":
        for r in raw["receipts"]:
            r["logs"][-1]["address"] = SUBSTITUTE
    else:
        assert field == "sourceMinter"
        for b in raw["burns"]:
            padded = "0x" + "00" * 12 + SUBSTITUTE[2:]
            b["logs"][0]["topics"][2] = b["logs"][-3]["topics"][1] = padded


class Audit(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name)
        self.out = self.home / "batch"

    def save(self, value):
        path = self.home / f"in-{len(list(self.home.iterdir()))}.json"
        path.write_bytes(value if type(value) is bytes else (json.dumps(value) + "\n").encode())
        return path

    def cli(self, status, *args):
        result = subprocess.run([sys.executable, "-E", "-S", ROOT / "scripts/audit.py", *args],
                                cwd=self.home, capture_output=True, timeout=300)
        self.assertEqual(result.returncode, status, result.stderr)
        if status == 2:
            self.assertNotIn(b"Traceback", result.stderr)
            return result.stderr
        report = json.loads(result.stdout)
        self.assertTrue(report["verified"])
        self.assertEqual(report["accepted"], status == 0)
        return report

    def test_cli_and_manifest(self):
        for name, paths, status in [("good", GOOD, 0), ("bad", BAD, 1)]:
            with self.subTest(name=name):
                folder = self.home / name
                report = self.cli(status, "--window", *paths, "--write", folder)
                manifest = read(folder / "manifest.json")
                seal = sha256((folder / "manifest.json").read_bytes()).hexdigest()
                self.assertEqual(report["manifestSha256"], seal)
                self.assertEqual(report["windows"], [not status])
                self.assertEqual(manifest["windows"][0]["deployment"], read(EXPECTED))
                for k, path in zip(("expected", "calls", "journal"), paths, strict=True):
                    self.assertEqual(manifest["windows"][0][k]["sha256"], sha256(path.read_bytes()).hexdigest())
                trace = (folder / "window-1.json").read_bytes()
                self.assertEqual(trace, (EXAMPLES / f"{name}.json").read_bytes())
                self.assertEqual(manifest["windows"][0]["normalized"]["sha256"], sha256(trace).hexdigest())
                self.assertEqual(manifest["proof"]["sha256"], sha256((folder / "Batch.lean").read_bytes()).hexdigest())
                for code in ("scripts/from_logs.py", "scripts/audit.py", "CCTP/Audit.lean", "CCTP/Settlement.lean", "CCTP.lean"):
                    self.assertEqual(manifest["code"]["sources"][code], sha256((ROOT / code).read_bytes()).hexdigest())
                self.assertIn(b"new directory", self.cli(2, "--window", *paths, "--write", folder))
                moved = folder.rename(self.home / f"moved-{name}")
                copies = [self.save(p.read_bytes()) for p in paths]
                checked = self.cli(status, "--window", *copies, "--verify", moved, "--expect-sha256", seal)
                self.assertEqual(report, checked)
                self.assertIn(b"SHA-256 mismatch", self.cli(
                    2, "--window", *copies, "--verify", moved, "--expect-sha256", "0" * 64))

    def test_raw_inputs_and_bundle_edits(self):
        report = audit.audit([GOOD], write=self.out)
        for i, path in enumerate(GOOD):
            changed = list(GOOD)
            changed[i] = self.save(path.read_bytes() + b" ")
            with self.assertRaisesRegex(ValueError, "audit mismatch"):
                audit.audit([changed], verify=self.out)

        # A constant offset in both observations leaves every delta unchanged.
        # Even the legacy byte-identical normalized output cannot replace the raw evidence.
        raw = read(CALLS)
        for tx in raw["burns"]:
            for k in ("before", "after"):
                tx[k]["supply"] += 9
        self.assertEqual(extract(raw, read(JOURNAL)), read(EXAMPLES / "good.json"))
        changed = (EXPECTED, self.save(raw), JOURNAL)
        with self.assertRaisesRegex(ValueError, "audit mismatch"):
            audit.audit([changed], verify=self.out)
        second = self.home / "second"
        fresh = audit.audit([changed], write=second)
        self.assertTrue(fresh["accepted"])
        self.assertNotEqual(report["manifestSha256"], fresh["manifestSha256"])
        self.assertEqual((self.out / "window-1.json").read_bytes(), (second / "window-1.json").read_bytes())
        with self.assertRaisesRegex(ValueError, "SHA-256 mismatch"):
            audit.audit([changed], verify=second, pin=report["manifestSha256"])

        for name in ("manifest.json", "Batch.lean", "window-1.json"):
            path = self.out / name
            original = path.read_bytes()
            for mutation in (original + b" ", original[:-1]):
                path.write_bytes(mutation)
                with patch.object(audit, "run_local") as lean:
                    with self.assertRaisesRegex(ValueError, "audit mismatch"):
                        audit.audit([GOOD], verify=self.out)
                    lean.assert_not_called()
            path.write_bytes(original)
        revision = audit.revision()
        revision["sources"]["scripts/model.py"] = "0" * 64
        with patch.object(audit, "revision", return_value=revision):
            with self.assertRaisesRegex(ValueError, "audit mismatch"):
                audit.audit([GOOD], verify=self.out)
        (self.out / "extra").write_bytes(b"")
        with self.assertRaisesRegex(ValueError, "bundle contents"):
            audit.audit([GOOD], verify=self.out)
        (self.out / "extra").unlink()

        # Even a forged manifest updated to agree with a hostile proof is data only.
        marker = self.home / "executed"
        script = self.out / "Batch.lean"
        script.write_bytes(script.read_bytes() + f'\n#eval IO.FS.writeFile "{marker}" "bad"\n'.encode())
        manifest = read(self.out / "manifest.json")
        manifest["proof"].update(audit.fingerprint(script.read_bytes()))
        (self.out / "manifest.json").write_bytes(audit.encoded(manifest))
        self.assertIn(b"audit mismatch", self.cli(2, "--window", *GOOD, "--verify", self.out))
        self.assertFalse(marker.exists())

    def test_contract_and_route_substitution(self):
        for k in audit.CONTRACTS:
            raw = read(CALLS)
            rewrite_contract(raw, k)
            # This is a real ambiguity at the old normalization boundary.
            self.assertEqual(extract(raw, read(JOURNAL)), read(EXAMPLES / "good.json"))
            err = self.cli(2, "--window", EXPECTED, self.save(raw), JOURNAL, "--write", self.out)
            self.assertIn(f"deployment mismatch at {k}".encode(), err)
            self.assertFalse(self.out.exists())
        for k, width in audit.ROUTE.items():
            expected = read(EXPECTED)
            expected["route"][k] = expected["route"][k] + 1 if width > 0 else SUBSTITUTE
            with self.assertRaisesRegex(ValueError, f"deployment mismatch at {k}"):
                audit.rebuild([(self.save(expected), CALLS, JOURNAL)])
        original = read(EXPECTED)
        for value in [None, {**original, "sourceMinter": "0x" + "00" * 20},
                      {**original, "destinationTransmitter": "0x00"},
                      {**original, "sourceTransmitter": "0xff\n#eval true"},
                      {**original, "additional": "x"}, {**original, "version": True},
                      EXPECTED.read_bytes().replace(b'"version": 1', b'"version": 1, "version": 1'),
                      EXPECTED.read_bytes().replace(b'"source": 0', b'"source": 0.0')]:
            with self.assertRaises(ValueError):
                audit.rebuild([(self.save(value), CALLS, JOURNAL)])
        for bad in [[], [GOOD] * 9]:
            with self.assertRaisesRegex(ValueError, "windows"):
                audit.rebuild(bad)

    def test_deployment_scoped_reuse(self):
        rows = read(JOURNAL)
        split = []
        for i in (0, 1):
            raw = read(CALLS)
            raw["burns"] = [raw["burns"][i]]
            for k in ("receipts", "retries"):
                raw[k] = [raw[k][1-i]]
            split.append((EXPECTED, self.save(raw), self.save([rows[i]])))
        # Both low 64-bit suffixes equal 17. Full keys are distinct.
        accepted = self.cli(0, "--window", *split[0], "--window", *split[1], "--write", self.out)
        self.assertEqual(accepted["duplicates"], [])
        self.assertEqual(accepted["receipts"], 2)
        self.assertIn(b"audit mismatch", self.cli(
            2, "--window", *split[1], "--window", *split[0], "--verify", self.out))
        # One of the two windows overlaps the full export. All pass individually.
        args = ("--window", *split[0], "--window", *GOOD)
        folder = self.home / "overlap"
        rejected = self.cli(1, *args, "--write", folder)
        self.assertEqual(rejected["windows"], [True, True])
        self.assertEqual(rejected["duplicates"], [
            dict(first=0, again=2, chainId=31337, nonce=rows[0]["nonce"],
                 destinationTransmitter=read(EXPECTED)["destinationTransmitter"])])
        self.assertEqual(rejected, self.cli(1, *args, "--verify", folder))
        self.assertIn("theorem collision_0", (folder / "Batch.lean").read_text())

        # A source-side change cannot partition the destination's nonce store.
        # A different transmitter or destination chain has a separate key space.
        for field in ("sourceTransmitter", "destinationTransmitter", "destinationChainId"):
            expected, calls, journal = map(read, GOOD)
            if field == "destinationChainId":
                expected["route"][field] = calls["route"][field] = 31338
                for row in journal:
                    row["chainId"] = 31338
            else:
                expected[field] = SUBSTITUTE
                rewrite_contract(calls, field)
            alt = [self.save(x) for x in (expected, calls, journal)]
            collision = field == "sourceTransmitter"
            result = self.cli(int(collision), "--window", *GOOD, "--window", *alt,
                              "--write", self.home / field)
            self.assertEqual(len(result["duplicates"]), 2 if collision else 0)
            self.assertEqual(result["windows"], [True, True])

    def test_kernel_rechecks_absolute_reads(self):
        # These are trusted, locally constructed Lean edits to the typed record.
        # Never feed supplied files to the Lean process.
        _, files = audit.rebuild([GOOD])
        extra = """
open CCTP.Audit
def one : Window := Batch.sample[0]'(by decide +kernel)
example : ¬ Window.Measured {one with burns := []} := by decide +kernel
example : ¬ Window.Measured {one with receipts := one.receipts.modify 0 fun r =>
    {r with before := {r.before with supply := r.before.supply + 1}}} := by decide +kernel
example : ¬ Window.Measured {one with retries := one.retries.modify 0 fun r =>
    {r with after := {r.after with user := r.after.user + 1}}} := by decide +kernel
example : ¬ Window.Aligned {one with observed :=
    {one.observed with sourceMinter := one.observed.sourceMinter + 1}} := by decide +kernel
example : ¬ Valid [one, one] := by
  intro h
  have reuse : check [one, one] = false := by decide +kernel
  exact Bool.false_ne_true (reuse.symm.trans (checked_iff.mpr h))
"""
        audit.run_local(["lake", "env", "lean", "--trust=0", "-s64000", "-DwarningAsError=true", "--stdin"],
                        files["Batch.lean"] + extra.encode())


if __name__ == "__main__":
    unittest.main(verbosity=2)
