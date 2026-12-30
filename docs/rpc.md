# CCTP V2 from a customer's EVM export

[中文](rpc.zh-CN.md) · [Lean evidence](../CCTP/RPC.lean) · [ABI encoding](../CCTP/RPC/ABI.lean) · [Input parser](../scripts/rpc_data.py)

This closes a selected source-to-destination window for one route. Supply four files from independently retained records. The program reads files locally and makes no RPC calls. The two positive examples have different token event layouts.

For ordinary `depositForBurn`, the [offline Circle response verifier](iris.md) generates the required `links` from merchant source hashes and archived GET observations. Only use a successful joint result. The manual registration path below remains available.

## Run the verifier

Use Lean 4.35.0 and Python 3.10+ in the repository root. Replace the example directory with an export using the same shape.

```sh
lake build
d=examples/rpc
out=$(mktemp -d)
set -- "$d/deployment.json" "$d/source.json" "$d/destination.json" "$d/journal.json"
python3 -S scripts/rpc.py "$@" --write "$out/bundle"
python3 -S scripts/rpc.py "$@" --verify "$out/bundle"
```

| Exit | Meaning | Action |
|---:|---|---|
| 0 | Lean accepted the full RPC window. | Retain the four inputs and the complete bundle. |
| 1 | Lean proved the window invalid. | Investigate the false checks before crediting. |
| 2 | Malformed, unsupported or stale evidence, or a verification tool failed. | Repair the export or the toolchain. |
| 3 | A transaction, receipt or block reference is unavailable, or the requested depth is missing. | Withhold credit until a complete branch is available. |

A nonzero result must not authorize a new credit. A replacement branch requires rechecking any previously issued credit. Exit 3 does not prove that the transfer never happened.

`--write` accepts a fresh directory. `--verify` regenerates all bytes and executes only the regenerated proof. The output files are `Proof.lean`, `report.json`, `trace.json` and `credits.json`. The proof binds the SHA-256 digests and byte lengths of the original four files. The report also records output digests. Even reformatting an input requires a fresh bundle. Keep the reviewed source revision with it.

**Trust the top-level `accepted` only.** `Replay.sample` is the old accounting projection. `RPCReplay.sample.trace = Replay.sample` by definition. `RPCReplay.result` proves the additional raw evidence conditions. On rejection, `RPCReplay.refuted` proves their conjunction impossible for this sample. A valid legacy projection or an entry in `credits.json` may still belong to a rejected window.

## Prepare the four files

