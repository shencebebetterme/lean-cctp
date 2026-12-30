import Lean
import CCTP

#print axioms CCTP.sound
#print axioms CCTP.complete
#print axioms CCTP.Wire.roundtrip
#print axioms CCTP.Valid.mispaired
#print axioms CCTP.Audit.checked_iff
#print axioms CCTP.Audit.retry_preserves_state

#print axioms CCTP.RPC.sound
#print axioms CCTP.RPC.complete
#print axioms CCTP.RPC.Valid.provenance
#print axioms CCTP.RPC.Valid.plainLink
#print axioms CCTP.RPC.Evidence.observed

#print axioms CCTP.Iris.sound
#print axioms CCTP.Iris.complete
#print axioms CCTP.Iris.Valid.link
#print axioms CCTP.Iris.Evidence.uniqueUse
#print axioms CCTP.Iris.Observation.roundtrip
#print axioms CCTP.Iris.Observation.expired

open Lean in
run_cmd do
  let header := (← getEnv).header
  for name in [`CCTP, `CCTP.Model, `CCTP.Settlement, `CCTP.Wire, `CCTP.Audit,
               `CCTP.RPC, `CCTP.RPC.ABI, `CCTP.RPC.Model, `CCTP.Iris, `CCTP.Iris.Model] do
    let some idx := header.moduleNames.idxOf? name | throwError "missing module {name}"
    for info in header.moduleData[idx]!.constants do
      if info.isAxiom then throwError "axiom declaration {info.name}"
      if info.isTheorem then
        for dep in ← collectAxioms info.name do
          unless [``propext, ``Classical.choice, ``Quot.sound].contains dep do
            throwError "unexpected axiom {dep} in {info.name}"
