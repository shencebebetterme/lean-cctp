# Lean CCTP

Reconcile a closed batch of CCTP V2 token burns, destination mints and journal postings in Lean 4.

[中文](README.zh-CN.md) · [Import a batch](docs/trace.md) · [Proof](CCTP/Settlement.lean) · [LeanFactory](https://github.com/shencebebetterme/LeanFactory) · [Native EVM receipts](docs/rpc.md) · [Circle GET archive](docs/iris.md)

> **Both orders received 1,000,000 units. Both were booked against the wrong receipt.**

Two burns completed in reverse order. The destination contracts minted the right amounts and rejected both retries. A deliberately faulty SQLite join paired each source order with the receipt at the same row position. It preserved the net total of 2,000,000, the collected fee of 27 and every token movement.

| Source order | Burn | Fee | Destination arrival | Recipient | Recipient in the faulty journal |
|---|---:|---:|---:|---|---|
| 4101 | 1,000,027 | 27 | 2 | `0x22d4…e32b` | `0xe11b…882d` |
| 4102 | 1,000,000 | 0 | 1 | `0xe11b…882d` | `0x22d4…e32b` |

The [two journal exports](examples/raw/) come from the **same** in-memory EVM calls. There is a second trap for indexers. The two distinct 32-byte nonces both end in the same 64-bit value, 17. Use the full nonce within the destination deployment. To join a burn to a received message, this application supplies a unique eight-byte order ID in `hookData`. The source nonce is still zero.

## Run offline

Use [Lean 4.35.0](lean-toolchain) and Python 3.10+ from this repository root. The recorded cases need no Node packages or blockchain connection.

```sh
lake build
python3 -S scripts/verify.py examples/good.json
python3 -S scripts/verify.py examples/bad.json   # expected exit 1
```

| Recording | Burned | Posted | Fees | Exit |
|---|---:|---:|---:|---:|
| [One finalized mint](examples/baseline.json) | 1,000,000 | 1,000,000 | 0 | 0 |
| [Match orders by hook](examples/good.json) | 2,000,027 | 2,000,000 | 27 | 0 |
| [Fee at cap and finality above request](examples/alternate.json) | 806 | 766 | 40 | 0 |
| [Match by arrival position](examples/bad.json) | 2,000,027 | 2,000,000 | 27 | 1 |

In the failed case, `verified: true` means the kernel checked the rejection proof. Only `checks.posting_pairing` fails. Compare the two entries in `missing` with those in `unexpected` by nonce to locate both incorrect order IDs. Exit 2 means a format, input, tool or certificate error.

### Audit the original EVM logs and a journal

```sh
out=$(mktemp -d)
python3 -S scripts/from_logs.py examples/raw/good.calls.json \
  examples/raw/bad.journal.json "$out/window.json"
cmp "$out/window.json" examples/bad.json
python3 -S scripts/verify.py "$out/window.json" --write "$out/Rejected.lean"   # exit 1
python3 -S scripts/verify.py "$out/window.json" --verify "$out/Rejected.lean"  # exit 1
```

[Import instructions](docs/trace.md) describe the exact event and balance data needed for another batch. The certificate binds the normalized JSON bytes by SHA-256 and includes the typed messages. Verification regenerates the source, compares it byte for byte and runs only the regenerated source through `lean --trust=0`.

### Keep the raw evidence and check the deployment

A transmitter can be replaced in both the raw header and its matching events without changing the normalized window. Shifting a balance and its prior reading together can leave every delta intact. The optional [import audit](scripts/audit.py) checks an independently supplied deployment and binds the original bytes alongside the Lean proof.

```sh
out=$(mktemp -d)
set -- --window config/local-deployment.json examples/raw/good.calls.json examples/raw/good.journal.json
python3 -S scripts/audit.py "$@" --write "$out/batch"
python3 -S scripts/audit.py "$@" --verify "$out/batch"
```

Repeat `--window EXPECTED CALLS JOURNAL` to audit several exports together. [CCTP.Audit](CCTP/Audit.lean) checks both transmitters, the source minter, the complete route and the original balance readings. In a passing batch, each destination chain ID, transmitter and full nonce identifies exactly one journal posting across the windows. The [audit guide](docs/trace.md#bind-the-original-evidence) covers retention, independent digest checks and the live overlap test.

## What Lean establishes

- [Wire.roundtrip](CCTP/Wire.lean) proves that decoding and reassembling the 148-byte header, 228-byte burn prefix and eight-byte hook recovers every input byte. Only nonce, executed finality, fee and expiration may change in relay.
- [The model](CCTP/Model.lean) checks the route, destination caller, finality, expiration, fee cap, emitted body, token movements, nonce consumption and any subsequent retries. Matching uses two permutations so each table may arrive in a different order.
- [CCTP.sound](CCTP/Settlement.lean) derives a unique receipt and exact posting for each burn. The net credit plus collected fee equals the source debit per order and in total. `CCTP.complete` lets the negative certificate prove `¬ CCTP.Valid sample`.
- [Valid.mispaired](CCTP/Settlement.lean) proves that exchanging settlement details between the first two orders of **any** valid journal preserves the total and the multiset of transfers yet invalidates attribution. [The paired test](scripts/pair.lean.in) applies this proof to the actual SQL results.

## Recreate the calls

```sh
./scripts/check.sh                   # offline suite, leanchecker and axiom audit
npm ci --ignore-scripts --no-audit --no-fund
npm run fetch                        # pinned contracts and two submodules
./scripts/check.sh --evm             # full suite and live comparison
node scripts/capture.mjs "$(mktemp -d)/capture" --raw
```

The optional capture uses Node 22.14+ (tested with 24.15.0), Git and [locked development dependencies](package-lock.json). It compiles Circle's [MessageTransmitterV2](https://github.com/circlefin/evm-cctp-contracts/blob/4061786a5726bc05f99fcdb53b0985599f0dbaf7/src/v2/MessageTransmitterV2.sol), [TokenMessengerV2](https://github.com/circlefin/evm-cctp-contracts/blob/4061786a5726bc05f99fcdb53b0985599f0dbaf7/src/v2/TokenMessengerV2.sol), [TokenMinterV2](https://github.com/circlefin/evm-cctp-contracts/blob/4061786a5726bc05f99fcdb53b0985599f0dbaf7/src/v2/TokenMinterV2.sol) and proxy with Solidity 0.7.6. [Two local EthereumJS instances](scripts/evm.mjs) run the actual contracts. [The capture](scripts/capture.mjs) also tests rejection at the exact expiry block, above the fee cap and at finality 499.

**Scope.** This is a local integration test with [six-decimal test tokens](scripts/LocalAsset.sol) and a disposable local attester. No public transactions or real funds are involved. The fault is in the example SQL, with no claim of a Circle contract defect. Lean trusts the route registration, window completeness, external attestation, ABI extraction and state observations. It establishes accounting consistency for the supplied window. Consensus, transaction authenticity, the Solidity implementation itself and balances outside that window remain external.

## Audit a native JSON-RPC export

The [RPC adapter](docs/rpc.md) accepts standard EVM headers, selected direct transactions, receipts and historical token reads. It checks every raw topic and ABI payload, including the exact **beneficiary Transfer** location. The journal must supply its own six-part location for that transfer. The old accounting proof alone cannot distinguish two exchanged locations.

```sh
lake build
out=$(mktemp -d)
d=examples/rpc-plain
python3 -S scripts/rpc.py "$d/deployment.json" "$d/source.json" "$d/destination.json" "$d/journal.json" --write "$out/audit"
python3 -S scripts/rpc.py "$d/deployment.json" "$d/source.json" "$d/destination.json" "$d/journal.json" --verify "$out/audit"
```

| Local Ganache capture | Direct source call | Token events | Result |
|---|---|---|---|
| [Order in the hook](examples/rpc/) | `depositForBurnWithHook` | Six-decimal test ERC-20 | Accepted |
| [External order mapping](examples/rpc-plain/) | `depositForBurn` | Circle FiatTokenV2_2 and proxy, test balances | Accepted |
| [Exchanged transfer keys](examples/rpc-swapped.json) | Same hook transactions | Both payments and total unchanged | Proved invalid |
| [Replacement branch](examples/rpc/rollback.json) | Same source transactions | Both destination mints disappeared | Pending |

[Valid.provenance](CCTP/RPC.lean) gives witnesses for each source burn and destination receipt. [The paired proof](scripts/rpc_pair.lean.in) shows why the full keyed journal is necessary. Only the combined verdict authorizes reconciliation within this model. The verifier has no wallet or network client. The local exercise uses public test attestations. Receipt authenticity, completeness of the selected window, order mappings, authoritative chain selection and consensus remain outside the proof.

## Build plain-burn links from saved GET responses

The [offline Iris adapter](docs/iris.md) joins merchant orders to the original transaction hash, full native nonce and exact message and attestation consumed on the destination. An accepted proof emits the [existing deployment format](examples/rpc-plain/deployment.json). A pending final poll withholds the output. Swapping only two [equal-net recipients](examples/iris/orders-swapped.json) preserves every bridge and API observation while the [joint proof](CCTP/Iris.lean) rejects the merchant assignment. The HTTP envelopes are simulated from real local Circle contract executions. The adapter trusts the source of the archived responses and merchant records.

[LeanFactory project catalogue](https://github.com/shencebebetterme/LeanFactory/blob/main/PROJECTS.md#lean-cctp)
