// Optional second local exercise. Pin all Solidity imports to Git objects
// and link the upstream SignatureChecker using the compiler's own linker.
import assert from "node:assert/strict";
import {execFileSync} from "node:child_process";
import solc from "solc-0612";
import linker from "solc-0612/linker.js";

const fiat = "405efc100c016ed1a437063b6274b4e24ea7b8b1";
const oz = "8e0296096449d9b1cd7c5631e917330635244c37";
const checker = "contracts/util/SignatureChecker.sol";

function upstream(path) {
  const dependency = path.startsWith("@openzeppelin/");
  const name = path.replace(/^@openzeppelin\//, "");
  assert.match(name, /^contracts\/(?:[\w-]+(?:\.[0-9]+)?\/)*[\w-]+\.sol$/);
  const dir = dependency ? ".work/circle/lib/openzeppelin-contracts" : ".work/fiat";
  return execFileSync("git", ["-C", dir, "show", (dependency ? oz : fiat) + ":" + name], {encoding: "utf8"});
}

export function compileFiat() {
  assert.match(solc.version(), /^0\.6\.12\+commit\.27d51765/);
  const entries = ["contracts/v2/FiatTokenV2_2.sol", "contracts/v1/FiatTokenProxy.sol", checker];
  const sources = Object.fromEntries(entries.map(path => [path, {content: upstream(path)}]));
  const settings = {
    optimizer: {enabled: true, runs: 10_000_000},
    outputSelection: {"*": {"*": ["abi", "evm.bytecode.object", "evm.deployedBytecode.object"]}}
  };
  const output = JSON.parse(solc.compile(JSON.stringify({language: "Solidity", sources, settings}),
    {import: name => ({contents: upstream(name)})}));
  assert.deepEqual((output.errors ?? []).filter(e => e.severity === "error").map(e => e.formattedMessage), []);
  return Object.assign({}, ...entries.map(name => output.contracts[name]));
}

export async function deployFiat({artifacts, deploy, instance, rpc, owner, minter, supply}) {
  const lib = await deploy("SignatureChecker");
  const target = structuredClone(artifacts.FiatTokenV2_2);
  for (const key of ["bytecode", "deployedBytecode"]) {
    const code = target.evm[key];
    code.object = linker.linkBytecode(code.object, {[checker]: {SignatureChecker: lib.address}});
  }
  artifacts.FiatTokenV2_2 = target;
  const implementation = await deploy("FiatTokenV2_2");
  assert.equal(await rpc("eth_getCode", implementation.address, "latest"),
    "0x" + target.evm.deployedBytecode.object);

  async function initialize(token, name, symbol) {
    await token.call("initialize", [name, symbol, "TEST", 6, owner, owner, owner, owner]);
    await token.call("initializeV2", [name]);
    await token.call("initializeV2_1", [owner]);
    await token.call("initializeV2_2", [[], symbol]);
  }
  await initialize(implementation, "Test implementation", "IMPL");
  const proxy = await deploy("FiatTokenProxy", implementation.address);
  assert.equal(await rpc("eth_getCode", proxy.address, "latest"),
    "0x" + artifacts.FiatTokenProxy.evm.deployedBytecode.object);
  const token = instance("FiatTokenV2_2", proxy.address);
  await initialize(token, "Test units", "TEST");
  if (supply) {
    await token.call("configureMinter", [owner, supply]);
    await token.call("mint", [owner, supply]);
  }
  await token.call("configureMinter", [minter, 10_000_000]);
  assert.equal(await token.read("isMinter", minter), true);
  return token;
}
