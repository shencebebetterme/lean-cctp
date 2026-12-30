// Local, in-memory EVMs. No JSON-RPC provider or account file is used.
import assert from "node:assert/strict";
import {execFileSync} from "node:child_process";
import {readFileSync} from "node:fs";
import {createCustomCommon, Mainnet} from "@ethereumjs/common";
import {createEVM} from "@ethereumjs/evm";
import {createAddressFromString} from "@ethereumjs/util";
import {Interface, concat, getBytes, hexlify, zeroPadValue} from "ethers";
import solc from "solc";

const circle = "4061786a5726bc05f99fcdb53b0985599f0dbaf7";
const memview = "79a08cb25aac047d81c67c5422c9b55abfac8635";
const oz = "8e0296096449d9b1cd7c5631e917330635244c37";

function git(dir, ...args) {
  return execFileSync("git", ["-C", ".work/circle" + dir, ...args], {encoding: "utf8"});
}

function upstream(name) {
  assert.match(name, /^(?:src|lib)\/(?:[\w-]+\/)*\w+\.sol$/);
  for (const [dir, pin] of [["lib/memview-sol", memview], ["lib/openzeppelin-contracts", oz]]) {
    if (name.startsWith(dir + "/")) return git("/" + dir, "show", pin + ":" + name.slice(dir.length + 1));
  }
  return git("", "show", circle + ":" + name);
}

export function compile() {
  assert.match(solc.version(), /^0\.7\.6\+commit\.7338295f/);
  for (const [dir, pin] of [["lib/memview-sol", memview], ["lib/openzeppelin-contracts", oz]]) {
    assert.equal(git("", "ls-tree", circle, dir).split(/[ \t]/)[2], pin);
  }
  const entries = ["src/v2/MessageTransmitterV2.sol", "src/v2/TokenMessengerV2.sol",
    "src/v2/TokenMinterV2.sol", "src/proxy/AdminUpgradableProxy.sol"];
  const sources = Object.fromEntries(entries.map(name => [name, {content: upstream(name)}]));
  sources["LocalAsset.sol"] = {content: readFileSync(new URL("LocalAsset.sol", import.meta.url), "utf8")};
  const settings = {
    remappings: ["@memview-sol/=lib/memview-sol/", "@openzeppelin/=lib/openzeppelin-contracts/"],
    optimizer: {enabled: true, runs: 100000},
    evmVersion: "istanbul",
    outputSelection: {"*": {"*": ["abi", "evm.bytecode.object"]}}
  };
  const output = JSON.parse(solc.compile(JSON.stringify({language: "Solidity", sources, settings}), {
    import: name => ({contents: upstream(name)})
  }));
  assert.deepEqual((output.errors ?? []).filter(e => e.severity === "error").map(e => e.formattedMessage), []);
  return Object.assign({}, ...Object.keys(sources).map(name => output.contracts[name]));
}

export const word = address => zeroPadValue(address, 32);
const address = createAddressFromString;
const contract = artifact => new Interface(artifact.abi);

export async function network(artifacts, {chainId, domain, owner, attester, treasury, supply}) {
  const common = createCustomCommon({chainId}, Mainnet, {hardfork: "prague"});
  const evm = await createEVM({common});
  async function run(opts, caller = owner, number = 1) {
    // No mining. Supply block.number for expiry checks and leave state changes
    // committed between calls while dropping per-transaction access tracking.
    const header = {number: BigInt(number), gasLimit: 30_000_000n, timestamp: 1n, baseFeePerGas: 1n};
    try {
      return await evm.runCall({caller: address(caller), gasLimit: 20_000_000n, block: {header}, ...opts});
    } finally {
      evm.stateManager.originalStorageCache.clear();
      await evm.journal.cleanup();
    }
  }

  function instance(name, location) {
    const iface = contract(artifacts[name]);
    async function call(fn, args = [], {caller, number, expectRevert} = {}) {
      const data = getBytes(iface.encodeFunctionData(fn, args));
      const {execResult: r} = await run({to: location, data,
        isStatic: iface.getFunction(fn).constant}, caller, number);
      const logs = (r.logs ?? []).map(([src, topics, bytes]) =>
        ({address: hexlify(src), topics: topics.map(hexlify), data: hexlify(bytes)}));
      if (r.exceptionError) {
        assert.equal(r.exceptionError.error, "revert");
        const reason = iface.parseError(r.returnValue)?.args[0];
        assert.ok(expectRevert && reason === expectRevert, `${fn} reverted: ${reason}`);
        assert.equal(logs.length, 0);
        return {logs, reason, revertData: hexlify(r.returnValue)};
      }
      assert.equal(expectRevert, undefined, "expected revert");
      const values = iface.decodeFunctionResult(fn, r.returnValue);
      return {logs, value: values.length ? values[0] : undefined};
    }

    function event(tx, eventName) {
      const found = tx.logs.filter(l => l.address === location.toString()).map(l => iface.parseLog(l))
        .filter(e => e.name === eventName);
      assert.equal(found.length, 1, eventName);
      return found[0].args;
    }

    return {address: location.toString(), event, call,
      read: async (fn, ...args) => (await call(fn, args)).value};
  }

  async function deploy(name, ...args) {
    const artifact = artifacts[name];
    const data = getBytes(concat(["0x" + artifact.evm.bytecode.object, contract(artifact).encodeDeploy(args)]));
    const {createdAddress: a, execResult: r} = await run({data});
    assert.ok(!r.exceptionError && a,
      `deploy ${name}: ${r.exceptionError?.error} ${hexlify(r.returnValue)}`);
    return instance(name, a);
  }

  async function proxy(name, args, init) {
    const implementation = await deploy(name, ...args);
    const data = contract(artifacts[name]).encodeFunctionData("initialize", init);
    const p = await deploy("AdminUpgradableProxy", implementation.address, owner, data);
    return instance(name, address(p.address));
  }

  const transmitter = await proxy("MessageTransmitterV2", [domain, 1],
    [owner, owner, owner, owner, [attester], 1, 4096]);
  const minter = await deploy("TokenMinterV2", owner);
  const token = await deploy("LocalAsset", minter.address, supply);
  const roles = [owner, owner, treasury, owner, minter.address, owner];
  const messenger = await proxy("TokenMessengerV2", [transmitter.address, 1], [roles, 0, [], []]);
  await minter.call("addLocalTokenMessenger", [messenger.address]);
  assert.equal(await token.read("decimals"), 6n);
  assert.equal(await transmitter.read("localDomain"), BigInt(domain));
  assert.equal(common.chainId(), BigInt(chainId));
  assert.equal(await transmitter.read("usedNonces", word("0x00")), 1n);
  return {chainId, domain, owner, treasury, transmitter, messenger, minter, token};
}
