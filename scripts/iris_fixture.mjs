// A simulated GET archive, never an actual HTTP exchange. Only the local
// native receipt, calldata and public test vectors supply message bytes.
// The customer's order book, journal and deployment.links are never read.
import assert from "node:assert/strict";
import {mkdirSync, readFileSync, writeFileSync} from "node:fs";
import {join} from "node:path";
import {Interface, dataSlice, getBytes, hexlify} from "ethers";

assert.equal(process.argv.length, 4, "node scripts/iris_fixture.mjs RPC_PLAIN NEW_DIR");
const input = process.argv[2], output = process.argv[3];
const read = path => JSON.parse(readFileSync(path));
const write = (name, value) => writeFileSync(join(output, name),
  JSON.stringify(value, null, 2) + "\n", {flag: "wx"});
const src = read(join(input, "source.json"));
const dst = read(join(input, "destination.json"));
const {signatures} = read(new URL("../config/plain-attestations.json", import.meta.url));
const api = new Interface([
  "event MessageSent(bytes message)",
  "function receiveMessage(bytes message, bytes attestation)"
]);

function decoded(message) {
  const bytes = (i, n = 32) => dataSlice(message, i, i+n);
  const decimal = (i, n) => BigInt(bytes(i, n)).toString();
  const addr = i => bytes(i+12, 20);
  return {
    sourceDomain: decimal(4, 4), destinationDomain: decimal(8, 4), nonce: bytes(12),
    sender: addr(44), recipient: addr(76), destinationCaller: addr(108),
    minFinalityThreshold: decimal(140, 4), finalityThresholdExecuted: decimal(144, 4),
    messageBody: dataSlice(message, 148),
    decodedMessageBody: {
      burnToken: addr(152), mintRecipient: addr(184), amount: decimal(216), messageSender: addr(248),
      maxFee: decimal(280), feeExecuted: decimal(312), expirationBlock: decimal(344), hookData: "0x"
    }
  };
}

function response(tx) {
  const {message, attestation} = api.decodeFunctionData("receiveMessage", tx.input);
  assert.equal(signatures[message], attestation);
  const original = getBytes(message);
  assert.equal(original.length, 376);
  for (const [a, b] of [[12,44], [144,148], [312,376]]) original.fill(0, a, b);
  const found = src.receipts.filter(r => r.logs.some(l =>
    l.topics[0] === api.getEvent("MessageSent").topicHash &&
    api.parseLog(l).args.message === hexlify(original)));
  assert.equal(found.length, 1);
  const decodedMessage = decoded(message);
  return {
    messages: [{message, eventNonce: decodedMessage.nonce, attestation,
      decodedMessage, cctpVersion: 2, status: "complete", destinationMintTxHash: tx.hash}],
    sourceTxHash: found[0].transactionHash
  };
}

mkdirSync(output);
const requests = [];
function append(file, body) {
  const path = "/v2/messages/0?transactionHash=" + body.sourceTxHash;
  requests.push({method: "GET", path, httpStatus: 200, file});
  write(file, body);
}

const [standard, fast] = dst.transactions.map(response);
assert.equal(standard.messages[0].decodedMessage.finalityThresholdExecuted, "2000");
assert.equal(fast.messages[0].decodedMessage.finalityThresholdExecuted, "1000");
append("waiting.json", {messages: [{status: "pending_confirmations", cctpVersion: 2,
  message: "0x", attestation: "PENDING", decodedMessage: null}], sourceTxHash: fast.sourceTxHash});
append("standard.json", standard);
append("fast.json", fast);
write("manifest.json", {version: 1, origin: "synthetic-local", requests});
