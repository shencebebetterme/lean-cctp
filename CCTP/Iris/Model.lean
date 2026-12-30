import CCTP.RPC

/-!
A direct, no-hook burn has no business identifier in its 376 bytes.
The merchant supplies the original transaction hash and commercial terms.
The query path and response bind that hash to a complete attestation. A
single transaction may have several observations after re-attestation.
-/
namespace CCTP.Iris
open RPC

/-- The merchant's record contains neither nonce nor destination transaction. -/
structure Order where
  order : Nat
  transactionHash : Nat
  depositor : Nat
  maxFee : Nat
  beneficiary : Nat
  net : Nat
  chainId : Nat
  token : Nat
deriving DecidableEq

def Order.source (o : Order) :=
  (o.order, o.transactionHash, o.depositor, o.maxFee, o.beneficiary)

def Order.destination (o : Order) := (o.order, o.beneficiary, o.net, o.chainId, o.token)

def Order.post (o : Order) (nonce : Nat) : Posting :=
  ⟨o.order, nonce, o.beneficiary, o.net, o.chainId, o.token⟩

def origin (s : Outgoing) :=
  (s.burn.order, s.call.transaction.hash, s.burn.depositor, s.burn.maxFee, s.burn.beneficiary)

def terms (m : Incoming) (w : Window) :=
  (m.receipt.intent.order, m.receipt.beneficiary, m.receipt.net,
    w.policy.route.destinationChainId, m.receipt.token)

/-- Circle's decoded views are optional. Every supplied field is checked
against the packed message, independently of its destination use. -/
inductive Field where
  | version | sourceDomain | destinationDomain | nonce | sender | recipient | destinationCaller
  | minFinalityThreshold | finalityThresholdExecuted | messageBody | bodyVersion
  | burnToken | mintRecipient | amount | messageSender | maxFee | feeExecuted | expirationBlock
  | hookLength
deriving DecidableEq

structure Observation where
  httpStatus : Nat
  requestDomain : Nat
  requestHash : Nat
  sourceTxHash : Nat
  cctpVersion : Nat
  complete : Bool
  eventNonce : Nat
  message : Blob
  attestation : Blob
  decoded : List (Field × Nat)
  mintHashes : List Nat
deriving DecidableEq

/-- Pad on the right to reuse Wire's offset table. The added eight bytes
are always zero, never an external business order. -/
def Observation.word (s : Observation) := Wire.push 8 s.message.value 0
def Observation.intent (s : Observation) := Wire.intent s.word
def Observation.relay (s : Observation) := Wire.relay s.word
def Observation.body (s : Observation) := s.message.value % Wire.base 228
def Observation.blank (s : Observation) := Wire.pack s.intent Wire.empty / Wire.base 8

def Observation.read (s : Observation) : Field → Nat
  | .version => s.intent.version
  | .sourceDomain => s.intent.source
  | .destinationDomain => s.intent.destination
  | .nonce => s.relay.nonce
  | .sender => s.intent.sender
  | .recipient => s.intent.receiver
  | .destinationCaller => s.intent.caller
  | .minFinalityThreshold => s.intent.minimum
  | .finalityThresholdExecuted => s.relay.finality
  | .messageBody => s.body
  | .bodyVersion => s.intent.bodyVersion
  | .burnToken => s.intent.burnToken
  | .mintRecipient => s.intent.beneficiary
  | .amount => s.intent.amount
  | .messageSender => s.intent.depositor
  | .maxFee => s.intent.maxFee
  | .feeExecuted => s.relay.fee
  | .expirationBlock => s.relay.expiry
  | .hookLength => 0

