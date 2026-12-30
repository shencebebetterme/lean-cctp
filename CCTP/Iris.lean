import CCTP.Iris.Model

/-!
For every merchant order exhibit one source burn, one actual attested byte
pair used by the mint and one exactly located credit. Optional historical
revisions do not introduce additional payments.
-/
namespace CCTP.Iris
open RPC

private theorem byKey {α : Type} {f : α → Nat} {xs : List α}
    (keys : (xs.map f).Nodup) {p q : α} (hp : p ∈ xs) (hq : q ∈ xs)
    (same : f p = f q) : p = q := by
  obtain ⟨i, hi, rfl⟩ := List.getElem_of_mem hp
  obtain ⟨j, hj, rfl⟩ := List.getElem_of_mem hq
  have eq : i = j := (keys.getElem_inj (i := i) (j := j) (hi := by simpa) (hj := by simpa)).mp (by simpa using same)
  subst j
  rfl

/-- Appending a bounded external label does not affect any original byte
of the unhooked message, even when the label is later changed. -/
theorem eraseLabel (i : Wire.Intent) (r : Wire.Relay) (small : i.order < Wire.base 8) :
    Wire.pack {i with order := 0} r / Wire.base 8 = Wire.pack i r / Wire.base 8 := by
  have pos : 0 < Wire.base 8 := by decide
  simp only [Wire.pack, Wire.push, Nat.add_mul_div_left _ _ pos, Nat.div_eq_of_lt small,
    Nat.zero_div]

set_option exponentiation.threshold 512 in
/-- Round trip through the common layout, with no loss of leading bytes. -/
theorem Observation.roundtrip {s : Observation} {w : Window} (h : s.OK w) :
    Wire.pack s.intent s.relay / Wire.base 8 = s.message.value := by
  have bound : s.word < Wire.base 384 := by
    have lt : s.message.value < Wire.base 376 := h.2.2.2.2.2.2.1
    have product : Wire.base 384 = Wire.base 8 * Wire.base 376 := by
      exact (Nat.pow_add 256 8 376).symm
    rw [product]
    simp only [word, Wire.push, Nat.zero_add]
    exact Nat.mul_lt_mul_of_pos_left lt (by decide)
  rw [intent, relay, Wire.roundtrip bound]
  simp only [word, Wire.push, Nat.zero_add, Nat.mul_div_cancel_left _ (show 0 < Wire.base 8 by decide)]

theorem Evidence.registrations {b : Batch} (h : Evidence b) :
    (b.window.policy.links.map Link.order).Nodup ∧
    (b.window.policy.links.map Link.transactionHash).Nodup ∧
    (b.window.policy.links.map Link.nonce).Nodup := by
  obtain ⟨src, dst⟩ := h.rpc.linked.resolve_left h.plain
  have orders := h.rpc.legacy.orders
  have nonces := h.rpc.legacy.nonces
  have txs := h.rpc.burnsOnce.1
  rw [← h.rpc.projects.1] at orders
  rw [← h.rpc.projects.2.1] at nonces
  have a := (src.map Prod.fst).symm
  have x := (src.map Prod.snd).symm
  have n := (dst.map Prod.snd).symm
  simp only [Window.payers, List.map_map, Function.comp_def] at orders nonces txs a x n
  exact ⟨a.nodup orders, x.nodup txs, n.nodup nonces⟩

/-- All archived revisions for a transaction use exactly the same nonce.
Conversely two different source transactions cannot share a nonce. -/
theorem Evidence.bijection {b : Batch} (h : Evidence b) {r q : Observation}
    (hr : r ∈ b.observations) (hq : q ∈ b.observations) :
    r.sourceTxHash = q.sourceTxHash ↔ r.eventNonce = q.eventNonce := by
  obtain ⟨_, _, a, _⟩ := h.revisions r hr
  obtain ⟨_, _, z, _⟩ := h.revisions q hq
  rw [← (h.messages r hr).2.2.2.2.1, ← (h.messages q hq).2.2.2.2.1]
  exact ⟨fun eq => congrArg Link.nonce (byKey h.registrations.2.1 a z eq),
    fun eq => congrArg Link.transactionHash (byKey h.registrations.2.2 a z eq)⟩

