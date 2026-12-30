import CCTP.Wire

/-!
An accounting window for one registered EVM-to-EVM route. A window is
closed by the caller. Every burn is expected to have settled exactly once.
The source call order, destination call order and journal order may differ.
-/
namespace CCTP

structure Route where
  source : Nat
  destination : Nat
  destinationChainId : Nat
  sender : Nat
  receiver : Nat
  burnToken : Nat
  mintToken : Nat
  feeRecipient : Nat
deriving DecidableEq

/-- MessageSent bytes and DepositForBurn observations plus measured decreases. -/
structure Burn where
  message : Nat
  order : Nat
  depositor : Nat
  beneficiary : Nat
  amount : Nat
  maxFee : Nat
  minimum : Nat
  caller : Nat
  debit : Nat
  destroyed : Nat
deriving DecidableEq

/-- Business rows have no source or destination positional index. -/
structure Posting where
  order : Nat
  nonce : Nat
  beneficiary : Nat
  net : Nat
  chainId : Nat
  token : Nat
deriving DecidableEq

/-- The actual 384-byte input, block.number, MessageReceived, MintAndWithdraw,
balance and supply increments and usedNonces readings. -/
structure Receipt where
  message : Nat
  block : Nat
  caller : Nat
  source : Nat
  sender : Nat
  nonce : Nat
  finality : Nat
  body : Nat
  beneficiary : Nat
  token : Nat
  net : Nat
  fee : Nat
  credit : Nat
  collected : Nat
  issued : Nat
  before : Nat
  after : Nat
deriving DecidableEq

inductive Outcome where
  | nonceUsed | otherRevert | success
deriving DecidableEq

/-- Optional retries observed after the successful calls in this batch. -/
structure Retry where
  message : Nat
  reason : Outcome
  logs : Nat
  credit : Nat
  collected : Nat
  issued : Nat
  before : Nat
  after : Nat
deriving DecidableEq

structure Trace where
  route : Route
  burns : List Burn
  receipts : List Receipt
  retries : List Retry
  journal : List Posting
deriving DecidableEq

def Burn.expected (a : Route) (b : Burn) : Wire.Intent :=
  ⟨1, a.source, a.destination, a.sender, a.receiver, b.caller, b.minimum, 1,
   a.burnToken, b.beneficiary, b.amount, b.depositor, b.maxFee, b.order⟩

def Receipt.intent (m : Receipt) : Wire.Intent := Wire.intent m.message

def Receipt.post (a : Route) (m : Receipt) : Posting :=
  ⟨m.intent.order, m.nonce, m.beneficiary, m.net, a.destinationChainId, m.token⟩

def Trace.origins (t : Trace) := t.burns.map (Burn.expected t.route)
def Trace.deliveries (t : Trace) := t.receipts.map Receipt.intent
def Trace.expected (t : Trace) := t.receipts.map (Receipt.post t.route)

/-- Multiset subtraction. Removing one match at a time exposes repeated rows. -/
def Trace.missing (t : Trace) : List Posting :=
  t.journal.foldl List.erase t.expected

def Trace.unexpected (t : Trace) : List Posting :=
  t.expected.foldl List.erase t.journal

/-- Diagnostic for an indexer that keeps only the legacy nonce width.
This projection is deliberately excluded from approval decisions. -/
def Trace.low64 (t : Trace) : List Nat :=
  t.receipts.map (fun m => m.nonce % (2 ^ 64))

abbrev address (x : Nat) := 0 < x ∧ x < Wire.base 20

abbrev Route.OK (a : Route) : Prop :=
  a.source ≠ a.destination ∧ a.destinationChainId > 0 ∧
  address a.sender ∧ address a.receiver ∧ address a.burnToken ∧
  address a.mintToken ∧ address a.feeRecipient

/-- The profile uses a single 64-bit order number per hook and the two
standard finality levels. Addresses are zero-extended EVM addresses. -/
abbrev Burn.OK (a : Route) (b : Burn) : Prop :=
  b.message < Wire.base 384 ∧ Wire.relay b.message = Wire.empty ∧
  Wire.intent b.message = b.expected a ∧
  0 < b.order ∧ address b.depositor ∧ address b.beneficiary ∧
  b.beneficiary ≠ a.feeRecipient ∧ b.caller < Wire.base 20 ∧
  (b.minimum = 1000 ∨ b.minimum = 2000) ∧ b.maxFee < b.amount ∧
  b.debit = b.amount ∧ b.destroyed = b.amount

abbrev Receipt.Envelope (a : Route) (m : Receipt) : Prop :=
  m.message < Wire.base 384 ∧ m.source = a.source ∧ m.sender = a.sender ∧
  m.body = m.message % Wire.base 236 ∧
  m.nonce = (Wire.relay m.message).nonce ∧ 0 < m.nonce ∧
  m.finality = (Wire.relay m.message).finality ∧ address m.caller ∧
  (m.intent.caller = 0 ∨ m.intent.caller = m.caller) ∧
  (m.finality = 1000 ∨ m.finality = 2000) ∧ m.intent.minimum ≤ m.finality ∧
  ((Wire.relay m.message).expiry = 0 ∨ m.block < (Wire.relay m.message).expiry)

abbrev Receipt.Mint (a : Route) (m : Receipt) : Prop :=
  m.beneficiary = m.intent.beneficiary ∧ m.token = a.mintToken ∧
  m.fee = (Wire.relay m.message).fee ∧ m.fee ≤ m.intent.maxFee ∧
  m.net + m.fee = m.intent.amount

abbrev Receipt.Effects (m : Receipt) : Prop :=
  m.credit = m.net ∧ m.collected = m.fee ∧ m.issued = m.intent.amount ∧
  m.before = 0 ∧ m.after = 1

abbrev Receipt.OK (a : Route) (m : Receipt) : Prop :=
  m.Envelope a ∧ m.Mint a ∧ m.Effects

abbrev Retry.OK (successes : List Receipt) (r : Retry) : Prop :=
  r.message ∈ successes.map Receipt.message ∧ r.reason = .nonceUsed ∧
  r.logs = 0 ∧ r.credit = 0 ∧ r.collected = 0 ∧ r.issued = 0 ∧
  r.before = 1 ∧ r.after = 1

/-- Separate checks let an auditor distinguish a wrong journal join from
a source, receipt, duplicate, or replay problem. -/
def checks (t : Trace) : List Bool :=
  [decide t.route.OK,
   decide (t.burns ≠ []),
   t.burns.all (fun b => decide (b.OK t.route)),
   t.receipts.all (fun m => decide (m.Envelope t.route)),
   t.receipts.all (fun m => decide (m.Mint t.route)),
   t.receipts.all (fun m => decide m.Effects),
   t.retries.all (fun r => decide (r.OK t.receipts)),
   decide ((t.burns.map Burn.order).Nodup),
   decide ((t.receipts.map Receipt.nonce).Nodup),
   decide (t.origins.Perm t.deliveries),
   decide (t.expected.Perm t.journal)]

def check (t : Trace) : Bool := (checks t).all id

end CCTP
