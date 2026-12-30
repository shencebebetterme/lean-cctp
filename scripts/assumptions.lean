import Lean
import CCTP

#print axioms CCTP.sound
#print axioms CCTP.complete
#print axioms CCTP.Wire.roundtrip
#print axioms CCTP.Valid.mispaired

open Lean in
run_cmd do
  let header := (← getEnv).header
  for name in [`CCTP, `CCTP.Model, `CCTP.Wire] do
    let some idx := header.moduleNames.idxOf? name | throwError "missing module {name}"
    for info in header.moduleData[idx]!.constants do
      if info.isAxiom then throwError "axiom declaration {info.name}"
      if info.isTheorem then
        for dep in ← collectAxioms info.name do
          unless [``propext, ``Classical.choice, ``Quot.sound].contains dep do
            throwError "unexpected axiom {dep} in {info.name}"