/-- Polling can observe the same response repeatedly. Two revisions for a
source transaction can both explain a mint only with the same entire pair. -/
theorem Evidence.uniqueUse {b : Batch} (h : Evidence b) {r q : Observation} {d m : Incoming}
    (hr : r ∈ b.observations) (hq : q ∈ b.observations)
    (hd : d ∈ b.window.incoming) (hm : m ∈ b.window.incoming)
    (used : r.Consumed b.window d) (other : q.Consumed b.window m)
    (same : r.sourceTxHash = q.sourceTxHash) :
    d = m ∧ r.message = q.message ∧ r.attestation = q.attestation := by
  have nonces := h.rpc.legacy.nonces
  rw [← h.rpc.projects.2.1, List.map_map] at nonces
  have eq : d.receipt.nonce = m.receipt.nonce :=
    used.1.2.1.symm.trans (((h.bijection hr hq).mp same).trans other.1.2.1)
  have rows := byKey nonces hd hm eq
  subst m
  exact ⟨rfl, used.2.1.trans other.2.1.symm, used.2.2.2.1.trans other.2.2.2.1.symm⟩

theorem Observation.expired {r : Observation} {m : Incoming} {w : Window}
    (finite : 0 < r.relay.expiry) (late : r.relay.expiry ≤ m.call.transaction.point.number) :
    ¬ r.Consumed w m := by
  intro h
  exact h.2.2.2.2.elim (Nat.ne_of_gt finite) (Nat.not_lt_of_ge late)

/-- Within a valid window the full raw pair, including the actual signature
bytes, reconstitutes the destination calldata byte for byte. -/
theorem Evidence.calldata {b : Batch} (h : Evidence b) {r : Observation} {m : Incoming}
    (hm : m ∈ b.window.incoming) (used : r.Consumed b.window m) :
    r.input = m.call.input := by
  obtain ⟨_, _, _, _, _, raw, _⟩ := h.rpc.receipts _ hm
  rw [raw, Observation.input, used.2.1, used.2.2.2.1]
  rfl

/-- Complete publication-to-booking witness. It identifies the original
burn despite the off-chain API choosing the nonce after that transaction. -/
structure Connected (b : Batch) (o : Order) (s : Outgoing) (r : Observation) (d : Incoming) : Prop where
  burn : s ∈ b.window.outgoing
  response : r ∈ b.observations
  mint : d ∈ b.window.incoming
  order : s.burn.order = o.order
  transaction : s.call.transaction.hash = o.transactionHash
  request : r.requestHash = o.transactionHash
  source : r.sourceTxHash = o.transactionHash
  registration : (⟨o.order, o.transactionHash, r.eventNonce⟩ : Link) ∈ b.window.policy.links
  sent : ABI.sent b.window.policy s.burn ∈ s.call.events
  original : ABI.message b.window.policy s.burn.message = ⟨376, r.blank⟩
  observed : r.OK b.window
  used : r.Consumed b.window d
  transactionInput : r.input = d.call.input
  nonce : r.eventNonce = d.receipt.nonce
  fee : r.relay.fee ≤ o.maxFee
  gross : o.net + r.relay.fee = s.burn.amount
  credit : (d.credit b.window.policy).posting = o.post r.eventNonce
  position : Located b.window (d.credit b.window.policy)
  balance : Observed b.window (d.credit b.window.policy)
  unique : ∀ p ∈ b.window.journal, p.posting.order = o.order ∨ p.posting.nonce = r.eventNonce →
    p = d.credit b.window.policy

private theorem sourceOf {b : Batch} (h : Evidence b) {o : Order} {s : Outgoing} {d : Incoming}
    {r : Observation} (hs : s ∈ b.window.outgoing) (os : s.burn.order = o.order)
    (tx : s.call.transaction.hash = o.transactionHash) (od : d.receipt.intent.order = o.order)
    (matched : r.Relates b.window d) : r.requestHash = o.transactionHash := by
  have pairs := (h.rpc.linked.resolve_left h.plain).1
  obtain ⟨l, hl, equal⟩ := List.mem_map.mp (pairs.mem_iff.mpr (List.mem_map_of_mem hs))
  have hash : l.transactionHash = s.call.transaction.hash := congrArg Prod.snd equal
  have num : l.order = s.burn.order := congrArg Prod.fst equal
  have eq := byKey h.registrations.1 matched.1 hl (od.trans (num.trans os).symm)
  exact (congrArg Link.transactionHash eq).trans (hash.trans tx)

private theorem oneCredit {b : Batch} (h : Evidence b) {p q : Credit}
    (hp : p ∈ b.window.journal) (hq : q ∈ b.window.journal)
    (same : p.posting.order = q.posting.order ∨ p.posting.nonce = q.posting.nonce) : p = q := by
  have byOrder := h.rpc.legacy.journalOrders
  have byNonce := h.rpc.legacy.journalNonces
  rw [← h.rpc.projects.2.2.2, List.map_map] at byOrder byNonce
  exact same.elim (byKey byOrder hp hq) (byKey byNonce hp hq)

