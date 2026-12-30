// Collect actual MessageSent / MessageReceived, token movements and a SQL
// reconciliation. No network provider or persistent signing material.
import assert from "node:assert/strict";
import {mkdirSync, writeFileSync} from "node:fs";
import {join} from "node:path";
import {DatabaseSync} from "node:sqlite";
import {Wallet, ZeroHash, getBytes, hexlify, keccak256, toBeHex} from "ethers";
import {compile, network, word} from "./evm.mjs";

const out = process.argv[2];
const includeRaw = process.argv[3] === "--raw";
if (!out || process.argv.length !== (includeRaw ? 4 : 3)) {
  throw new Error("node scripts/capture.mjs NEW_DIRECTORY [--raw]");
}
mkdirSync(out);
if (includeRaw) mkdirSync(join(out, "raw"));

function save(file, value) {
  writeFileSync(join(out, file + ".json"), JSON.stringify(value, (_, x) => {
    if (typeof x !== "bigint") return x;
    assert.ok(Number.isSafeInteger(Number(x)), "keep capture arithmetic exact");
    return Number(x);
  }, 2) + "\n", {flag: "wx"});
}

const lower = a => a.toLowerCase();
const addr = a => toBeHex(BigInt(a), 20);
const A = "0x22d491bde2303f2f43325b2108d26f1eaba1e32b";
const B = "0xe11ba2b4d45eaed5996cd0823791e0c93114882d";
const relayer = "0x" + "44".repeat(20);
const treasury = "0x" + "55".repeat(20);
const block = 101;
const artifacts = compile();
// This disposable signer is only enabled in the two process-local contracts.
// Its address and signatures are intentionally outside the accounting trace.
const local = Wallet.createRandom();
const attester = local.address;
const sign = message => local.signingKey.sign(keccak256(message)).serialized;

async function setup() {
  const src = await network(artifacts, {chainId: 31336, domain: 0, owner: "0x" + "11".repeat(20),
    attester, treasury, supply: 10_000_000});
  const dst = await network(artifacts, {chainId: 31337, domain: 6, owner: "0x" + "22".repeat(20),
    attester, treasury, supply: 0});
  for (const [side, peer] of [[src, dst], [dst, src]]) {
    await side.messenger.call("addRemoteTokenMessenger", [peer.domain, word(peer.messenger.address)]);
  }
  await src.minter.call("setMaxBurnAmountPerMessage", [src.token.address, 10_000_000]);
  await src.token.call("approve", [src.messenger.address, 10_000_000]);
  await dst.minter.call("linkTokenPair", [dst.token.address, src.domain, word(src.token.address)]);
  const route = {
    source: Number(await src.transmitter.read("localDomain")),
    destination: Number(await dst.transmitter.read("localDomain")),
    destinationChainId: dst.chainId,
    sender: addr(await dst.messenger.read("remoteTokenMessengers", src.domain)),
    receiver: addr(await src.messenger.read("remoteTokenMessengers", dst.domain)),
    burnToken: src.token.address,
    mintToken: lower(await dst.minter.read("getLocalToken", src.domain, word(src.token.address))),
    feeRecipient: lower(await dst.messenger.read("feeRecipient"))
  };
  assert.equal(route.sender, src.messenger.address);
  assert.equal(route.receiver, dst.messenger.address);
  assert.equal(route.mintToken, dst.token.address);
  assert.equal(route.feeRecipient, treasury);
  const raw = {version: 1, route, sourceTransmitter: src.transmitter.address,
    destinationTransmitter: dst.transmitter.address, sourceMinter: src.minter.address,
    burns: [], receipts: [], retries: []};
  return {src, dst, route, raw};
}

async function burn({src, dst, raw}, o) {
  const balance = () => src.token.read("balanceOf", src.owner);
  const supply = () => src.token.read("totalSupply");
  const before = await balance(), issued = await supply();
  const tx = await src.messenger.call("depositForBurnWithHook",
    [o.net + o.fee, dst.domain, word(o.to), src.token.address, o.restricted ? word(relayer) : ZeroHash,
      o.maxFee, o.min, toBeHex(o.id, 8)]);
  const d = src.messenger.event(tx, "DepositForBurn");
  assert.equal(lower(d.burnToken), src.token.address);
  assert.equal(d.destinationDomain, BigInt(dst.domain));
  assert.equal(d.destinationTokenMessenger, word(dst.messenger.address));
  const after = await balance(), remaining = await supply();
  raw.burns.push({payer: src.owner, before: {user: before, supply: issued},
    after: {user: after, supply: remaining}, logs: tx.logs});
  return {
    message: src.transmitter.event(tx, "MessageSent").message,
    order: Number(BigInt(d.hookData)),
    depositor: lower(d.depositor),
    beneficiary: addr(d.mintRecipient),
    amount: d.amount, maxFee: d.maxFee, minimum: Number(d.minFinalityThreshold),
    caller: addr(d.destinationCaller),
    debit: before - after, destroyed: issued - remaining
  };
}

// The local relay fills the four initially zero fields from the fixture.
// The MessageSent bytes and all other fields come from Circle's deployed code.
function relay(sent, {nonce, finality, fee, expiry}) {
  const data = getBytes(sent.message);
  assert.equal(data.length, 384);
  for (const [offset, size, x] of [[12,32,nonce], [144,4,finality], [312,32,fee], [344,32,expiry]]) {
    assert.ok(data.slice(offset, offset + size).every(b => b === 0));
    data.set(getBytes(toBeHex(x, size)), offset);
  }
  return hexlify(data);
}

