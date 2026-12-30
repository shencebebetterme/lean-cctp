# Import a CCTP V2 settlement window

[中文](trace.zh-CN.md) · [Quick start](../README.md) · [Normalized example](../examples/good.json) · [Raw example](../examples/raw/good.calls.json)

Use this profile after closing a batch on **one source and one destination deployment**. Every source burn must have a successful receipt and one posted row. Route pending transfers to a separate queue. A missing receipt in an open window cannot establish a lost transfer.

The release covers EVM addresses, 1:1 token accounting, a dedicated fee recipient and an application that puts a unique nonzero big-endian uint64 order ID in the eight bytes of `depositForBurnWithHook`. Both message versions equal 1. The only accepted requested and executed finality values here are 1000 and 2000, with executed ≥ requested. These are application constraints. Other hooks and finality policies require a different profile.

## Two import paths

1. If you already export the fields below, save a normalized window and run `python3 -S scripts/verify.py window.json` after `lake build`.
2. If you have event logs, export [calls](../examples/raw/good.calls.json) and [SQL rows](../examples/raw/good.journal.json) separately. Keep integer token units. A standard-library Python adapter can reproduce the normalized export independently of the ethers decoder used during capture.

```sh
out=$(mktemp -d)
python3 -S scripts/from_logs.py examples/raw/good.calls.json \
  examples/raw/good.journal.json "$out/window.json"
cmp "$out/window.json" examples/good.json
python3 -S scripts/verify.py "$out/window.json" --write "$out/Proof.lean"
python3 -S scripts/verify.py "$out/window.json" --verify "$out/Proof.lean"
```

### Exporting calls

- Keep the deployed application route and the source minter and two transmitter addresses. Read these from trusted configuration. CCTP domains and EVM chain IDs are separate identifiers.
- Export the selected `address`, `topics` and `data` fields of each log in call order. The strict adapter expects one bridge operation per group. Preserve all matching token transfers. It checks the event emitter, topics, zero-padding, dynamic offsets and lengths. For larger receipts, isolate a call using its execution trace before applying this adapter.
- A source group contains an ERC-20 transfer to the minter, an optional approval, a transfer to the zero address, `MessageSent`, and `DepositForBurn`. Record the payer and its token balance and total supply immediately before and after the call.
- For a successful destination group, save the actual `message` argument to `receiveMessage`, caller, beneficiary and destination `block.number`. Keep mint transfers to the recipient and, if positive, the fee collector, followed by `MintAndWithdraw` and `MessageReceived`. Read the beneficiary balance, fee balance, supply and `usedNonces` around that specific call. A block-wide delta can contain unrelated transfers.
- A retry group comes after the successful deliveries, with identical message bytes, the same balance and nonce reads, empty logs and the ABI revert data for `Nonce already used`. Omit this group if no retry was attempted. The raw importer accepts only this retry shape.
- Supply an independent journal JSON array. Export the order identifier attached by your application without recomputing or correcting it. A useful dry run is to compare the same calls against two versions of a SQL view.

The raw adapter fails on out-of-profile events and unsupported encodings. It makes no network requests. Preserve any source evidence separately. The proof covers the normalized window and assumes correct acquisition and extraction.

## Bind the original evidence

The original `from_logs.py` and `verify.py` path covers a normalized window. Its certificate omits the transmitter addresses, source minter, original ABI encoding and absolute balances. For a reproducible check of those inputs, use [`audit.py`](../scripts/audit.py). It rebuilds the Lean target locally. It reads the three original files on **both** issuance and verification.

1. Obtain a deployment registration from a separate trusted configuration. Use exactly the [example fields](../config/local-deployment.json), with integer `version` 1, a complete `route`, and 20-byte nonzero `sourceTransmitter`, `destinationTransmitter` and `sourceMinter`. Do not infer the expected addresses from the logs being audited. For the local EVM, [this script](../scripts/local_deployment.mjs) computes CREATE addresses from the known owners and deployment order without reading the logs.
2. Archive the exact registration, raw calls and independent journal. Keep the bundle and the printed `manifestSha256`. A digest stored separately under trusted controls lets an auditor detect substitution of the whole bundle together with its inputs.
3. Use the same checkout, toolchain and original inputs in the same order. File names and directories can change. Pass `--expect-sha256` with the independently saved digest when available.

```sh
out=$(mktemp -d)
set -- --window config/local-deployment.json examples/raw/good.calls.json examples/raw/good.journal.json
python3 -S scripts/audit.py "$@" --write "$out/batch" > "$out/report.json"
pin=$(python3 -S -c 'import json,sys; print(json.load(sys.stdin)["manifestSha256"])' < "$out/report.json")
python3 -S scripts/audit.py "$@" --verify "$out/batch" --expect-sha256 "$pin"
cmp "$out/batch/window-1.json" examples/good.json
```

The new directory contains `window-1.json` through `window-N.json` in input order, `Batch.lean` and `manifest.json`. The manifest commits to the exact bytes of every input and output, with byte counts and SHA-256 digests. It contains the registrations and the local source revision. `code.revisionSha256` hashes the sorted, indented JSON map of source file digests with a trailing newline. The map covers the audit importer, normalization and certificate code, Lean modules, Lake configuration and toolchain selection. `checkoutHead` records the Git HEAD when available, even for a modified checkout. Both fields are compared. Keep the source snapshot if it differs from the commit. Upstream capture software and installed binaries are outside this digest.

