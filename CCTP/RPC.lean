import CCTP.RPC.ABI

/-!
Lift the existing burn-to-posting bijection to exact, canonical EVM log
locations. The JSON adapter supplies calldata, unparsed event payloads,
coordinates from each record, the observed headers and balance snapshots.
The kernel checks the ABI, inclusion, depth and the independently keyed book.
-/
namespace CCTP.RPC

def checks (w : Window) : List Bool :=
  [decide w.Deployed, decide w.Projects, decide w.Linked,
   decide (distinct w.payers), decide (distinct w.mints),
   w.outgoing.all (fun o => decide (o.OK w.policy w.source)),
   w.incoming.all (fun m => decide (m.OK w.policy w.destination)),
   decide (w.credits.map Credit.key).Nodup,
   decide (w.credits.Perm w.journal), decide w.Measured,
   CCTP.check w.trace]

def check (w : Window) : Bool := (checks w).all id

structure Evidence (w : Window) : Prop where
  deployed : w.Deployed
  projects : w.Projects
  linked : w.Linked
  burnsOnce : distinct w.payers
  mintsOnce : distinct w.mints
  burns : ∀ o ∈ w.outgoing, o.OK w.policy w.source
  receipts : ∀ x ∈ w.incoming, x.OK w.policy w.destination
  fresh : (w.credits.map Credit.key).Nodup
  exactBook : w.credits.Perm w.journal
  balances : w.Measured
  legacy : CCTP.Valid w.trace

theorem checked_iff {w : Window} : check w = true ↔ Evidence w := by
  simp only [check, checks, List.all_cons, List.all_nil, id_eq, Bool.and_eq_true,
    and_true, List.all_eq_true, decide_eq_true_eq]
  constructor
  · rintro ⟨a, b, c, d, e, f, g, i, j, k, l⟩
    exact ⟨a, b, c, d, e, f, g, i, j, k, CCTP.sound l⟩
  · intro h
    exact ⟨h.deployed, h.projects, h.linked, h.burnsOnce, h.mintsOnce, h.burns,
      h.receipts, h.fresh, h.exactBook, h.balances, CCTP.complete h.legacy⟩

/-- A payment is a particular zero-to-beneficiary ERC-20 transfer. The
transaction hash occurs at the recorded header slot and is deep enough. -/
structure Located (w : Window) (c : Credit) : Prop where
  chain : c.key.chainId = w.destination.chainId
  depth : c.key.blockNumber + w.policy.destinationDepth ≤ w.destination.height
  block : ∃ h ∈ w.destination.blocks,
    h.point = ⟨c.key.blockNumber, c.key.blockHash⟩ ∧
    h.transactions[c.key.transactionIndex]? = some c.key.transactionHash
  movement : ∃ x ∈ w.incoming, x.credit w.policy = c ∧
    x.call.status = 1 ∧ x.call.receipt.hash = c.key.transactionHash ∧ c.log ∈ x.call.logs
  booked : c ∈ w.journal
  single : ∀ p ∈ w.journal, p.key = c.key → p = c

private theorem byKey {xs : List Credit} (h : (xs.map Credit.key).Nodup)
    {p q : Credit} (hp : p ∈ xs) (hq : q ∈ xs) (same : p.key = q.key) : p = q := by
  induction xs with
  | nil => contradiction
  | cons a rest ih =>
    obtain ⟨first, tail⟩ := List.nodup_cons.mp h
    rcases List.mem_cons.mp hp with rfl | x <;> rcases List.mem_cons.mp hq with rfl | y
    · rfl
    · exact False.elim (first (List.mem_map.mpr ⟨q, y, same.symm⟩))
    · exact False.elim (first (List.mem_map.mpr ⟨p, x, same⟩))
    · exact ih tail x y

theorem Evidence.located {w : Window} (h : Evidence w) {c : Credit} (hc : c ∈ w.credits) :
    Located w c := by
  have booked := h.exactBook.mem_iff.mp hc
  obtain ⟨x, hx, rfl⟩ := List.mem_map.mp hc
  obtain ⟨⟨status, _, _, _, ⟨chain, metaEq, _, depth, _, member⟩, _, ordered⟩,
          _, _, _, _, _, _, actual⟩ := h.receipts x hx
  have pair : ((x.credit w.policy).log, ABI.payoutIndex w.policy) ∈ x.call.logs.zipIdx := by
    apply List.mem_of_getElem? (i := ABI.payoutIndex w.policy)
    rw [List.getElem?_zipIdx, actual]
    simp
  have key : (x.credit w.policy).key =
      x.call.transaction.key x.call.chainId (x.call.first + ABI.payoutIndex w.policy) :=
    (of_decide_eq_true (List.all_eq_true.mp ordered _ pair)).2
  obtain ⟨b, hb, selected⟩ := List.any_eq_true.mp member
  have chosen := of_decide_eq_true selected
  refine ⟨?_, ?_, ⟨b, hb, ?_⟩, ⟨x, hx, rfl, status, ?_, List.mem_of_getElem? actual⟩,
    booked, fun p hp eq => byKey ((h.exactBook.map Credit.key).nodup h.fresh) hp booked eq⟩
  · rw [key]
    exact chain
  · rw [key]
    exact depth
  · rw [key]
    exact chosen
  · rw [key, metaEq]
    rfl

