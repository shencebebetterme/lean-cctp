import CCTP.RPC.Model

/-!
Re-encode the observed V2 calls and every accounting event in the kernel.
Comparing byte counts as well as the packed big-endian values distinguishes
leading zeros and rejects surplus bytes. The attestation is opaque.
-/
namespace CCTP.RPC

namespace ABI

def transferTopic : Nat := 0xddf252ad1be2c89b69c2b068fc378daa952ba7f163c4a11628f55a4df523b3ef
def approvalTopic : Nat := 0x8c5be1e5ebec7d5bd14f71427d1e84f3dd0314c0f7b2291e5b200ac8c7c3b925
def sentTopic : Nat := 0x8c5261668696ce22758910d05bab8f186d6eb247ceac2af2e82c7dc17669b036
def depositTopic : Nat := 0x0c8c1cbdc5190613ebd485511d4e2812cfa45eecb79d845893331fedad5130a5
def receivedTopic : Nat := 0xff48c13eda96b1cceacc6b9edeedc9e9db9d6226afbc30146b720c19d3addb1c
def mintTopic : Nat := 0x50c55e915134d457debfa58eb6f4342956f8b0616d51a89a3659360178e1ab63
def fiatBurnTopic : Nat := 0xcc16f5dbb4873280815c1ee09dbd06736cffcc184412cf7a71a0fdb75d397ca5
def fiatMintTopic : Nat := 0xab8530f87dc9b59234c4623bf917212bb2536d647574c8e7e5da92c2ede0c9f8

def append (x y : Blob) : Blob := ⟨x.size + y.size, Wire.push y.size x.value y.value⟩

def words (xs : List Nat) : Blob := ⟨32 * xs.length, xs.foldl (Wire.push 32) 0⟩

/-- Standard ABI dynamic bytes encoding, including the length and right padding. -/
def dynamic (x : Blob) : Blob :=
  let padding := (32 - x.size % 32) % 32
  append (words [x.size]) ⟨x.size + padding, x.value * Wire.base padding⟩

def message (a : Policy) (n : Nat) : Blob :=
  if a.hooked then ⟨384, n⟩ else ⟨376, n / Wire.base 8⟩

def body (a : Policy) (n : Nat) : Blob :=
  if a.hooked then ⟨236, n⟩ else ⟨228, n / Wire.base 8⟩

def hook (a : Policy) (b : Burn) : Blob := if a.hooked then ⟨8, b.order⟩ else ⟨0, 0⟩

def burnInput (a : Policy) (b : Burn) : Blob :=
  let args := [b.amount, a.route.destination, b.beneficiary, a.route.burnToken, b.caller, b.maxFee, b.minimum]
  if a.hooked then
    append ⟨4, 0x779b432d⟩ (append (words (args ++ [256])) (dynamic (hook a b)))
  else append ⟨4, 0x8e0250ee⟩ (words args)

def mintInput (a : Policy) (m : Receipt) (attestation : Blob) : Blob :=
  let msg := dynamic (message a m.message)
  let args := append (words [64, 64 + msg.size]) (append msg (dynamic attestation))
  append ⟨4, 0x57ecfd28⟩ args

def transfer (token payer receiver amount : Nat) : Event :=
  ⟨token, [transferTopic, payer, receiver], words [amount]⟩

def sent (a : Policy) (b : Burn) : Event :=
  ⟨a.sourceTransmitter, [sentTopic], append (words [32]) (dynamic (message a b.message))⟩

def deposit (a : Policy) (b : Burn) : Event :=
  ⟨a.route.sender, [depositTopic, a.route.burnToken, b.depositor, b.minimum],
    append (words [b.amount, b.beneficiary, a.route.destination, a.route.receiver,
      b.caller, b.maxFee, 224]) (dynamic (hook a b))⟩

def burnEvents (a : Policy) (b : Burn) (allowance : Option Nat) : List Event :=
  let token := a.route.burnToken
  let approval := allowance.toList.map fun amount =>
    Event.mk token [approvalTopic, b.depositor, a.route.sender] (words [amount])
  let burned := if a.fiat then
    [Event.mk token [fiatBurnTopic, a.sourceMinter] (words [b.amount])] else []
  [transfer token b.depositor a.sourceMinter b.amount] ++ approval ++ burned ++
  [transfer token a.sourceMinter 0 b.amount, sent a b, deposit a b]

def minted (a : Policy) (m : Receipt) : Event :=
  ⟨a.route.receiver, [mintTopic, m.beneficiary, m.token], words [m.net, m.fee]⟩

def received (a : Policy) (m : Receipt) : Event :=
  ⟨a.destinationTransmitter, [receivedTopic, m.caller, m.nonce, m.finality],
    append (words [m.source, m.sender, 96]) (dynamic (body a m.body))⟩

def mintTo (a : Policy) (account amount : Nat) : List Event :=
  let token := a.route.mintToken
  let extra := if a.fiat then
    [Event.mk token [fiatMintTopic, a.destinationMinter, account] (words [amount])] else []
  extra ++ [transfer token 0 account amount]

def mintEvents (a : Policy) (m : Receipt) : List Event :=
  let fee := if m.fee = 0 then [] else mintTo a a.route.feeRecipient m.fee
  mintTo a m.beneficiary m.net ++ fee ++ [minted a m, received a m]

def payoutIndex (a : Policy) : Nat := if a.fiat then 1 else 0

end ABI

abbrev Outgoing.OK (x : Outgoing) (a : Policy) (b : Branch) : Prop :=
  x.call.OK b a.sourceDepth x.burn.depositor a.route.sender ∧
  x.call.input = ABI.burnInput a x.burn ∧
  x.call.events = ABI.burnEvents a x.burn x.allowance

def Credit.event (p : Credit) : Event :=
  ABI.transfer p.posting.token 0 p.posting.beneficiary p.posting.net

def Credit.log (p : Credit) : Log := ⟨p.key, false, p.event⟩

abbrev Incoming.OK (x : Incoming) (a : Policy) (b : Branch) : Prop :=
  x.call.OK b a.destinationDepth x.receipt.caller a.destinationTransmitter ∧
  x.receipt.block = x.call.transaction.point.number ∧
  0 < x.attestation.size ∧ x.attestation.size % 65 = 0 ∧
  x.attestation.value < Wire.base x.attestation.size ∧
  x.call.input = ABI.mintInput a x.receipt x.attestation ∧
  x.call.events = ABI.mintEvents a x.receipt ∧
  x.call.logs[ABI.payoutIndex a]? = some (x.credit a).log

end CCTP.RPC
