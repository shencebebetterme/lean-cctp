import CCTP.Audit

/-!
An anchored, direct-call EVM profile. Locations are semantic fields of
the transaction, receipt and log. They are checked separately before any
bridge posting is usable. Non-accounting RPC fields remain in the input
digest and are outside the typed observation.
-/
namespace CCTP.RPC

structure Key where
  chainId : Nat
  blockNumber : Nat
  blockHash : Nat
  transactionHash : Nat
  transactionIndex : Nat
  logIndex : Nat
deriving DecidableEq

structure Credit where
  key : Key
  posting : Posting
deriving DecidableEq

/-- Needed for plain depositForBurn calls, which have no on-chain order ID.
This is an external business binding, never inferred by amount or position. -/
structure Link where
  order : Nat
  transactionHash : Nat
  nonce : Nat
deriving DecidableEq

structure Policy where
  route : Route
  sourceChainId : Nat
  sourceTransmitter : Nat
  destinationTransmitter : Nat
  sourceMinter : Nat
  sourceDepth : Nat
  destinationDepth : Nat
  destinationMinter : Nat
  links : List Link
deriving DecidableEq

def Policy.hooked (a : Policy) : Bool := a.links.isEmpty
def Policy.fiat (a : Policy) : Bool := a.destinationMinter != 0

structure Point where
  number : Nat
  hash : Nat
deriving DecidableEq

structure Header where
  point : Point
  parent : Nat
  transactions : List Nat
deriving DecidableEq

structure Reading where
  point : Point
  token : Nat
  amount : Nat
deriving DecidableEq

structure Holding where
  account : Nat
  reads : List Reading
deriving DecidableEq

structure Branch where
  chainId : Nat
  anchor : Point
  blocks : List Header
  decimalToken : Nat
  decimalHash : Nat
  precision : Nat
deriving DecidableEq

def Branch.points (b : Branch) : List Point := b.anchor :: b.blocks.map Header.point
def Branch.height (b : Branch) : Nat := b.anchor.number + b.blocks.length

def linked (p : Point) : List Header → Bool
  | [] => true
  | h :: hs => decide (h.point.number = p.number + 1 ∧ h.parent = p.hash ∧ 0 < h.point.hash) &&
    linked h.point hs

abbrev Branch.OK (b : Branch) (chain token : Nat) : Prop :=
  b.chainId = chain ∧ 0 < b.anchor.hash ∧ linked b.anchor b.blocks = true ∧
  (b.points.map Point.hash).Nodup ∧ b.decimalToken = token ∧
  b.decimalHash = b.anchor.hash ∧ b.precision = 6

structure Meta where
  point : Point
  hash : Nat
  index : Nat
  sender : Nat
  target : Nat
deriving DecidableEq

def Meta.key (m : Meta) (chain i : Nat) : Key :=
  ⟨chain, m.point.number, m.point.hash, m.hash, m.index, i⟩

structure Blob where
  size : Nat
  value : Nat
deriving DecidableEq

structure Event where
  emitter : Nat
  topics : List Nat
  data : Blob
deriving DecidableEq

structure Log where
  key : Key
  removed : Bool
  event : Event
deriving DecidableEq

structure Call where
  chainId : Nat
  transaction : Meta
  receipt : Meta
  value : Nat
  input : Blob
  status : Nat
  logs : List Log
deriving DecidableEq

def Call.first (c : Call) : Nat := (c.logs.head?.map fun l => l.key.logIndex).getD 0

def Call.events (c : Call) := c.logs.map Log.event

/-- The first log of the first transaction is log zero. Other selected
transactions may have preceding logs from transactions outside the export. -/
abbrev Call.Ordered (c : Call) : Prop :=
  (c.transaction.index ≠ 0 ∨ c.first = 0) ∧
  c.logs.zipIdx.all (fun p => decide
    (p.1.removed = false ∧ p.1.key = c.transaction.key c.chainId (c.first + p.2))) = true

abbrev Call.Included (c : Call) (b : Branch) (depth : Nat) : Prop :=
  c.chainId = b.chainId ∧ c.transaction = c.receipt ∧ 0 < c.transaction.hash ∧
  c.transaction.point.number + depth ≤ b.height ∧
  (b.blocks.flatMap Header.transactions).count c.transaction.hash = 1 ∧
  b.blocks.any (fun h => decide (h.point = c.transaction.point ∧
    h.transactions[c.transaction.index]? = some c.transaction.hash)) = true

abbrev Call.OK (c : Call) (b : Branch) (depth sender target : Nat) : Prop :=
  c.status = 1 ∧ c.value = 0 ∧ c.transaction.sender = sender ∧
  c.transaction.target = target ∧ c.Included b depth ∧ c.Ordered