/-- For every credited address and every point exported in the branch,
a balance read exists and includes all credits through that point. -/
def Observed (w : Window) (c : Credit) : Prop :=
  ∃ h ∈ w.balances, h.account = c.posting.beneficiary ∧
    ∀ p ∈ w.destination.points, ∃ r ∈ h.reads, r.point = p ∧
      r.token = w.policy.route.mintToken ∧
      r.amount = h.initial + due w.credits h.account p.number ∧
      (c.key.blockNumber ≤ p.number → h.initial + c.posting.net ≤ r.amount)

private theorem lower {cs : List Credit} {c : Credit} (hc : c ∈ cs) {height}
    (before : c.key.blockNumber ≤ height) :
    c.posting.net ≤ due cs c.posting.beneficiary height := by
  induction cs with
  | nil => contradiction
  | cons p xs ih =>
    rcases List.mem_cons.mp hc with rfl | tail
    · simp [due, before]
    · have rest := ih tail
      simp only [due, List.map_cons, List.sum_cons] at rest ⊢
      omega

theorem Evidence.observed {w : Window} (h : Evidence w) {c : Credit} (hc : c ∈ w.credits) :
    Observed w c := by
  have listed : c.posting.beneficiary ∈ w.accounts :=
    List.mem_eraseDups.mpr (List.mem_map.mpr ⟨c, hc, rfl⟩)
  obtain ⟨a, ha, account⟩ := List.mem_map.mp (h.balances.1.mem_iff.mpr listed)
  obtain ⟨points, reads⟩ := of_decide_eq_true (List.all_eq_true.mp h.balances.2 a ha)
  refine ⟨a, ha, account, ?_⟩
  intro p hp
  rw [← points] at hp
  obtain ⟨r, hr, rfl⟩ := List.mem_map.mp hp
  obtain ⟨token, amount⟩ := of_decide_eq_true (List.all_eq_true.mp reads r hr)
  refine ⟨r, hr, rfl, token, amount, ?_⟩
  intro before
  rw [amount, account]
  exact Nat.add_le_add_left (lower hc before) _

/-- Gross source funding equals one located net transfer plus its fee.
No ordinal pairing of the two chains occurs in this statement. -/
def Delivered (w : Window) (b : Burn) : Prop :=
  ∃ c ∈ w.credits, Located w c ∧ Observed w c ∧ c.posting.order = b.order ∧
    c.posting.beneficiary = b.beneficiary ∧
    ∃ m ∈ w.trace.receipts, m.nonce = c.posting.nonce ∧
      c.posting.net + m.fee = b.debit ∧ m.fee ≤ b.maxFee ∧
      Wire.pack m.intent Wire.empty = b.message

theorem Evidence.delivered {w : Window} (h : Evidence w) {b : Burn} (hb : b ∈ w.trace.burns) :
    Delivered w b := by
  obtain ⟨m, hm, origin, order, beneficiary, _, debit, _, fee, _⟩ := h.legacy.settlements b hb
  have old := hm
  rw [← h.projects.2.1] at hm
  obtain ⟨x, hx, rfl⟩ := List.mem_map.mp hm
  have member : x.credit w.policy ∈ w.credits := List.mem_map_of_mem hx
  obtain ⟨credit, collected, _⟩ := h.legacy.effects _ old
  rw [credit, collected] at debit
  rw [collected] at fee
  exact ⟨_, member, h.located member, h.observed member, order, beneficiary, _, old,
    rfl, debit, fee, origin⟩

structure Valid (w : Window) : Prop extends Evidence w where
  postings : (w.credits.map Credit.posting).Perm w.trace.journal
  transfers : ∀ c ∈ w.credits, Located w c ∧ Observed w c
  settlements : ∀ b ∈ w.trace.burns, Delivered w b

theorem sound {w : Window} (h : check w = true) : Valid w := by
  have e := checked_iff.mp h
  refine ⟨e, ?_, fun _ hc => ⟨e.located hc, e.observed hc⟩, fun _ hb => e.delivered hb⟩
  rw [← e.projects.2.2.2]
  exact e.exactBook.map Credit.posting

theorem complete {w : Window} (h : Valid w) : check w = true := checked_iff.mpr h.toEvidence