async function observed(dst, o) {
  return {
    user: await dst.token.read("balanceOf", o.to),
    fees: await dst.token.read("balanceOf", treasury),
    supply: await dst.token.read("totalSupply"),
    used: Number(await dst.transmitter.read("usedNonces", toBeHex(o.nonce, 32)))
  };
}

async function receive({dst, raw}, o, sent, expectRevert) {
  const message = relay(sent, o);
  const before = await observed(dst, o);
  const tx = await dst.transmitter.call("receiveMessage", [message, sign(message)],
    {caller: relayer, number: block, expectRevert});
  const after = await observed(dst, o);
  const effects = {
    credit: after.user - before.user, collected: after.fees - before.fees,
    issued: after.supply - before.supply, before: before.used, after: after.used
  };
  const trace = {message, beneficiary: o.to, before, after, logs: tx.logs};
  if (expectRevert) {
    if (expectRevert === "Nonce already used") raw.retries.push({...trace, revertData: tx.revertData});
    assert.deepEqual(before, after);
    return {message, reason: tx.reason, logs: tx.logs.length, ...effects};
  }
  assert.equal(tx.value, true);
  raw.receipts.push({...trace, block, caller: relayer});
  const m = dst.messenger.event(tx, "MintAndWithdraw");
  const r = dst.transmitter.event(tx, "MessageReceived");
  assert.equal(lower(m.mintRecipient), o.to);
  return {
    message, block, caller: lower(r.caller), source: Number(r.sourceDomain),
    sender: addr(r.sender), nonce: r.nonce, finality: Number(r.finalityThresholdExecuted),
    body: r.messageBody, beneficiary: lower(m.mintRecipient), token: lower(m.mintToken),
    net: m.amount, fee: m.feeCollected, ...effects
  };
}

// The negative control deliberately joins arrival positions. A one-to-one
// join and equal sums can still assign both receipts to the wrong order.
function journal(chainId, burns, receipts, byPosition) {
  const db = new DatabaseSync(":memory:");
  try {
    db.exec(`CREATE TABLE burns (id INTEGER PRIMARY KEY, ord INTEGER UNIQUE) STRICT;
             CREATE TABLE mints (id INTEGER PRIMARY KEY, hook INTEGER, nonce TEXT UNIQUE,
               beneficiary TEXT, net INTEGER, chainId INTEGER, token TEXT) STRICT`);
    const src = db.prepare("INSERT INTO burns (ord) VALUES (?)");
    const dst = db.prepare("INSERT INTO mints (hook,nonce,beneficiary,net,chainId,token) VALUES (?,?,?,?,?,?)");
    for (const b of burns) src.run(b.order);
    for (const r of receipts) dst.run(BigInt("0x" + r.body.slice(-16)), r.nonce, r.beneficiary, r.net, chainId, r.token);
    const join = byPosition ? "b.id = m.id" : "b.ord = m.hook";
    return db.prepare(`SELECT b.ord AS 'order', m.nonce, m.beneficiary, m.net, m.chainId, m.token
      FROM burns b JOIN mints m ON ${join} ORDER BY b.ord`).all();
  } finally {
    db.close();
  }
}

async function capture(orders, arrival, names, controls = false) {
  const chains = await setup();
  const burns = [], receipts = [], retries = [];
  for (const o of orders) burns.push(await burn(chains, o));
  if (controls) {
    // Fresh nonce, same burn, negative tests before the real mint.
    const o = orders[0];
    for (const [change, reason] of [
      [{expiry: block}, "Message expired and must be re-signed"],
      [{fee: o.maxFee + 1}, "Fee exceeds max fee"],
      [{finality: 499}, "Unsupported finality threshold"]
    ]) await receive(chains, {...o, ...change}, burns[0], reason);
  }
  for (const index of arrival) {
    receipts.push(await receive(chains, orders[index], burns[index]));
  }
  for (const index of arrival) {
    retries.push(await receive(chains, orders[index], burns[index], "Nonce already used"));
  }
  if (includeRaw) save("raw/" + names[0] + ".calls", chains.raw);
  for (const name of names) {
    const rows = journal(chains.dst.chainId, burns, receipts, name === "bad");
    const recording = {version: 1, route: chains.route, burns, receipts, retries, journal: rows};
    save(name, recording);
    if (includeRaw) save("raw/" + name + ".journal", rows);
    console.log(`${name}: ${burns.length} burns, ${receipts.length} mints, ${retries.length} replay reverts`);
  }
}

const fast = {id: 4101, to: A, net: 1_000_000, fee: 27, maxFee: 40, min: 1000, finality: 1000,
  nonce: (1n << 223n) + 17n, expiry: block + 7, restricted: true};
const standard = {id: 4102, to: B, net: 1_000_000, fee: 0, maxFee: 0, min: 2000, finality: 2000,
  nonce: (1n << 255n) + 17n, expiry: 0, restricted: false};

await capture([standard], [0], ["baseline"]);
await capture([fast, standard], [1, 0], ["good", "bad"], true);
await capture([{...fast, id: 86, net: 299, fee: 40, expiry: block + 1},
               {...standard, id: 87, net: 467, min: 1000}], [0, 1], ["alternate"]);