/-- The source allowance event is optional for ERC-20 implementations.
Its value is not used as evidence of a transfer. -/
structure Outgoing where
  call : Call
  burn : Burn
  allowance : Option Nat
deriving DecidableEq

structure Incoming where
  call : Call
  receipt : Receipt
  attestation : Blob
  payout : Key
deriving DecidableEq

def Incoming.credit (a : Policy) (x : Incoming) : Credit :=
  ⟨x.payout, x.receipt.post a.route⟩

structure Window where
  policy : Policy
  source : Branch
  destination : Branch
  outgoing : List Outgoing
  incoming : List Incoming
  balances : List Holding
  journal : List Credit
  trace : Trace
deriving DecidableEq

def Window.credits (w : Window) := w.incoming.map (Incoming.credit w.policy)
def Window.payers (w : Window) := w.outgoing.map Outgoing.call
def Window.mints (w : Window) := w.incoming.map Incoming.call

def positions (calls : List Call) := calls.flatMap fun c =>
  c.logs.map fun l => (l.key.blockHash, l.key.logIndex)

/-- A block's log indices count across transactions. Unselected transactions
can contribute logs, but consecutive slots leave no room for a gap. -/
abbrev Call.Precedes (p q : Call) : Prop :=
  p.transaction.point.number < q.transaction.point.number ∨
  (p.transaction.point = q.transaction.point ∧ p.transaction.index < q.transaction.index ∧
   p.first + p.logs.length ≤ q.first ∧
   (p.transaction.index + 1 = q.transaction.index → p.first + p.logs.length = q.first))

abbrev distinct (calls : List Call) : Prop :=
  (calls.map fun c => c.transaction.hash).Nodup ∧ (positions calls).Nodup ∧
  calls.Pairwise Call.Precedes

abbrev Policy.OK (a : Policy) : Prop :=
  0 < a.sourceChainId ∧ a.sourceChainId ≠ a.route.destinationChainId ∧
  address a.sourceTransmitter ∧ address a.destinationTransmitter ∧ address a.sourceMinter ∧
  [a.sourceTransmitter, a.sourceMinter, a.route.sender, a.route.burnToken].Nodup ∧
  [a.destinationTransmitter, a.destinationMinter, a.route.receiver, a.route.mintToken].Nodup ∧
  a.destinationMinter < Wire.base 20 ∧ 0 < a.sourceDepth ∧ 0 < a.destinationDepth

abbrev Window.Deployed (w : Window) : Prop :=
  w.policy.OK ∧ w.policy.route = w.trace.route ∧
  w.source.OK w.policy.sourceChainId w.policy.route.burnToken ∧
  w.destination.OK w.policy.route.destinationChainId w.policy.route.mintToken

abbrev Window.Projects (w : Window) : Prop :=
  w.outgoing.map Outgoing.burn = w.trace.burns ∧
  w.incoming.map Incoming.receipt = w.trace.receipts ∧
  w.trace.retries = [] ∧ w.journal.map Credit.posting = w.trace.journal

/-- Without hooks the source transaction and destination nonce must both
be covered by a one-to-one table supplied outside the observations. -/
abbrev Window.Linked (w : Window) : Prop :=
  w.policy.links = [] ∨
  ((w.policy.links.map fun l => (l.order, l.transactionHash)).Perm
    (w.outgoing.map fun b => (b.burn.order, b.call.transaction.hash)) ∧
   (w.policy.links.map fun l => (l.order, l.nonce)).Perm
    (w.incoming.map fun m => (m.receipt.intent.order, m.receipt.nonce)))

/-- Closed deposit addresses, with an independent historical balanceOf
at the anchor and at every subsequent block. No incidental movement. -/
def due (cs : List Credit) (account height : Nat) : Nat :=
  (cs.map fun c =>
    if c.posting.beneficiary = account ∧ c.key.blockNumber ≤ height
    then c.posting.net else 0).sum

def Holding.initial (h : Holding) := (h.reads.head?.map Reading.amount).getD 0

abbrev Holding.OK (h : Holding) (w : Window) : Prop :=
  h.reads.map Reading.point = w.destination.points ∧
  h.reads.all (fun r => decide (r.token = w.policy.route.mintToken ∧
    r.amount = h.initial + due w.credits h.account r.point.number)) = true

def Window.accounts (w : Window) := (w.credits.map fun c => c.posting.beneficiary).eraseDups

abbrev Window.Measured (w : Window) : Prop :=
  (w.balances.map Holding.account).Perm w.accounts ∧
  w.balances.all (fun h => decide (h.OK w)) = true

end CCTP.RPC
