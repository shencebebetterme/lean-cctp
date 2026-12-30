import CCTP.Settlement

/-!
An import includes a deployment supplied independently of the log export.
Each successful receipt consumes a nonce at its destination transmitter.
One key must identify exactly one posted settlement even across windows
and source domains. Failed retries do not consume a second key.
-/

namespace CCTP.Audit

structure Deployment where
  route : Route
  sourceTransmitter : Nat
  destinationTransmitter : Nat
  sourceMinter : Nat
  deriving DecidableEq

structure BurnRead where
  userBefore : Nat
  userAfter : Nat
  supplyBefore : Nat
  supplyAfter : Nat

structure State where
  user : Nat
  fees : Nat
  supply : Nat
  used : Nat

structure DestinationRead where
  before : State
  after : State

structure Window where
  expected : Deployment
  observed : Deployment
  trace : Trace
  burns : List BurnRead
  receipts : List DestinationRead
  retries : List DestinationRead

abbrev Window.Aligned (w : Window) : Prop :=
  w.expected = w.observed ∧ w.trace.route = w.expected.route ∧
  address w.expected.sourceTransmitter ∧ address w.expected.destinationTransmitter ∧
  address w.expected.sourceMinter

/-- Use additive identities, so an invalid decrease cannot be hidden by
    truncated natural-number subtraction. Length equality prevents zip loss. -/
abbrev DestinationRead.Shows (r : DestinationRead) (credit collected issued before after : Nat) :=
  r.before.user + credit = r.after.user ∧ r.before.fees + collected = r.after.fees ∧
  r.before.supply + issued = r.after.supply ∧ r.before.used = before ∧ r.after.used = after

abbrev Window.Measured (w : Window) : Prop :=
  w.burns.length = w.trace.burns.length ∧ w.receipts.length = w.trace.receipts.length ∧
  w.retries.length = w.trace.retries.length ∧
  (∀ p ∈ w.burns.zip w.trace.burns,
    p.1.userBefore = p.1.userAfter + p.2.debit ∧
    p.1.supplyBefore = p.1.supplyAfter + p.2.destroyed) ∧
  (∀ p ∈ w.receipts.zip w.trace.receipts,
    p.1.Shows p.2.credit p.2.collected p.2.issued p.2.before p.2.after) ∧
  (∀ p ∈ w.retries.zip w.trace.retries,
    p.1.Shows p.2.credit p.2.collected p.2.issued p.2.before p.2.after)

theorem retry_preserves_state {w : Window} (measured : w.Measured) (ok : CCTP.Valid w.trace)
    {r : DestinationRead} (hr : r ∈ w.retries) : r.before = r.after := by
  have covered := List.map_fst_zip (Nat.le_of_eq measured.2.2.1)
  rw [← covered] at hr
  obtain ⟨⟨read, tx⟩, pair, rfl⟩ := List.mem_map.mp hr
  obtain ⟨_, _, _, credit, fees, issued, used, after⟩ :=
    ok.retries tx (List.of_mem_zip pair).2
  obtain ⟨balance, treasury, supply, beforeUsed, afterUsed⟩ := measured.2.2.2.2.2 _ pair
  simp only [credit, fees, issued, Nat.add_zero] at balance treasury supply
  simp only [used, after] at beforeUsed afterUsed
  cases read with
  | mk before after =>
    cases before
    cases after
    grind

structure Key where
  chainId : Nat
  transmitter : Nat
  nonce : Nat
  deriving DecidableEq

def Window.key (w : Window) (nonce : Nat) : Key :=
  ⟨w.trace.route.destinationChainId, w.observed.destinationTransmitter, nonce⟩

def Window.tag (w : Window) (p : Posting) : Key × Posting := (w.key p.nonce, p)

/-- The keys read directly from successful calls in their observed order. -/
def keys (ws : List Window) : List Key :=
  ws.flatMap fun w => w.trace.receipts.map fun m => w.key m.nonce

/-- Expected postings, derived only from the received messages. -/
def claims (ws : List Window) : List (Key × Posting) :=
  ws.flatMap fun w => w.trace.expected.map w.tag