abbrev Observation.OK (s : Observation) (w : Window) : Prop :=
  s.httpStatus = 200 ∧ s.complete = true ∧ s.cctpVersion = 2 ∧
  s.requestDomain = w.policy.route.source ∧ s.requestHash = s.sourceTxHash ∧
  s.message.size = 376 ∧ s.message.value < Wire.base 376 ∧
  0 < s.attestation.size ∧ s.attestation.size % 65 = 0 ∧
  s.attestation.value < Wire.base s.attestation.size ∧
  s.eventNonce = s.relay.nonce ∧
  (s.relay.finality = 1000 ∨ s.relay.finality = 2000) ∧
  s.intent.minimum ≤ s.relay.finality ∧
  (s.decoded.map Prod.fst).Nodup ∧
  s.decoded.all (fun p => decide (p.2 = s.read p.1)) = true

/-- Every completed revision of a query must agree with the settled
transfer on the nonce, original intent and executed fee. Finality, expiry
and signature bytes can differ between revisions. -/
abbrev Observation.Relates (s : Observation) (w : Window) (m : Incoming) : Prop :=
  (⟨m.receipt.intent.order, s.requestHash, s.eventNonce⟩ : Link) ∈ w.policy.links ∧
  s.eventNonce = m.receipt.nonce ∧
  s.intent = {m.receipt.intent with order := 0} ∧
  s.relay.fee = m.receipt.fee ∧
  s.mintHashes.all (fun x => decide (x = m.call.transaction.hash)) = true

/-- Recreate the exact receiveMessage(bytes,bytes) arguments from a single
response. No combining the message of one response with another signature. -/
def Observation.input (s : Observation) : Blob :=
  let msg := ABI.dynamic s.message
  let args := ABI.append (ABI.words [64, 64 + msg.size]) (ABI.append msg (ABI.dynamic s.attestation))
  ABI.append ⟨4, 0x57ecfd28⟩ args

abbrev Observation.Consumed (s : Observation) (w : Window) (m : Incoming) : Prop :=
  s.Relates w m ∧ s.message = ABI.message w.policy m.receipt.message ∧
  s.body = m.receipt.body / Wire.base 8 ∧ s.attestation = m.attestation ∧
  (s.relay.expiry = 0 ∨ m.call.transaction.point.number < s.relay.expiry)

structure Batch where
  window : Window
  orders : List Order
  observations : List Observation
deriving DecidableEq

abbrev Batch.Book (b : Batch) : Prop :=
  (b.orders.map Order.source).Perm (b.window.outgoing.map origin) ∧
  (b.orders.map Order.destination).Perm (b.window.incoming.map fun m => terms m b.window)

/-- Distinguish an inconsistent archive from a missing exact pair. -/
def checks (b : Batch) : List Bool :=
  [RPC.check b.window, decide (b.window.policy.links ≠ []), decide b.Book,
   b.observations.all (fun r => decide (r.OK b.window)),
   b.observations.all (fun r => b.window.incoming.any (fun m => decide (r.Relates b.window m))),
   b.window.incoming.all (fun m => b.observations.any (fun r => decide (r.Consumed b.window m)))]

def check (b : Batch) : Bool := (checks b).all id

structure Evidence (b : Batch) : Prop where
  rpc : RPC.Valid b.window
  plain : b.window.policy.links ≠ []
  book : b.Book
  messages : ∀ r ∈ b.observations, r.OK b.window
  revisions : ∀ r ∈ b.observations, ∃ m ∈ b.window.incoming, r.Relates b.window m
  consumed : ∀ m ∈ b.window.incoming, ∃ r ∈ b.observations, r.Consumed b.window m

theorem checked_iff {b : Batch} : check b = true ↔ Evidence b := by
  simp only [check, checks, List.all_cons, List.all_nil, id_eq, Bool.and_eq_true,
    and_true, List.all_eq_true, List.any_eq_true, decide_eq_true_eq]
  constructor
  · rintro ⟨r, p, a, c, d, e⟩
    exact ⟨RPC.sound r, p, a, c, d, e⟩
  · intro h
    exact ⟨RPC.complete h.rpc, h.plain, h.book, h.messages, h.revisions, h.consumed⟩

end CCTP.Iris