/-- Full address, indexed topics and ABI data of a non-removed log at a
specific slot of the selected successful transaction. -/
def Recorded (chain : Branch) (depth : Nat) (call : Call) (event : Event) : Prop :=
  call.status = 1 ∧ call.Included chain depth ∧
  ∃ i : Nat, call.logs[i]? = some (Log.mk (call.transaction.key chain.chainId (call.first + i)) false event)

private theorem recorded {branch depth sender target call event}
    (ok : Call.OK call branch depth sender target) (member : event ∈ call.events) :
    Recorded branch depth call event := by
  obtain ⟨success, _, _, _, included, _, order⟩ := ok
  obtain ⟨log, hl, rfl⟩ := List.mem_map.mp member
  obtain ⟨i, hi, he⟩ := List.getElem_of_mem hl
  have found : call.logs[i]? = some log := List.getElem?_eq_some_iff.mpr ⟨hi, he⟩
  have pair : (log, i) ∈ call.logs.zipIdx := by
    apply List.mem_of_getElem? (i := i)
    rw [List.getElem?_zipIdx, found]
    simp
  have matchLog : log.removed = false ∧ log.key = call.transaction.key call.chainId (call.first + i) :=
    of_decide_eq_true (List.all_eq_true.mp order _ pair)
  refine ⟨success, included, i, ?_⟩
  rw [found, ← included.1, ← matchLog.2, ← matchLog.1]

/-- One witness traverses both chains. Source and destination events are
selected by the original burn intent even when delivery order changes. -/
theorem Valid.provenance {w : Window} (h : Valid w) {b : Burn} (hb : b ∈ w.trace.burns) :
    ∃ s ∈ w.outgoing, ∃ d ∈ w.incoming,
      s.burn = b ∧ Wire.pack d.receipt.intent Wire.empty = b.message ∧
      d.receipt.intent.order = b.order ∧
      Recorded w.source w.policy.sourceDepth s.call (ABI.sent w.policy b) ∧
      Recorded w.source w.policy.sourceDepth s.call (ABI.deposit w.policy b) ∧
      Recorded w.destination w.policy.destinationDepth d.call (ABI.minted w.policy d.receipt) ∧
      Recorded w.destination w.policy.destinationDepth d.call (ABI.received w.policy d.receipt) ∧
      Located w (d.credit w.policy) ∧ Observed w (d.credit w.policy) := by
  obtain ⟨m, hm, bytes, order, _⟩ := h.legacy.settlements b hb
  rw [← h.projects.1] at hb
  rw [← h.projects.2.1] at hm
  obtain ⟨s, hs, rfl⟩ := List.mem_map.mp hb
  obtain ⟨d, hd, rfl⟩ := List.mem_map.mp hm
  obtain ⟨inSrc, _, src⟩ := h.burns _ hs
  obtain ⟨inDst, _, _, _, _, _, dst, _⟩ := h.receipts _ hd
  have member : d.credit w.policy ∈ w.credits := List.mem_map_of_mem hd
  refine ⟨s, hs, d, hd, rfl, bytes, order, recorded inSrc ?_, recorded inSrc ?_,
    recorded inDst ?_, recorded inDst ?_, h.transfers _ member⟩
  · rw [src]
    simp [ABI.burnEvents]
  · rw [src]
    simp [ABI.burnEvents]
  · rw [dst]
    simp [ABI.mintEvents]
  · rw [dst]
    simp [ABI.mintEvents]

/-- With no hook, the external link must identify an actual source
transaction and an actual destination nonce for the same business order. -/
theorem Valid.plainLink {w : Window} (h : Valid w) {l : Link} (hl : l ∈ w.policy.links) :
    ∃ s ∈ w.outgoing, ∃ d ∈ w.incoming,
      s.call.transaction.hash = l.transactionHash ∧ d.receipt.nonce = l.nonce ∧
      s.burn.order = l.order ∧ d.receipt.intent.order = l.order ∧
      (d.credit w.policy) ∈ w.journal := by
  rcases h.linked with empty | ⟨src, dst⟩
  · simp [empty] at hl
  obtain ⟨s, hs, se⟩ := List.mem_map.mp (src.mem_iff.mp (List.mem_map_of_mem hl))
  obtain ⟨d, hd, de⟩ := List.mem_map.mp (dst.mem_iff.mp (List.mem_map_of_mem hl))
  have member : d.credit w.policy ∈ w.credits := List.mem_map_of_mem hd
  exact ⟨s, hs, d, hd, congrArg Prod.snd se, congrArg Prod.snd de,
    congrArg Prod.fst se, congrArg Prod.fst de, h.exactBook.mem_iff.mp member⟩

end CCTP.RPC