Use UTF-8 JSON with no duplicate keys, floats or nonfinite numbers. Preserve full uint256 precision. Each file is limited to 4 MiB. Use the raw `result` values of [Ethereum JSON-RPC](https://ethereum.org/developers/docs/apis/json-rpc/). Quantities are compact hexadecimal strings such as `0x0` and `0x15`. Addresses are 20-byte hex strings, hashes and RPC words 32-byte hex strings. Business records use JSON integers for counts and quantities.

### 1. Independent deployment record

Start with [deployment.json](../examples/rpc/deployment.json) or [the plain-token configuration](../examples/rpc-plain/deployment.json).

- `version` is 1 for this file format. `route.source` and `route.destination` are Circle domain IDs. `sourceChainId` and `route.destinationChainId` are EVM chain IDs.
- `route.sender` and `route.receiver` are the source and destination TokenMessenger addresses. Supply the two token addresses, fee recipient, source minter and both MessageTransmitter addresses for the reviewed route. Pin the externally visible proxy addresses where applicable.
- `sourceDepth` and `destinationDepth` are positive local minimum counts of **descendant blocks**. Circle's minimum and executed finality fields are separate. The profile supports 1000 and 2000.
- For Circle FiatToken V2 use `destinationMinter` to identify the expected emitter argument in each additional token Mint event. Omitting it selects the simpler ERC-20 event layout. On both chains the registered token must report six decimals.
- For `depositForBurnWithHook` the hook is exactly one nonzero eight-byte unsigned big-endian order ID. Omit `links`. For ordinary `depositForBurn`, provide `links` with one independently verified `{order, transactionHash, nonce}` row per burn. Keep the original source transaction hash and full destination nonce from the external bridge record. Never infer this mapping from arrival order or a matching amount.

Use one mode per window. The plain profile internally appends a business label to the 376-byte message for compatibility with the old proof. [The ABI check](../CCTP/RPC/ABI.lean) removes precisely this synthetic suffix before comparing the original 376-byte message and 228-byte body with calldata and logs. The actual hook in this mode is empty. Lean checks the supplied one-to-one mapping. The provenance of the business label remains an external assumption.

### 2–3. Source and destination branches

See [source.json](../examples/rpc-plain/source.json) and [destination.json](../examples/rpc-plain/destination.json).

| Field | Required evidence |
|---|---|
| `chainId` | `eth_chainId` on the corresponding node. |
| `anchor` | `eth_getBlockByNumber(height, false)` immediately before the selected window. Its number and hash anchor the branch. |
| `blocks` | Every subsequent header through the observation tip, in height order, with transaction hashes from the same RPC method. Preserve empty blocks and unselected hashes. |
| `transactions` | Selected direct `eth_getTransactionByHash` results, including `input`, caller, target, value, block, hash and transaction index. Supply `chainId` or the protected legacy EIP-155 `v` field. |
| `receipts` | Corresponding `eth_getTransactionReceipt` results with status and complete ordered logs. Keep all raw topics, data, emitters, block references, transaction hashes and indexes. A true `removed` flag is rejected. Its absence is interpreted as false for mined receipt exports. |
| `decimals` | `{token, blockHash, result}` from a historical `decimals()` call at the anchor. `result` is the complete ABI word. |
| `balances` | Source uses `[]`. Destination uses one `{blockNumber, blockHash, token, account, result}` row per distinct receiving address at the anchor and **every** observed block. Use the full ABI word from `balanceOf(account)`. |

The transaction and receipt arrays may arrive in different orders. Each selected hash must occur exactly once in the supplied branch, at the claimed slot. Within one block the log ranges must follow transaction order. Adjacent transaction slots require contiguous log indices. Any preceding or intervening unselected receipts remain outside the proof, so trust their contribution to the starting offset.

The profile handles up to 16 selected calls per side, 64 subsequent blocks and 4096 header transaction slots per side. Each selected receipt has at most 12 events. Contract creation, relayer wrappers, batch calls, arbitrary hooks and incidental token movements in the selected calls are outside the profile. Choose a closed observation interval with no unrelated movements on receiving accounts.

For each direct transaction the kernel checks its status, caller, target, canonical ABI calldata and the entire expected event sequence. This covers token transfers, the optional allowance event, Circle token Burn/Mint events in the FiatToken profile, `MessageSent`, `DepositForBurn`, `MintAndWithdraw` and `MessageReceived`. Event order, widths, padding and log coordinates are retained. The fee transfer is distinct from the recipient transfer. The amount in an optional ERC-20 Approval is an allowance observation. It does not determine the payment.

### 4. Credit journal

Use the separately retained [journal.json](../examples/rpc-plain/journal.json). Each row has two members.

- `posting` carries the business order, full 32-byte nonce, beneficiary address, net quantity, destination chain ID and mint token.
- `key` carries the destination `chainId`, `blockNumber`, `blockHash`, `transactionHash`, `transactionIndex` and **block-wide `logIndex` of the beneficiary's zero-to-recipient Transfer**. Hashes are hexadecimal. The four numeric fields are JSON integers.

The test FiatToken emits a token Mint before each Transfer. The beneficiary Transfer is at log index 1 in its single-transaction blocks. A non-first transaction can start at a higher offset. Preserve the node's log index. Compare the actual journal with the selected evidence instead of rebuilding it from the expected result.

## Reproduce the controls

```sh
d=examples/rpc
python3 -S scripts/rpc.py "$d/deployment.json" "$d/source.json" "$d/destination.json" examples/rpc-swapped.json  # exit 1
python3 -S scripts/rpc.py "$d/deployment.json" "$d/source.json" "$d/rollback.json" "$d/journal.json"            # exit 3
./scripts/check.sh
```

[The injected fault](../scripts/rpc_fault.py) pairs posting order with arrival position, changing only the two transfer keys. The old trace remains byte-identical. [The pair theorem](../scripts/rpc_pair.lean.in) proves that no function of that trace alone can implement this decision on all windows. The alternate branch comes from reverting an actual Ganache snapshot and mining five empty blocks. The offline tests also cover repeated nonces, expiry at the receipt block, wrong token or fee, replaced headers, missing logs and changed balances.

## Recreate the contracts

Use Node 24, npm and Git. Dependency setup downloads the pinned public sources. No external chain is contacted.

```sh
npm ci --ignore-scripts --no-audit --no-fund
./scripts/fetch.sh
out=$(mktemp -d)
node scripts/capture_rpc.mjs "$out/hook"
node scripts/capture_rpc.mjs "$out/plain" --plain
diff -ru examples/rpc "$out/hook"
diff -ru examples/rpc-plain "$out/plain"
./scripts/check.sh --evm
```

[The harness](../scripts/capture_rpc.mjs) runs Ganache 7.9.2, [Circle V2](https://github.com/circlefin/evm-cctp-contracts/tree/4061786a5726bc05f99fcdb53b0985599f0dbaf7/src/v2) via solc 0.7.6 and proxies on two in-memory networks. The hooked run uses a six-decimal test token. The plain run additionally compiles [FiatTokenV2_2](https://github.com/circlefin/stablecoin-evm/tree/405efc100c016ed1a437063b6274b4e24ea7b8b1) with solc 0.6.12, links SignatureChecker and deploys the implementation and proxy on both sides. All assets and roles are local. The [hook](../config/test-attestations.json) and [plain](../config/plain-attestations.json) vectors contain public test attestations issued once for these synthetic messages by disposable local attesters. The RPC harness loads only the public addresses, messages and signature bytes. Reproduction requires no signing material. Ganache may select its JavaScript transport fallback on newer Node builds.

For a read-only collector test, import `withFixture` from the harness. Its async callback receives `{source, destination, deployment, journal}` while both in-memory EIP-1193 providers are available as `source.provider` and `destination.provider`. After it returns the harness mines the replacement branch, disconnects the providers and returns the five JSON objects. Pass `{plain: true}` as the second argument for the FiatToken profile.

## Proof boundary

[Valid.provenance](../CCTP/RPC.lean) connects each burn to both transactions and their exact event bytes. [Evidence.observed](../CCTP/RPC.lean) derives a historical read per beneficiary at every point, equal to the anchor plus cumulative net credits. The compatibility projection uses event-implied supply changes and nonce transitions. This RPC profile does not independently read total supply, fee balances or usedNonces. The separate [snapshot audit](trace.md#bind-the-original-evidence) targets those observations.

Trust the provenance of the supplied deployment, order mapping, RPC exports, historical calls, header hashes and selected branch. Lean checks their internal consistency. It does not authenticate signatures or RPC responses, derive transaction hashes, prove trie inclusion, consensus finality, on-chain bytecode equivalence or global replay protection across unrelated exports. Keep an independent history of credited keys and nonces. The test vectors are synthetic and do not claim an error in a Circle deployment.