/-- Postings from the independent journal, including duplicates. -/
def ledger (ws : List Window) : List (Key × Posting) :=
  ws.flatMap fun w => w.trace.journal.map w.tag

theorem keys_of_claims (ws : List Window) : (claims ws).map Prod.fst = keys ws := by
  simp [claims, keys, List.map_flatMap, Trace.expected, Function.comp_def,
    Window.tag, Receipt.post]

theorem postings_perm {ws : List Window} (good : ∀ w ∈ ws, CCTP.Valid w.trace) :
    (claims ws).Perm (ledger ws) := by
  induction ws with
  | nil => exact .nil
  | cons w rest ih =>
    obtain ⟨head, tail⟩ := List.forall_mem_cons.mp good
    exact List.Perm.append (head.postings.map w.tag) (ih tail)

private theorem same_entry {xs : List (Key × Posting)} (fresh : (xs.map Prod.fst).Nodup)
    {a b : Key × Posting} (ha : a ∈ xs) (hb : b ∈ xs) (eq : a.1 = b.1) : a = b := by
  induction xs with
  | nil => contradiction
  | cons x xs ih =>
    obtain ⟨here, later⟩ := List.nodup_cons.mp fresh
    rcases List.mem_cons.mp ha with rfl | u <;> rcases List.mem_cons.mp hb with rfl | v
    · rfl
    · exact False.elim (here (List.mem_map.mpr ⟨b, v, eq.symm⟩))
    · exact False.elim (here (List.mem_map.mpr ⟨a, u, eq⟩))
    · exact ih later u v

/-- The receipt's key selects a unique journal entry across all windows. -/
def Attributed (ws : List Window) : Prop :=
  ∀ w ∈ ws, ∀ m ∈ w.trace.receipts,
    (w.key m.nonce, m.post w.trace.route) ∈ ledger ws ∧
    ∀ row ∈ ledger ws, row.1 = w.key m.nonce → row.2 = m.post w.trace.route

theorem attributed {ws : List Window} (fresh : ((ledger ws).map Prod.fst).Nodup)
    (exactRows : (claims ws).Perm (ledger ws)) : Attributed ws := by
  intro w hw m hm
  have entry : (w.key m.nonce, m.post w.trace.route) ∈ ledger ws :=
    exactRows.mem_iff.mp (List.mem_flatMap.mpr ⟨w, hw, List.mem_map.mpr
      ⟨m.post w.trace.route, List.mem_map_of_mem hm, rfl⟩⟩)
  exact ⟨entry, fun _ member same => congrArg Prod.snd (same_entry fresh member entry same)⟩

structure Valid (ws : List Window) : Prop where
  nonempty : ws ≠ []
  each : ∀ w ∈ ws, w.Aligned ∧ w.Measured ∧ CCTP.Valid w.trace
  fresh : (keys ws).Nodup
  journalFresh : ((ledger ws).map Prod.fst).Nodup
  posted : (claims ws).Perm (ledger ws)
  identified : Attributed ws

def check (ws : List Window) : Bool :=
  !ws.isEmpty && ws.all (fun w => decide w.Aligned && (decide w.Measured && CCTP.check w.trace)) &&
  decide (keys ws).Nodup

theorem checked_iff {ws : List Window} : check ws = true ↔ Valid ws := by
  have nonnil : (!ws.isEmpty) = true ↔ ws ≠ [] := by cases ws <;> simp
  simp only [check, Bool.and_eq_true, nonnil,
    List.all_eq_true, decide_eq_true_eq]
  constructor
  · rintro ⟨⟨nonempty, each⟩, fresh⟩
    have valid (w) (hw : w ∈ ws) := CCTP.sound (each w hw).2.2
    have matched := postings_perm valid
    have journal := (matched.map Prod.fst).nodup ((keys_of_claims ws).symm ▸ fresh)
    exact ⟨nonempty, fun w hw => ⟨(each w hw).1, (each w hw).2.1, valid w hw⟩,
      fresh, journal, matched, attributed journal matched⟩
  · intro v
    exact ⟨⟨v.nonempty, fun w hw =>
      ⟨(v.each w hw).1, (v.each w hw).2.1, CCTP.complete (v.each w hw).2.2⟩⟩, v.fresh⟩

end CCTP.Audit
