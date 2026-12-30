// Two private, in-memory Ganache chains. The only attestations consumed
// here are public, fixed test vectors for this exact synthetic deployment.
import assert from "node:assert/strict";
import {mkdirSync, readFileSync, writeFileSync} from "node:fs";
import {join} from "node:path";
import {fileURLToPath} from "node:url";
import ganache from "ganache";
import {Interface, ZeroAddress, ZeroHash, concat, getBytes, hexlify, toBeHex, toQuantity} from "ethers";
import {compile, word} from "./evm.mjs";
import {compileFiat, deployFiat} from "./fiat.mjs";

const root = fileURLToPath(new URL("../", import.meta.url));
const lower = x => x.toLowerCase();
const addr = x => toBeHex(BigInt(x), 20);
const encode = x => JSON.stringify(x, null, 2) + "\n";
const publicVectors = plain => JSON.parse(readFileSync(join(root,
  plain ? "config/plain-attestations.json" : "config/test-attestations.json")));

function contracts(plain) {
  const cwd = process.cwd();
  try {
    process.chdir(root);
    return plain ? {...compile(), ...compileFiat()} : compile();
  } finally {
    process.chdir(cwd);
  }
}

function simulator(chainId) {
  return ganache.provider({
    chain: {chainId, networkId: chainId, hardfork: "shanghai", time: new Date("2025-01-01T00:00:00Z")},
    wallet: {deterministic: true, totalAccounts: 6},
    miner: {timestampIncrement: 1},
    logging: {quiet: true}
  });
}

async function setup(provider, artifacts, domain, ownerIndex, supply, attester) {
  const rpc = (method, ...params) => provider.request({method, params});
  const accounts = await rpc("eth_accounts");
  const owner = accounts[ownerIndex], treasury = accounts[5];
  const chainId = await rpc("eth_chainId");
  async function send(tx) {
    const hash = await rpc("eth_sendTransaction", {from: owner, gas: "0xb71b00", gasPrice: "0x77359400", ...tx});
    const receipt = await rpc("eth_getTransactionReceipt", hash);
    assert.equal(receipt.status, "0x1", "local EVM revert in " + hash);
    return receipt;
  }
  function instance(name, address) {
    const iface = new Interface(artifacts[name].abi);
    const data = (fn, ...args) => iface.encodeFunctionData(fn, args);
    const call = (fn, args, from = owner) => send({from, to: address, data: data(fn, ...args)});
    const raw = (at, fn, ...args) => rpc("eth_call", {to: address, data: data(fn, ...args)}, at);
    const read = async (fn, ...args) => iface.decodeFunctionResult(fn, await raw("latest", fn, ...args))[0];
    function event(receipt, kind) {
      const found = receipt.logs.filter(log => log.address === address)
        .map(log => iface.parseLog(log)).filter(log => log.name === kind);
      assert.equal(found.length, 1);
      return found[0].args;
    }
    return {address, data, call, raw, read, event};
  }
  async function deploy(name, ...args) {
    const c = artifacts[name], iface = new Interface(c.abi);
    const from = name === "FiatTokenProxy" ? accounts[4] : owner;
    const r = await send({from, data: concat(["0x" + c.evm.bytecode.object, iface.encodeDeploy(args)])});
    return instance(name, r.contractAddress);
  }
  async function proxy(name, args, init) {
    const impl = await deploy(name, ...args);
    const p = await deploy("AdminUpgradableProxy", impl.address, owner, impl.data("initialize", ...init));
    return instance(name, p.address);
  }
  const transmitter = await proxy("MessageTransmitterV2", [domain, 1],
    [owner, owner, owner, owner, [attester], 1, 4096]);
  const minter = await deploy("TokenMinterV2", owner);
  const token = artifacts.FiatTokenV2_2
    ? await deployFiat({artifacts, deploy, instance, rpc, owner, minter: minter.address, supply})
    : await deploy("LocalAsset", minter.address, supply);
  const roles = [owner, owner, treasury, owner, minter.address, owner];
  const messenger = await proxy("TokenMessengerV2", [transmitter.address, 1], [roles, 0, [], []]);
  await minter.call("addLocalTokenMessenger", [messenger.address]);
  assert.equal(await transmitter.read("localDomain"), BigInt(domain));
  return {rpc, accounts, owner, chainId, transmitter, minter, token, messenger, domain};
}

