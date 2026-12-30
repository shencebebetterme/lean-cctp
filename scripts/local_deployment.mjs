// Independent test registration. Compute CREATE addresses from deployment
// order in evm.mjs without touching raw calls, emitted logs or journal rows.
import {getCreateAddress} from "ethers";

function create(owner, nonce) {
  return getCreateAddress({from: "0x" + owner.repeat(20), nonce}).toLowerCase();
}

// Transmitter implementation + proxy, minter, token, messenger implementation + proxy.
const registration = {
  version: 1,
  route: {
    source: 0, destination: 6, destinationChainId: 31337,
    sender: create("11", 5), receiver: create("22", 5),
    burnToken: create("11", 3), mintToken: create("22", 3),
    feeRecipient: "0x" + "55".repeat(20)
  },
  sourceTransmitter: create("11", 1),
  destinationTransmitter: create("22", 1),
  sourceMinter: create("11", 2)
};
console.log(JSON.stringify(registration, null, 2));
