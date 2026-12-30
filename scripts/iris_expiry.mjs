// Exercise the same attestation at three heights on a real local EVM.
// eth_call runs the contracts without persisting a mint or consuming a nonce.
import assert from "node:assert/strict";
import {readFileSync, writeFileSync} from "node:fs";
import {AbiCoder, Interface, dataSlice, toQuantity} from "ethers";
import {withFixture} from "./capture_rpc.mjs";

assert.equal(process.argv.length, 3, "node scripts/iris_expiry.mjs OUTPUT_JSON");
const abi = new Interface(["function receiveMessage(bytes message, bytes attestation) returns (bool)"]);
const expected = JSON.parse(readFileSync(new URL("../config/plain-attestations.json", import.meta.url)));

async function afterRollback({destination, rollback}, provider) {
  const rpc = (method, ...params) => provider.request({method, params});
  assert.equal(rollback.transactions.length, 0);
  const calls = destination.transactions.map(tx => {
    const {message, attestation} = abi.decodeFunctionData("receiveMessage", tx.input);
    assert.equal(expected.signatures[message], attestation);
    const expiry = Number(BigInt(dataSlice(message, 344, 376)));
    const param = {from: tx.from, to: tx.to, data: tx.input};
    return {transactionHash: tx.hash, expiry, param};
  });
  const [standard, fast] = calls;
  assert.equal(standard.expiry, 0);
  assert.equal(fast.expiry, 108);
  let height = Number(await rpc("eth_blockNumber"));
  const steps = [];
  for (const block of [fast.expiry-1, fast.expiry, fast.expiry+1]) {
    while (height < block) {
      await rpc("evm_mine");
      ++height;
    }
    const cut = toQuantity(block);
    assert.equal(await rpc("eth_blockNumber"), cut);
    const header = await rpc("eth_getBlockByNumber", cut, false);
    for (const {transactionHash, expiry, param} of calls) {
      let result, reverted = false;
      try {
        result = await rpc("eth_call", param, cut);
      } catch (err) {
        reverted = true;
        result = err.data;
      }
      assert.equal(reverted, expiry > 0 && block >= expiry);
      if (reverted) {
        assert.equal(dataSlice(result, 0, 4), "0x08c379a0");
        const [reason] = AbiCoder.defaultAbiCoder().decode(["string"], dataSlice(result, 4));
        assert.equal(reason, "Message expired and must be re-signed");
      } else {
        assert.equal(abi.decodeFunctionResult("receiveMessage", result)[0], true);
      }
      steps.push({block, blockHash: header.hash, transactionHash, expiry, reverted, result});
    }
  }
  writeFileSync(process.argv[2], JSON.stringify({method: "eth_call", steps}, null, 2) + "\n", {flag:"wx"});
}

await withFixture(undefined, {plain: true, afterRollback});