theorem Evidence.connected {b : Batch} (h : Evidence b) {o : Order} (ho : o ∈ b.orders) :
    ∃ s r d, Connected b o s r d := by
  obtain ⟨s, hs, src⟩ := List.mem_map.mp (h.book.1.mem_iff.mp (List.mem_map_of_mem ho))
  obtain ⟨d, hd, dst⟩ := List.mem_map.mp (h.book.2.mem_iff.mp (List.mem_map_of_mem ho))
  simp only [origin, Order.source, Prod.mk.injEq] at src
  simp only [terms, Order.destination, Prod.mk.injEq] at dst
  obtain ⟨os, tx, _, maxFee, _⟩ := src
  obtain ⟨od, beneficiary, net, chain, token⟩ := dst
  obtain ⟨r, hr, used⟩ := h.consumed d hd
  have matchR := used.1
  have request := sourceOf h hs os tx od matchR
  have reg := matchR.1
  rw [od, request] at reg
  have hs' : s.burn ∈ b.window.trace.burns := h.rpc.projects.1 ▸ List.mem_map_of_mem hs
  have hd' : d.receipt ∈ b.window.trace.receipts := h.rpc.projects.2.1 ▸ List.mem_map_of_mem hd
  obtain ⟨m, hm, original, _, _, _, gross, _, fee, _, unique, _⟩ := h.rpc.legacy.settlements _ hs'
  have eq := unique d.receipt hd' (od.trans os.symm)
  subst m
  obtain ⟨credit, paid, _⟩ := h.rpc.legacy.effects _ hd'
  obtain ⟨_, _, _, _, _, _, _, _, _, _, debit, _⟩ := h.rpc.legacy.sources _ hs'
  rw [credit, paid, debit, net, ← matchR.2.2.2.1] at gross
  rw [paid, maxFee, ← matchR.2.2.2.1] at fee
  have member : d.credit b.window.policy ∈ b.window.credits := List.mem_map_of_mem hd
  obtain ⟨located, recorded⟩ := h.rpc.transfers _ member
  refine ⟨s, r, d, hs, hr, hd, os, tx, request, (h.messages r hr).2.2.2.2.1.symm.trans request,
    reg, ?_, ?_, h.messages r hr, used, h.calldata hd used, matchR.2.1, fee, gross,
    ?_, located, recorded, ?_⟩
  · rw [(h.rpc.burns s hs).2.2]
    simp [ABI.burnEvents]
  · have plain : b.window.policy.hooked = false := by simpa [Policy.hooked] using h.plain
    have small : d.receipt.intent.order < Wire.base 8 := Nat.mod_lt _ (by decide)
    rw [ABI.message, plain, Observation.blank, matchR.2.2.1, eraseLabel _ _ small, original]
    rfl
  · simp only [Incoming.credit, Receipt.post, Order.post, od, beneficiary, net, chain, token,
      matchR.2.1]
  · intro p hp same
    apply oneCredit h hp located.booked
    exact same.imp (fun e => e.trans od.symm) (fun e => e.trans matchR.2.1)

structure Valid (b : Batch) : Prop extends Evidence b where
  paid : ∀ o ∈ b.orders, ∃ s r d, Connected b o s r d
  stable : ∀ r ∈ b.observations, ∀ q ∈ b.observations,
    r.sourceTxHash = q.sourceTxHash ↔ r.eventNonce = q.eventNonce

theorem sound {b : Batch} (h : check b = true) : Valid b := by
  have e := checked_iff.mp h
  exact ⟨e, fun _ ho => e.connected ho, fun _ hr _ hq => e.bijection hr hq⟩

theorem complete {b : Batch} (h : Valid b) : check b = true := checked_iff.mpr h.toEvidence

/-- Every exported deployment link has a merchant record and a consumed
observation. No extra registration can bypass the order-to-mint proof. -/
theorem Valid.link {b : Batch} (h : Valid b) {l : Link} (hl : l ∈ b.window.policy.links) :
    ∃ o ∈ b.orders, ∃ s r d, Connected b o s r d ∧
      (⟨o.order, o.transactionHash, r.eventNonce⟩ : Link) = l := by
  obtain ⟨x, hx, _, _, _, _, order, _⟩ := h.rpc.plainLink hl
  obtain ⟨o, ho, src⟩ := List.mem_map.mp (h.book.1.mem_iff.mpr (List.mem_map_of_mem hx))
  obtain ⟨s, r, d, connected⟩ := h.paid o ho
  have key : o.order = x.burn.order := congrArg Prod.fst src
  exact ⟨o, ho, s, r, d, connected, byKey h.registrations.1 connected.registration hl
    (key.trans order)⟩

end CCTP.Iris
