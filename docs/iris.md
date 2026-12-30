# Plain CCTP burns with an archived Circle response

[中文](iris.zh-CN.md) · [Native RPC input](rpc.md) · [Lean proof](../CCTP/Iris.lean) · [Offline CLI](../scripts/iris.py)

A direct `depositForBurn` does not encode the merchant's order ID. Retain the order's **source transaction hash** at submission. An archived [Circle GET response](https://developers.circle.com/api-reference/cctp/all/get-messages-v2) supplies the nonce. The verifier links both to the original source receipt, the exact pair of message and attestation bytes in the successful destination transaction, and the actual credited Transfer. No manual transaction-to-nonce table is accepted on this path.

**Example provenance.** The HTTP envelopes are simulated. The underlying burns and mints are real executions of pinned Circle contracts on two private local Ganache chains. [The generator](../scripts/iris_fixture.mjs) reads the raw RPC capture and public fixture signatures. It never reads the merchant orders, journal or old links. It can match source bytes uniquely for these two synthetic transactions. The customer verifier makes no such inference. It requires every original request path, response and merchant source hash.

## Replay locally

Run in this repository with Lean 4.35.0 and Python 3.10+. No provider URL, API key, signing service, network connection or Node installation is needed for replay.

```sh
set -eu
lake build
d=examples/iris
b=examples/rpc-plain
out=$(mktemp -d)
set -- "$d/registration.json" "$d/orders.json" "$b/source.json" \
  "$b/destination.json" "$b/journal.json" "$d/responses"
python3 -S scripts/iris.py "$@" --write "$out/iris"
python3 -S scripts/iris.py "$@" --verify "$out/iris"
cmp "$out/iris/deployment.json" "$b/deployment.json"
python3 -S scripts/rpc.py "$out/iris/deployment.json" "$b/source.json" \
  "$b/destination.json" "$b/journal.json" --write "$out/bridge"
```

| Exit | Evidence | Operational handling |
|---:|---|---|
| 0 | `IrisReplay.result` proves the joint conditions. | The new directory contains `deployment.json`, `Proof.lean` and `report.json`. |
| 1 | `IrisReplay.refuted` proves the typed conditions cannot all hold. | A refutation and report can be saved. No deployment is emitted. |
| 2 | Malformed, ambiguous, unsupported or stale export, or a tool failure. | Repair or obtain the original evidence. |
| 3 | Pending GET, missing final observation, missing RPC receipt or insufficient depth. | Withhold credit until complete. No proof is issued. |

Use only a successful **joint** decision for handoff. `--write` requires a new directory. `--verify` compares all outputs and replays only the proof regenerated from the original inputs. The report fingerprints every input file, including unsuccessful earlier polls. Keep these inputs and the reviewed repository revision. Reformatting any file invalidates the previous bundle.

The report's `matched` matrix has one row per `completedResponses` filename and one column per `destinationTransactions` hash. A true cell means the whole pair was consumed under the equality and expiry checks. The matrix is also proved by `IrisReplay.matched`. Repeated observations of the same consumed pair do not add another credit.

For the existing [LeanFactory credit workflow](https://github.com/shencebebetterme/LeanFactory/tree/main/integrations/credit), take the accepted `deployment.json` and the same three RPC inputs `source.json`, `destination.json`, `journal.json` as `bridge/`. Keep this Iris bundle separately. The downstream RPC certificate alone does not imply approval of the merchant records or GET archive. The example's generated registration is byte-identical to [the original plain deployment](../examples/rpc-plain/deployment.json).

## Supply your own records

1. [Registration](../examples/iris/registration.json) has the [RPC registration fields](rpc.md#1-independent-deployment-record) with `links` **omitted**. Pin the reviewed chains, domains, token and contract addresses and successor depths.
2. [Orders](../examples/iris/orders.json) are a separate merchant export. One row per successful direct burn supplies `order` (nonzero uint64), `transactionHash` (32-byte source hash), `depositor`, agreed `maxFee`, `beneficiary`, expected `net`, destination `chainId` and `token`. Amounts are integers in six-decimal base units. Order IDs are externally assigned. Do not derive them from the payments being checked.
3. Preserve the [native branch exports and six-coordinate journal](rpc.md#23-source-and-destination-branches). These retain actual calldata, complete receipts, token movements and historical balance reads. Up to 16 direct burns are supported. Forwarder wrappers, multiple burns per transaction and arbitrary hooks are outside this profile.
4. Use a clean directory with one [manifest](../examples/iris/responses/manifest.json) and the untouched UTF-8 JSON response bodies from the collector. The whole directory is limited to 4 MiB and 64 observations. Other JSON files have a 4 MiB limit each. Use unique keys, no floating point values, ordinary files and a distinct simple filename for each poll.

```json
{
  "version": 1,
  "origin": "synthetic-local",
  "requests": [{
    "method": "GET",
    "path": "/v2/messages/0?transactionHash=0xdb8f45ff0632d7086c2c25c24016a920abd0f3bd733a689dd103fc5d1d46ae84",
    "httpStatus": 200,
    "file": "fast.json"
  }]
}
```

This fragment shows one request. Include all queries in observation order. Set `origin` to the collector's host, `iris-api.circle.com` or `iris-api-sandbox.circle.com`. Use `synthetic-local` only for simulations. The program never resolves the hostname. The path takes the decimal Circle source domain and one full transaction hash with no other query parameters. Keep credentials and HTTP headers outside the export.

The strict direct-EVM subset follows Circle's [OpenAPI specification](https://developers.circle.com/openapi/cctp.yaml), operation `getMessagesV2`. The reviewed file had SHA-256 `10842be2a3a16496fa6428853f337b1fc8f7f1bb7f1a6926720dfa3ddebaae8e`. A completed [response](../examples/iris/responses/fast.json) must carry `sourceTxHash` and one item in `messages`. The item has `status` equal to `complete`, `cctpVersion` equal to 2, a 376-byte message, attestation bytes (one to sixteen 65-byte units) and an `eventNonce` equal to the full wire nonce. Nonces are exact 32-byte hex strings or canonical unsigned decimal strings. Shortened hex identifiers are rejected.

`decodedMessage` and its `decodedMessageBody` may be null or absent. When provided, recognized non-null fields are checked against the raw [V2 format](https://developers.circle.com/cctp/references/technical-guide), including the 228-byte body, address fields, finality, amount, fee cap, executed fee and expiration block. Use decimal strings for amounts and domains. EVM addresses may be 20 bytes or zero-extended to 32. Empty hook data is required. Optional destination hashes must point to the observed mint. A non-null forwarding state other than `COMPLETE` is unsupported.

## Pending, refresh and expiry

A 404, an empty message list or an explicit `pending_confirmations` / `pending` observation stays pending until followed by a complete export for that request. A pending attestation may be null or `PENDING` with no message bytes. An earlier completion never overrides a later pending observation. See [Circle's transfer troubleshooting](https://developers.circle.com/cctp/howtos/troubleshoot-transfers).

Retain all complete observations across re-attestation. Every revision must preserve the source intent, nonce and executed fee. Expiry, signature and executed finality may change within policy. One archived message and its own attestation must match the mined calldata together. A later response alone cannot explain an earlier mint if its bytes differ. Revisions are checked for consistency, with no claim that a particular transition was authorized by Circle.

For a nonzero expiration block the mint block must be strictly earlier. Check at execution height, even if the current tip is later. This profile requires the contract's `block.number` to equal the observed RPC height. Do not use it for destinations using an L1 height for expiry with different RPC numbering. [Circle documents this distinction](https://developers.circle.com/cctp/references/technical-guide). [The local experiment](../scripts/iris_expiry.mjs) reuses both original calls on a rolled-back branch with unconsumed nonces. The [six results](../examples/iris/expiry.json) show the fast message accepted at 107 and rejected at 108 and 109. The zero-expiry control succeeds at all three heights.

## Reproduce the negative control and live experiment

```sh
d=examples/iris
b=examples/rpc-plain
python3 -S scripts/iris.py "$d/registration.json" "$d/orders-swapped.json" \
  "$b/source.json" "$b/destination.json" "$b/journal.json" "$d/responses"  # exit 1
./scripts/check.sh
# After installing the pinned dependencies from the native RPC guide
./scripts/check.sh --evm
```

[The fault](../examples/iris/orders-swapped.json) exchanges only the two equal-net orders' recipients. [The paired theorem](../scripts/iris_pair.lean.in) proves that an auditor seeing the entire RPC window and all API observations still cannot decide these conditions without the independent book. The live test [recreates the contracts](rpc.md#recreate-the-contracts), regenerates the simulated archive, compares every file and reruns the expiry experiment.

## Trust boundary

[Valid.link](../CCTP/Iris.lean) supplies an order and a consumed pair for every emitted link. `Evidence.connected` proves the converse with original burn bytes, destination calldata, fee conservation, a unique posting and an observed balance. `Evidence.uniqueUse` shows that two consumed revisions of one source transaction agree on the whole pair and transfer.

Trust the merchant's order-to-source-hash record, registration, provenance and chronology of the saved requests and responses, RPC data, branch choice, and the JSON importer. Lean checks the typed complete observations. File handling, parsing, pending classification and digest comparison run outside Lean. The verifier does not authenticate an HTTP origin or attestation, prove consensus finality, or detect omitted observations beyond the selected inputs. Retain the [native RPC assumptions](rpc.md#proof-boundary) and an independent history of credited nonces. The simulated refresh mutations in the tests are unsigned data variations. No public chain transaction or real funds are involved.
