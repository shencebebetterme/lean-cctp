import Std

/-!
The 148-byte MessageV2 header followed by a 228-byte BurnMessageV2 prefix
and an application-specific 8-byte unsigned order number. Offsets count
from the most significant byte. A fixed-width word is stored as one Nat.
-/
namespace CCTP.Wire

def base (n : Nat) : Nat := 256 ^ n

def read (wire offset width : Nat) : Nat :=
  wire / base (384 - (offset + width)) % base width

/-- The source-defined fields that must survive off-chain processing. -/
structure Intent where
  version : Nat
  source : Nat
  destination : Nat
  sender : Nat
  receiver : Nat
  caller : Nat
  minimum : Nat
  bodyVersion : Nat
  burnToken : Nat
  beneficiary : Nat
  amount : Nat
  depositor : Nat
  maxFee : Nat
  order : Nat
deriving DecidableEq

/-- Only these four slots may differ between MessageSent and receiveMessage. -/
structure Relay where
  nonce : Nat
  finality : Nat
  fee : Nat
  expiry : Nat
deriving DecidableEq

def empty : Relay := ⟨0, 0, 0, 0⟩

def intent (w : Nat) : Intent :=
  ⟨read w 0 4, read w 4 4, read w 8 4,
   read w 44 32, read w 76 32, read w 108 32, read w 140 4,
   read w 148 4, read w 152 32, read w 184 32, read w 216 32,
   read w 248 32, read w 280 32, read w 376 8⟩

def relay (w : Nat) : Relay :=
  ⟨read w 12 32, read w 144 4, read w 312 32, read w 344 32⟩

/-- Append a fixed-width big-endian field to a prefix. -/
def push (width hi field : Nat) : Nat := field + base width * hi

def pack (i : Intent) (r : Relay) : Nat :=
  let a := push 4 i.version i.source
  let a := push 4 a i.destination
  let a := push 32 a r.nonce
  let a := push 32 a i.sender
  let a := push 32 a i.receiver
  let a := push 32 a i.caller
  let a := push 4 a i.minimum
  let a := push 4 a r.finality
  let a := push 4 a i.bodyVersion
  let a := push 32 a i.burnToken
  let a := push 32 a i.beneficiary
  let a := push 32 a i.amount
  let a := push 32 a i.depositor
  let a := push 32 a i.maxFee
  let a := push 32 a r.fee
  let a := push 32 a r.expiry
  push 8 a i.order

private theorem step (w offset len : Nat) (h : offset + len ≤ 384) :
    push len (w / base (384 - offset)) (read w offset len) =
      w / base (384 - (offset + len)) := by
  have factor : base (384 - offset) = base (384 - (offset + len)) * base len := by
    unfold base
    rw [← Nat.pow_add, show 384 - (offset + len) + len = 384 - offset by omega]
  unfold push read
  rw [factor, ← Nat.div_div_eq_div_mul, Nat.add_comm, Nat.div_add_mod]

/-- The offset table loses no byte. The bound is supplied by a 384-byte input. -/
theorem roundtrip {w : Nat} (h : w < base 384) : pack (intent w) (relay w) = w := by
  have first : read w 0 4 = w / base (384 - 4) := by
    have e := step w 0 4 (by decide)
    rw [Nat.sub_zero, Nat.div_eq_of_lt h] at e
    simpa [push] using e
  simp only [pack, intent, relay]
  rw [first, step w 4 4 (by decide), step w 8 4 (by decide), step w 12 32 (by decide),
    step w 44 32 (by decide), step w 76 32 (by decide), step w 108 32 (by decide),
    step w 140 4 (by decide), step w 144 4 (by decide), step w 148 4 (by decide),
    step w 152 32 (by decide), step w 184 32 (by decide), step w 216 32 (by decide),
    step w 248 32 (by decide), step w 280 32 (by decide), step w 312 32 (by decide),
    step w 344 32 (by decide), step w 376 8 (by decide)]
  exact Nat.div_one w

/-- In particular the received bytes determine all source bytes if those
four slots started empty and the immutable fields agree. -/
theorem origin {sent received : Nat} (bound : sent < base 384)
    (blank : relay sent = empty) (same : intent sent = intent received) :
    pack (intent received) empty = sent := by
  rw [← same, ← blank, roundtrip bound]

end CCTP.Wire
