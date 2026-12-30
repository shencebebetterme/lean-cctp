import CCTP.Model

/-!
An order-preserving join is not required. We prove that the two independent
permutations (burns to successful receipts, receipts to posted entries)
still give a unique correct journal row for every order and for every nonce.
-/
namespace CCTP

/-- Facts verified independently in a closed window. -/
structure Facts (t : Trace) : Prop where
  route : t.route.OK
  nonempty : t.burns ≠ []
  sources : ∀ b ∈ t.burns, b.OK t.route
  envelopes : ∀ m ∈ t.receipts, m.Envelope t.route
  mints : ∀ m ∈ t.receipts, m.Mint t.route
  effects : ∀ m ∈ t.receipts, m.Effects
  retries : ∀ r ∈ t.retries, r.OK t.receipts
  orders : (t.burns.map Burn.order).Nodup
  nonces : (t.receipts.map Receipt.nonce).Nodup
  messages : t.origins.Perm t.deliveries
  postings : t.expected.Perm t.journal

theorem check_iff {t : Trace} : check t = true ↔ Facts t := by
  simp only [check, checks, List.all_cons, List.all_nil, id_eq, Bool.and_eq_true, and_true,
    List.all_eq_true, decide_eq_true_eq]
  constructor
  · rintro ⟨a,b,c,d,e,f,g,h,i,j,k⟩
    exact ⟨a,b,c,d,e,f,g,h,i,j,k⟩
  · rintro ⟨a,b,c,d,e,f,g,h,i,j,k⟩
    exact ⟨a,b,c,d,e,f,g,h,i,j,k⟩

/-- Successful call and unique posting for a specific source order. -/
def Settled (t : Trace) (b : Burn) : Prop :=
  ∃ m ∈ t.receipts,
    Wire.pack m.intent Wire.empty = b.message ∧
    m.intent.order = b.order ∧ m.beneficiary = b.beneficiary ∧
    m.credit > 0 ∧ m.credit + m.collected = b.debit ∧ m.issued = b.destroyed ∧
    m.collected ≤ b.maxFee ∧ b.minimum ≤ m.finality ∧
    (∀ r ∈ t.receipts, r.intent.order = b.order → r = m) ∧
    (⟨b.order, m.nonce, b.beneficiary, m.credit, t.route.destinationChainId, t.route.mintToken⟩
      : Posting) ∈ t.journal ∧
    (∀ p ∈ t.journal, p.order = b.order ∨ p.nonce = m.nonce → p = m.post t.route)

def Trace.burned (t : Trace) := (t.burns.map Burn.amount).sum
def Trace.posted (t : Trace) := (t.journal.map Posting.net).sum
def Trace.fees (t : Trace) := (t.receipts.map Receipt.collected).sum

/-- The output includes both recorded evidence and its consequences. -/
structure Valid (t : Trace) : Prop extends Facts t where
  receiptOrders : (t.receipts.map (fun m => m.intent.order)).Nodup
  journalOrders : (t.journal.map Posting.order).Nodup
  journalNonces : (t.journal.map Posting.nonce).Nodup
  settlements : ∀ b ∈ t.burns, Settled t b
  conservation : t.burned = t.posted + t.fees

private theorem same_key {α : Type} {f : α → Nat} {xs : List α}
    (h : (xs.map f).Nodup) {x y : α} (hx : x ∈ xs) (hy : y ∈ xs)
    (key : f x = f y) : x = y := by
  induction xs with
  | nil => simp at hx
  | cons a l ih =>
    obtain ⟨fresh,rest⟩ := List.nodup_cons.mp h
    rcases List.mem_cons.mp hx with rfl | tx
    · rcases List.mem_cons.mp hy with rfl | ty
      · rfl
      · exact False.elim <| fresh (List.mem_map.mpr ⟨y,ty,key.symm⟩)
    · rcases List.mem_cons.mp hy with rfl | ty
      · exact False.elim <| fresh (List.mem_map.mpr ⟨x,tx,key⟩)
      · exact ih rest tx ty

theorem Facts.receiptOrders {t : Trace} (h : Facts t) :
    (t.receipts.map (fun m => m.intent.order)).Nodup := by
  have p := h.messages.map Wire.Intent.order
  simp only [Trace.origins, Trace.deliveries, List.map_map] at p
  exact p.nodup h.orders

theorem Facts.journalOrders {t : Trace} (h : Facts t) :
    (t.journal.map Posting.order).Nodup := by
  have p := h.postings.map Posting.order
  simp only [Trace.expected, List.map_map] at p
  exact p.nodup h.receiptOrders

theorem Facts.journalNonces {t : Trace} (h : Facts t) :
    (t.journal.map Posting.nonce).Nodup := by
  have p := h.postings.map Posting.nonce
  simp only [Trace.expected, List.map_map] at p
  exact p.nodup h.nonces

