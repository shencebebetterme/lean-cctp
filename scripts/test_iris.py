"""Offline tests of the independent merchant and simulated GET response path."""
from copy import deepcopy
from hashlib import sha256
import json
from pathlib import Path
from shutil import copytree
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest

from audit import load
from iris import INPUTS, build, seal
from iris_data import archive, observation
from test_rpc import BASE, PLAIN, combined, compile_source, edit
from verify import ROOT

I = BASE / "iris"
FEED = I / "responses"


def paths():
    return [(I if k in ("registration", "orders") else PLAIN) / (k + ".json") for k in INPUTS]


def cli(cwd, *args):
    return subprocess.run([sys.executable, "-S", ROOT / "scripts/iris.py", *args],
                          capture_output=True, cwd=cwd, timeout=180)


def raw(path):
    return json.loads(path.read_bytes())


def save(path, value):
    path.write_text(json.dumps(value, indent=2)+"\n")


def response(name="fast.json"):
    return raw(FEED / name)


def to_record(body):
    return observation(200, 0, int(body["sourceTxHash"], 16), body)


def message_edit(body, offset, width, value):
    m = body["messages"][0]
    m["message"] = edit(m["message"], offset, width, value)
    # Keep decoded claims out of the way to isolate raw-message controls.
    m["decodedMessage"] = None