function relay(message, row) {
  const data = getBytes(message);
  assert.ok([376, 384].includes(data.length));
  for (const [offset, width, x] of [[12,32,row.nonce], [144,4,row.finality], [312,32,row.fee], [344,32,row.expiry]]) {
    assert.ok(data.slice(offset, offset + width).every(b => b === 0));
    data.set(getBytes(toBeHex(x, width)), offset);
  }
  return hexlify(data);
}

async function branch({chainId, rpc, token}, start, accounts) {
  const header = n => rpc("eth_getBlockByNumber", toQuantity(n), false);
  const anchor = await header(start);
  const blocks = [], receipts = [], transactions = [], balances = [];
  const decimals = {token: token.address, blockHash: anchor.hash, result: await token.raw(anchor.number, "decimals")};
  const end = Number(await rpc("eth_blockNumber"));
  for (let n = start; n <= end; ++n) {
    const h = n === start ? anchor : await header(n);
    for (const account of accounts) {
      balances.push({blockNumber: h.number, blockHash: h.hash, token: token.address, account,
        result: await token.raw(h.number, "balanceOf", account)});
    }
    if (n === start) continue;
    blocks.push(h);
    for (const hash of h.transactions) {
      transactions.push(await rpc("eth_getTransactionByHash", hash));
      receipts.push(await rpc("eth_getTransactionReceipt", hash));
    }
  }
  return {chainId, anchor, blocks, receipts, transactions, decimals, balances};
}