Verification regenerates every file from the original inputs. It compares the exact file set and bytes, rebuilds `CCTP.Audit` and sends only the newly generated source to Lean with `--trust=0`. A bundle cannot select the source paths or provide executable code. The bundle contains addresses and financial readings in clear text. Protect it like the original exports.

[The Lean audit](../CCTP/Audit.lean) compares the declared and observed deployment identities and checks the exact number of before/after snapshots. It relates the payer and supply decreases, recipient and fee credits, issued supply and nonce flags to the normalized records using additive equalities. Every accepted retry preserves all four destination readings. The raw ABI extraction, registration authority, observation timing, continuity between calls, transaction authenticity and completeness of the supplied history remain external. Independent storage of a digest protects integrity under that trust model. Anyone able to replace both the evidence and its trust anchors can produce a new bundle.

### Cross-window overlap

Repeat `--window` for up to eight windows, with at most 64 successful receipt rows in total. Each input has a 4 MiB limit. For a quick negative control, pass the same window twice.

```sh
out=$(mktemp -d)
set -- --window config/local-deployment.json examples/raw/good.calls.json examples/raw/good.journal.json
python3 -S scripts/audit.py "$@" "$@" --write "$out/overlap"   # expected exit 1
```

Each window passes alone. Both destination keys recur. `first` and `again` are zero-based positions in the concatenated list of **successful** receipts. Reverted retries do not count. Each key uses the destination EVM chain ID, destination transmitter address and complete 32-byte nonce. Changing a source contract cannot create a second destination nonce space. A different destination chain or transmitter can. Hook order IDs remain local to each window.

`scripts/check.sh --evm` also combines two freshly captured windows, baseline and good. Their independent local EVMs reset to the same deployment coordinates and reuse one nonce. The shared history is rejected even though both windows pass alone. This is an intentional test of overlapping exports. There is no persistent nonce database or evidence of a public-chain replay.

Exit 0 confirms a valid batch. Exit 1 confirms an accounting error or duplicate key. Both produce replayable evidence. A deployment mismatch, malformed input, changed bundle, changed revision or failed replay returns 2. Keep the original bundle directory dedicated to those generated files.

## Normalized schema

The top-level object has exactly `version` (integer 1), `route` and four lists with up to 16 rows each. Empty retries are allowed. JSON integers must be nonnegative. Domains and finality are uint32, orders uint64, nonce state flags 0 or 1 and token quantities uint256. Hex values use a `0x` prefix, 20 bytes for addresses, 32 for nonce, 384 for message and 236 for body. Duplicate keys, extra keys, floats and malformed widths are rejected. The CLI limits inputs to 4 MiB and proofs to 16 MiB.

| Field | Contents |
|---|---|
| `route` | `source`, `destination` domains, `destinationChainId`, source and destination TokenMessengers as `sender`, `receiver`, registered `burnToken`, `mintToken` and `feeRecipient` |
| `burns[]` | `message` from MessageSent, `order` from the hook, `depositor`, `beneficiary`, `amount`, `maxFee`, `minimum`, authorized destination `caller` (zero means unrestricted), payer balance decrease `debit` and supply decrease `destroyed` |
| `receipts[]` | Destination `message`, `block`, actual `caller`, `source`, `sender`, `nonce`, executed `finality`, event `body`, mint `beneficiary`, `token`, `net`, `fee` and the five effect fields below |
| Effects | Recipient, fee account and supply increases `credit`, `collected`, `issued`, plus `before` and `after` readings of the nonce state |
| `retries[]` | `message`, `reason`, `logs` count and effects. Normalized reason tags are `Nonce already used`, `other revert`, `success`. Only the first can pass and no token movement is allowed. |
| `journal[]` | `order`, full `nonce`, `beneficiary`, `net`, destination `chainId` and `token` |

## Byte layout and limits

[Circle’s guide](https://developers.circle.com/cctp/references/technical-guide) describes the [message header](https://github.com/circlefin/evm-cctp-contracts/blob/4061786a5726bc05f99fcdb53b0985599f0dbaf7/src/messages/v2/MessageV2.sol) and [burn body](https://github.com/circlefin/evm-cctp-contracts/blob/4061786a5726bc05f99fcdb53b0985599f0dbaf7/src/messages/v2/BurnMessageV2.sol). The model uses absolute byte offsets. The source and destination values must agree except for the following initially zero spans.

| First byte | Length | Relay value |
|---:|---:|---|
| 12 | 32 | Nonzero nonce, unique per destination window |
| 144 | 4 | Executed finality |
| 312 | 32 | Fee, bounded by maxFee |
| 344 | 32 | Expiration, either zero or strictly above the observed destination block |

Always use the value seen by Solidity as `block.number`, which can differ from the displayed L2 height. The order hook starts at byte 376. Any high padding bytes in address fields must be zero. The application disallows the fee account as a transfer beneficiary so their balance changes can be measured independently.

The [Python calculation](../scripts/model.py) unpacks sequentially while [Lean](../CCTP/Wire.lean) extracts fields by offset. A disagreement blocks certificate issuance. The report lists each failed category, both posting multiset differences and the nonce low bits. If receipt checks fail, `missing` and `unexpected` describe the recorded receipts' projection only. Investigate the receipt failure before using these rows.