class Iris(unittest.TestCase):
    def test_cli_projection_and_refutation(self):
        with TemporaryDirectory() as tmp:
            d = Path(tmp)
            proofs = []
            for code, name in [(0, "Good"), (1, "Swapped")]:
                out = d / name
                src = paths()
                if code:
                    src[1] = I / "orders-swapped.json"
                issue = cli(d, *src, FEED, "--write", out)
                self.assertEqual(issue.returncode, code, issue.stderr)
                report = json.loads(issue.stdout)
                self.assertTrue(report["verified"])
                self.assertEqual(report["origin"], "synthetic-local")
                self.assertEqual(report["accepted"], not code)
                self.assertEqual(report["matched"], [[True, False], [False, True]])
                self.assertEqual([k for k, v in report["checks"].items() if not v], ["orders"] if code else [])
                self.assertTrue(all(report["rpcChecks"].values()))
                for k, path in zip(INPUTS, src, strict=True):
                    self.assertEqual(sha256(path.read_bytes()).hexdigest(), report["inputs"][k]["sha256"])
                for path in FEED.iterdir():
                    digest = report["inputs"]["responses"][path.name]["sha256"]
                    self.assertEqual(digest, sha256(path.read_bytes()).hexdigest())
                self.assertEqual(raw(out / "report.json"), report)
                self.assertEqual((out / "deployment.json").exists(), not code)
                proofs.append((name, (out / "Proof.lean").read_text()))
                verify = cli(d, *src, FEED, "--verify", out)
                self.assertEqual(verify.returncode, code, verify.stderr)
                self.assertEqual(verify.stdout, issue.stdout)
                self.assertEqual(cli(d, *src, FEED, "--write", out).returncode, 2)
            compile_source(combined(proofs) + "\n" + (ROOT / "scripts/iris_pair.lean.in").read_text())
            good = d / "Good"
            self.assertEqual((good / "deployment.json").read_bytes(), (PLAIN / "deployment.json").read_bytes())
            p = subprocess.run([sys.executable, "-S", ROOT / "scripts/rpc.py", good / "deployment.json",
                                *paths()[2:], "--write", d / "bridge"], capture_output=True, cwd=d, timeout=180)
            self.assertEqual(p.returncode, 0, p.stderr)
            self.assertTrue((good / "Proof.lean").read_bytes().startswith((d / "bridge/Proof.lean").read_bytes()))
            self.assertEqual(cli(d, *paths(), FEED, "--verify", d / "Swapped").returncode, 2)
            marker = d / "marker"
            for name in ["Proof.lean", "report.json", "deployment.json"]:
                file = good / name
                saved = file.read_bytes()
                file.write_bytes(saved + f'\n#eval IO.FS.writeFile "{marker}" "bad"\n'.encode())
                self.assertEqual(cli(d, *paths(), FEED, "--verify", good).returncode, 2)
                self.assertFalse(marker.exists())
                file.write_bytes(saved)
            copy = copytree(FEED, d / "feed")
            for file in copy.iterdir():
                saved = file.read_bytes()
                file.write_bytes(saved+b"\n")
                self.assertEqual(cli(d, *paths(), copy, "--verify", good).returncode, 2)
                file.write_bytes(saved)

    def test_pending_and_manifest(self):
        with TemporaryDirectory() as tmp:
            d = Path(tmp)
            folder = copytree(FEED, d / "feed")
            manifest = folder / "manifest.json"
            waiting = folder / "waiting.json"
            original = raw(manifest)
            req = original["requests"][0]
            # Earlier successful responses do not override a final pending poll.
            for status, doc in [(404, {"error": "not observed"}), (200, {"messages": []}),
                                (200, raw(waiting)), (200, {"messages": [{"status":"pending"}]})]:
                cfg = deepcopy(original)
                cfg["requests"] = cfg["requests"][1:] + [{**req, "httpStatus": status}]
                save(manifest, cfg)
                save(waiting, doc)
                result = cli(d, *paths(), folder, "--write", d / "never")
                self.assertEqual(result.returncode, 3, result.stderr)
                self.assertFalse((d / "never").exists())
                self.assertTrue(json.loads(result.stdout)["pending"])
            save(waiting, response("waiting.json"))
            for mutation in [
                lambda x: x.update(origin="unknown.test"),
                lambda x: x["requests"][0].update(method="POST"),
                lambda x: x["requests"][0].update(httpStatus=429),
                lambda x: x["requests"][0].update(path=req["path"]+"&nonce=1"),
                lambda x: x["requests"][0].update(path=req["path"].replace("messages/0", "messages/6")),
                lambda x: x["requests"][0].update(file="../waiting.json"),
                lambda x: x["requests"][0].update(file="manifest.json"),
                lambda x: x["requests"].append(req),
                lambda x: x["requests"].pop(),
            ]:
                cfg = deepcopy(original)
                mutation(cfg)
                save(manifest, cfg)
                with self.assertRaises(ValueError):
                    build(paths(), folder)
            save(manifest, original)
            waiting.unlink()
            waiting.symlink_to(FEED / "waiting.json")
            with self.assertRaisesRegex(ValueError, "symlink"):
                archive(folder)
            waiting.unlink()
            waiting.write_text('{"messages":[],"messages":[]}')
            with self.assertRaisesRegex(ValueError, "duplicate"):
                archive(folder)
            inputs = paths()
            inputs[0] = PLAIN / "deployment.json"
            with self.assertRaisesRegex(ValueError, "manual links"):
                build(inputs, FEED)

    def test_formats_and_consistency(self):
        for mutate in [
            lambda doc, m: doc["messages"].append(m),
            lambda doc, m: doc.update(sourceTxHash="0x12"),
            lambda doc, m: m.update(cctpVersion=True),
            lambda doc, m: m.update(eventNonce="0x11"),
            lambda doc, m: m.update(eventNonce=str(2**256)),
            lambda doc, m: m.update(message=m["message"] + "00"),
            lambda doc, m: m.update(status="submitted"),
            lambda doc, m: m.update(attestation="PENDING"),
            lambda doc, m: m.update(forwardState="FAILED"),
            lambda doc, m: m["decodedMessage"].update(extra="unknown"),
            lambda doc, m: m["decodedMessage"].update(messageBody="0x00"),
            lambda doc, m: m["decodedMessage"]["decodedMessageBody"].update(amount="1e6"),
            lambda doc, m: m["decodedMessage"]["decodedMessageBody"].update(amount=1_000_000),
            lambda doc, m: m["decodedMessage"]["decodedMessageBody"].update(feeExecuted="-1"),
        ]:
            doc = response()
            mutate(doc, doc["messages"][0])
            with self.assertRaises(ValueError):
                to_record(doc)
        feed = archive(FEED)
        docs = {k: raw(p) for k, p in zip(INPUTS, paths(), strict=True)}
        ids = {k: load(p)[1] for k, p in zip(INPUTS, paths(), strict=True)}
        conflict = response()
        message_edit(conflict, 12, 32, 17)
        feed[2].append(to_record(conflict))
        with self.assertRaisesRegex(ValueError, "ambiguous native nonce"):
            seal(docs, ids, feed)

    def test_kernel_interventions(self):
        cases = []
        def add(field=None, bodies=None, mutate=None, fast=None):
            origin, meta, _, files, last = archive(FEED)
            docs, ids = {}, {}
            for k, p in zip(INPUTS, paths(), strict=True):
                docs[k], ids[k] = load(p)
            if mutate:
                mutate(docs)
            if bodies is None:
                bodies = [response("standard.json"), response()]
            if fast:
                fast(bodies[-1]["messages"][0])
            rows = list(map(to_record, bodies))
            if len(rows) == 3:
                files.append("revision.json")
            report, bundle = seal(docs, ids, (origin, meta, rows, files, last))
            if field:
                self.assertFalse(report["checks"][field], report)
                self.assertNotIn("deployment.json", bundle)
            else:
                self.assertTrue(report["accepted"], report)
            cases.append((f"Case{len(cases)}", bundle["Proof.lean"].decode()))
            return report

        add(mutate=lambda d: d["orders"].reverse())
        add("orders", mutate=lambda d: d["orders"][1].update(net=999_999))
        add("orders", mutate=lambda d: d["orders"][1].update(maxFee=1))
        add("orders", mutate=lambda d: d["orders"][1].update(chainId=31336))
        add("rpc", mutate=lambda d: d["journal"][0]["key"].update(logIndex=0))
        add("rpc", mutate=lambda d: d["destination"]["receipts"][0].update(status="0x0"))
        add("rpc", mutate=lambda d: d["source"]["receipts"][1]["logs"].pop(-2))
        add(fast=lambda m: m.update(decodedMessage=None, eventNonce=str(int(m["eventNonce"],16))))
        add(fast=lambda m: m["decodedMessage"].update(destinationCaller="0x"+"00"*12+
                                                        m["decodedMessage"]["destinationCaller"][2:]))
        add("messages", fast=lambda m: m.update(eventNonce="17"))
        add("messages", fast=lambda m: m.update(cctpVersion=1))
        add("messages", fast=lambda m: m.update(attestation=m["attestation"][:-2]))
        add("messages", fast=lambda m: m["decodedMessage"].update(nonce="17"))
        add("messages", fast=lambda m: m["decodedMessage"].update(sourceDomain="1"))
        add("messages", fast=lambda m: m["decodedMessage"].update(finalityThresholdExecuted="2000"))
        add("messages", fast=lambda m: m["decodedMessage"].update(messageBody="0x"+"00"*228))
        for key, value in [("feeExecuted","0"), ("expirationBlock","109"), ("hookData","0x00"),
                           ("mintRecipient","0x"+"01"*20), ("amount","1000000"), ("maxFee","0")]:
            add("messages", fast=lambda m: m["decodedMessage"]["decodedMessageBody"].update({key:value}))
        add("revisions", fast=lambda m: m.update(destinationMintTxHash="0x"+"77"*32))
        add("consumed", fast=lambda m: m.update(attestation=response("standard.json")["messages"][0]["attestation"]))
        # Simulated historical records. No additional API calls or signatures.
        # A refresh may change expiry/finality, never the intent or fee.
        standard, fast = response("standard.json"), response()
        earlier = response()
        message_edit(earlier, 344, 32, 22)
        self.assertEqual(add(bodies=[standard, earlier, fast])["matched"][-2:], [[False, False], [False, True]])
        self.assertEqual(add(bodies=[standard, fast, earlier])["matched"][-2:], [[False, True], [False, False]])
        add("consumed", bodies=[standard, earlier])
        changed_signature = response()
        changed_signature["messages"][0]["attestation"] = standard["messages"][0]["attestation"]
        # The correct message and the correct signature appear in different snapshots.
        add("consumed", bodies=[standard, earlier, changed_signature])
        add(bodies=[standard, fast, fast])
        for offset, n, value, field in [(312,32,26,"revisions"), (184,32,34,"revisions"),
                                        (4,4,5,"revisions"), (148,4,2,"revisions"),
                                        (144,4,500,"messages"), (144,4,2000,None)]:
            other = response()
            message_edit(other, offset, n, value)
            add(field, bodies=[standard, other, fast])
        # Same domain, two full raw responses cross-filed under opposite hashes.
        docs = {k: raw(p) for k, p in zip(INPUTS, paths(), strict=True)}
        ids = {k: load(p)[1] for k, p in zip(INPUTS, paths(), strict=True)}
        feed = archive(FEED)
        a, b = feed[2]
        a["requestHash"], b["requestHash"] = b["requestHash"], a["requestHash"]
        report, output = seal(docs, ids, feed)
        self.assertFalse(report["checks"]["messages"])
        self.assertFalse(report["checks"]["rpc"])
        cases.append(("Mixed", output["Proof.lean"].decode()))
        for i in range(0, len(cases), 5):
            compile_source(combined(cases[i:i+5]))

    def test_contract_expiry_observations(self):
        trail = raw(I / "expiry.json")
        self.assertEqual(trail["method"], "eth_call")
        self.assertEqual(len(trail["steps"]), 6)
        for block in (107,108,109):
            pair = [x for x in trail["steps"] if x["block"] == block]
            self.assertEqual(len(pair), 2)
            self.assertEqual(pair[0]["blockHash"], pair[1]["blockHash"])
            for x, name in zip(pair, ["standard.json", "fast.json"], strict=True):
                row = response(name)["messages"][0]
                self.assertEqual(x["transactionHash"], row["destinationMintTxHash"])
                self.assertEqual(x["expiry"], int(row["decodedMessage"]["decodedMessageBody"]["expirationBlock"]))
                self.assertEqual(x["reverted"], x["expiry"] > 0 and block >= x["expiry"])
                if x["reverted"]:
                    self.assertIn(b"Message expired and must be re-signed", bytes.fromhex(x["result"][2:]))
                else:
                    self.assertEqual(int(x["result"],16), 1)


if __name__ == "__main__":
    unittest.main(verbosity=2)