async function run(src, dst, signatures, callback, providers, plain) {
  for (const [side, peer] of [[src, dst], [dst, src]]) {
    await side.messenger.call("addRemoteTokenMessenger", [peer.domain, word(peer.messenger.address)]);
  }
  await src.minter.call("setMaxBurnAmountPerMessage", [src.token.address, 10_000_000]);
  await src.token.call("approve", [src.messenger.address, 10_000_000]);
  await dst.minter.call("linkTokenPair", [dst.token.address, src.domain, word(src.token.address)]);
  const route = {
    source: src.domain, destination: dst.domain, destinationChainId: Number(dst.chainId),
    sender: addr(await dst.messenger.read("remoteTokenMessengers", src.domain)),
    receiver: addr(await src.messenger.read("remoteTokenMessengers", dst.domain)),
    burnToken: src.token.address,
    mintToken: lower(await dst.minter.read("getLocalToken", src.domain, word(src.token.address))),
    feeRecipient: lower(await dst.messenger.read("feeRecipient"))
  };
  assert.equal(route.sender, src.messenger.address);
  assert.equal(route.receiver, dst.messenger.address);
  assert.equal(route.mintToken, dst.token.address);
  const deployment = {version: 1, route, sourceChainId: Number(src.chainId),
    sourceTransmitter: src.transmitter.address, destinationTransmitter: dst.transmitter.address,
    sourceMinter: src.minter.address, sourceDepth: 2, destinationDepth: 2};
  const sender = dst.accounts[4];
  const orders = [
    {order: 4101, recipient: dst.accounts[2], net: 1_000_000, fee: 27, cap: 40, finality: 1000,
      nonce: (1n << 223n) + 17n, expiry: 108, caller: word(sender)},
    {order: 4102, recipient: dst.accounts[3], net: 1_000_000, fee: 0, cap: 0, finality: 2000,
      nonce: (1n << 255n) + 17n, expiry: 0, caller: ZeroHash}
  ];
  if (plain) {
    deployment.destinationMinter = dst.minter.address;
    deployment.links = [];
  }
  const start = Number(await src.rpc("eth_blockNumber"));
  for (const row of orders) {
    const fields = [row.net + row.fee, dst.domain, word(row.recipient), src.token.address,
      row.caller, row.cap, row.finality];
    const r = plain
      ? await src.messenger.call("depositForBurn", fields)
      : await src.messenger.call("depositForBurnWithHook", [...fields, toBeHex(row.order, 8)]);
    if (plain) deployment.links.push({order: row.order, transactionHash: r.transactionHash,
      nonce: toBeHex(row.nonce, 32)});
    row.message = relay(src.transmitter.event(r, "MessageSent").message, row);
  }
  for (let i = 0; i < deployment.sourceDepth; i++) await src.rpc("evm_mine");
  const source = await branch(src, start, []);
  const before = Number(await dst.rpc("eth_blockNumber"));
  const snapshot = await dst.rpc("evm_snapshot");
  for (const row of [...orders].reverse()) {
    const sig = signatures[row.message];
    assert.ok(sig, "missing public test vector for this deployment");
    row.receipt = await dst.transmitter.call("receiveMessage", [row.message, sig], sender);
    const paid = dst.messenger.event(row.receipt, "MintAndWithdraw");
    assert.equal(lower(paid.mintRecipient), row.recipient);
    assert.equal(paid.amount, BigInt(row.net));
    assert.equal(paid.feeCollected, BigInt(row.fee));
  }
  for (let i = 0; i < deployment.destinationDepth; i++) await dst.rpc("evm_mine");
  const accounts = orders.map(row => row.recipient);
  const destination = await branch(dst, before, accounts);
  const journal = orders.map(row => {
    const tx = row.receipt;
    const payout = tx.logs.filter(l => l.address === dst.token.address &&
      l.topics[1] === word(ZeroAddress) && l.topics[2] === word(row.recipient));
    assert.equal(payout.length, 1);
    const posting = {order: row.order, nonce: toBeHex(row.nonce, 32), beneficiary: row.recipient,
      net: row.net, chainId: route.destinationChainId, token: route.mintToken};
    const key = {chainId: posting.chainId, blockNumber: Number(tx.blockNumber), blockHash: tx.blockHash,
      transactionHash: tx.transactionHash, transactionIndex: Number(tx.transactionIndex),
      logIndex: Number(payout[0].logIndex)};
    return {posting, key};
  });
  await callback({source: {...source, provider: providers[0]}, destination: {...destination, provider: providers[1]},
    deployment, journal});
  assert.equal(await dst.rpc("evm_revert", snapshot), true);
  for (let i = 0; i < 5; i++) await dst.rpc("evm_mine");
  const rollback = await branch(dst, before, accounts);
  assert.equal(rollback.anchor.hash, destination.anchor.hash);
  assert.notEqual(rollback.blocks[0].hash, destination.blocks[0].hash);
  assert.equal(rollback.receipts.length, 0);
  return {deployment, source, destination, journal, rollback};
}

// The callback can exercise a read-only EIP-1193 collector before the
// alternate branch is mined. afterRollback can inspect the unconsumed
// messages on that branch. Both providers are private to this process.
export async function withFixture(callback = async () => {}, {plain = false, afterRollback} = {}) {
  const artifacts = contracts(plain);
  const {attester, signatures} = publicVectors(plain);
  const providers = [simulator(31336), simulator(31337)];
  try {
    const src = await setup(providers[0], {...artifacts}, 0, 0, 10_000_000, attester);
    const dst = await setup(providers[1], {...artifacts}, 6, 1, 0, attester);
    const result = await run(src, dst, signatures, callback, providers, plain);
    if (afterRollback) await afterRollback(result, providers[1]);
    return result;
  } finally {
    for (const p of providers) await p.disconnect();
  }
}

if (process.argv[1] === fileURLToPath(import.meta.url)) {
  const plain = process.argv[3] === "--plain";
  assert.equal(process.argv.length, plain ? 4 : 3, "node scripts/capture_rpc.mjs NEW_DIR [--plain]");
  mkdirSync(process.argv[2]);
  const result = await withFixture(undefined, {plain});
  for (const [name, value] of Object.entries(result)) {
    writeFileSync(join(process.argv[2], name + ".json"), encode(value), {flag: "wx"});
  }
}