theorem Facts.settled {t : Trace} (h : Facts t) {b : Burn} (hb : b ∈ t.burns) :
    Settled t b := by
  have source : b.expected t.route ∈ t.origins := List.mem_map_of_mem hb
  obtain ⟨m, hm, matchIntent⟩ := List.mem_map.mp (h.messages.mem_iff.mp source)
  have bound := h.sources b hb
  obtain ⟨bytes, blank, observed, _, _, _, _, _, _, limit, debit, destroyed⟩ := bound
  obtain ⟨beneficiary, token, _, cap, amount⟩ := h.mints m hm
  obtain ⟨credit, fee, supply, _, _⟩ := h.effects m hm
  obtain ⟨_, _, _, _, _, _, _, _, _, _, finality, _⟩ := h.envelopes m hm
  have origin := Wire.origin (received := m.message) bytes blank (observed.trans matchIntent.symm)
  have order : m.intent.order = b.order := congrArg Wire.Intent.order matchIntent
  rw [matchIntent] at beneficiary cap amount supply finality
  simp only [Burn.expected] at beneficiary cap amount supply finality
  have booked : m.post t.route ∈ t.journal :=
    h.postings.mem_iff.mp (List.mem_map_of_mem hm)
  refine ⟨m, hm, origin, order, beneficiary, by omega, by omega, by omega, by omega,
    finality, ?_, ?_, ?_⟩
  · intro r hr same
    exact same_key h.receiptOrders hr hm (same.trans order.symm)
  · simpa only [Receipt.post, order, beneficiary, token, credit] using booked
  · intro p hp same
    cases same with
    | inl ho => exact same_key h.journalOrders hp booked (ho.trans order.symm)
    | inr hn => exact same_key h.journalNonces hp booked hn

private theorem sum_perm {xs ys : List Nat} (h : xs.Perm ys) : xs.sum = ys.sum := by
  induction h with
  | nil => rfl
  | cons _ _ ih => simp only [List.sum_cons, ih]
  | swap => simp only [List.sum_cons]; omega
  | trans _ _ ih jh => exact ih.trans jh

private theorem split_fees {a : Route} {rs : List Receipt}
    (hm : ∀ m ∈ rs, m.Mint a) (he : ∀ m ∈ rs, m.Effects) :
    (rs.map (fun m => m.intent.amount)).sum =
      (rs.map Receipt.net).sum + (rs.map Receipt.collected).sum := by
  induction rs with
  | nil => rfl
  | cons m ms ih =>
    obtain ⟨first, others⟩ := List.forall_mem_cons.mp hm
    obtain ⟨effect, rest⟩ := List.forall_mem_cons.mp he
    have combined := ih others rest
    have amount := first.2.2.2.2
    have fee := effect.2.1
    simp only [List.map_cons, List.sum_cons]
    omega

theorem Facts.conserved {t : Trace} (h : Facts t) :
    t.burned = t.posted + t.fees := by
  have gross := sum_perm (h.messages.map Wire.Intent.amount)
  have net := sum_perm (h.postings.map Posting.net)
  simp only [Trace.origins, Trace.deliveries, List.map_map] at gross
  simp only [Trace.expected, List.map_map] at net
  exact gross.trans ((split_fees h.mints h.effects).trans (congrArg (· + t.fees) net))

theorem sound {t : Trace} (h : check t = true) : Valid t := by
  have facts := check_iff.mp h
  exact ⟨facts, facts.receiptOrders, facts.journalOrders, facts.journalNonces,
    fun _ hb => facts.settled hb, facts.conserved⟩

theorem complete {t : Trace} (h : Valid t) : check t = true :=
  check_iff.mpr h.toFacts

/-- A permutation of intact postings is harmless. -/
theorem Valid.reorder {t : Trace} {rows : List Posting} (h : Valid t)
    (perm : t.journal.Perm rows) : Valid { t with journal := rows } := by
  apply sound
  apply check_iff.mpr
  exact ⟨h.route, h.nonempty, h.sources, h.envelopes, h.mints, h.effects, h.retries,
    h.orders, h.nonces, h.messages, h.postings.trans perm⟩

/-- A valid settlement fixes the multiset of journal rows. -/
theorem Valid.determined {t t' : Trace} (h : Valid t) (k : Valid t')
    (route : t.route = t'.route) (receipts : t.receipts = t'.receipts) :
    t.journal.Perm t'.journal := by
  have same : t.expected = t'.expected := by
    simp only [Trace.expected, route, receipts]
  have p := h.postings.symm
  rw [same] at p
  exact p.trans k.postings

def mispair (p q : Posting) (rest : List Posting) : List Posting :=
  {q with order := p.order} :: {p with order := q.order} :: rest

/-- If the first two journal entries exchange all settlement details except
order ID, the new journal preserves its totals and ordered IDs. Even the
multiset of destination transfers is unchanged. Nevertheless the new journal
cannot be valid. No assumption of equal amounts or exactly two rows is needed. -/
theorem Valid.mispaired {t : Trace} {p q : Posting} {rest : List Posting}
    (h : Valid t) (original : t.journal = p :: q :: rest) :
    let changed := { t with journal := mispair p q rest }
    changed.posted = t.posted ∧
    changed.journal.map Posting.order = t.journal.map Posting.order ∧
    (changed.journal.map (fun r => { r with order := 0 })).Perm
      (t.journal.map (fun r => { r with order := 0 })) ∧
    ¬ Valid changed := by
  dsimp only
  refine ⟨?_, ?_, ?_, ?_⟩
  · simp only [Trace.posted, original, mispair, List.map_cons, List.sum_cons]
    omega
  · rw [original]
    rfl
  · rw [original]
    exact List.Perm.swap _ _ _
  · intro k
    have perm := h.determined k rfl rfl
    have orders := h.journalOrders
    have nonces := h.journalNonces
    rw [original] at perm orders nonces
    simp only [List.map_cons, List.nodup_cons, List.mem_cons, not_or] at orders nonces
    have swapped : {q with order := p.order} ∈ p :: q :: rest :=
      perm.mem_iff.mpr List.mem_cons_self
    rcases List.mem_cons.mp swapped with eq | tail
    · exact nonces.1.1 (congrArg Posting.nonce eq).symm
    · rcases List.mem_cons.mp tail with eq | rem
      · have same := congrArg Posting.order eq
        exact orders.1.1 same
      · have member := List.mem_map_of_mem (f := Posting.order) rem
        exact orders.1.2 member

end CCTP
