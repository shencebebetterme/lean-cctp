#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")/.."
export LEAN_NUM_THREADS="${LEAN_NUM_THREADS:-4}"
if (( $# > 1 )) || [[ $# == 1 && $1 != --evm ]]; then
  echo "usage: $0 [--evm]" >&2
  exit 2
fi
lake --wfail build
lake env leanchecker --verbose CCTP CCTP.Settlement CCTP.Model CCTP.Wire CCTP.Audit
lake env lean --trust=0 -DwarningAsError=true scripts/assumptions.lean
python3 -S scripts/test_offline.py
python3 -S scripts/test_audit.py
if (( $# )); then
  tmp=$(mktemp -d)
  trap 'rm -rf "$tmp"' EXIT
  node scripts/local_deployment.mjs > "$tmp/expected.json"
  cmp config/local-deployment.json "$tmp/expected.json"
  node scripts/capture.mjs "$tmp/capture" --raw
  for name in baseline good alternate bad; do
    calls=$name
    if [[ $name == bad ]]; then calls=good; fi
    cmp "examples/$name.json" "$tmp/capture/$name.json"
    python3 -S scripts/from_logs.py "$tmp/capture/raw/$calls.calls.json" \
      "$tmp/capture/raw/$name.journal.json" "$tmp/$name.json"
    cmp "examples/$name.json" "$tmp/$name.json"
  done
  for path in examples/raw/*.json; do
    cmp "$path" "$tmp/capture/raw/${path##*/}"
  done
  # Baseline and good have fresh local chain state, but use the very same
  # deployment coordinates and one shared nonce. Test an erroneous merge.
  raw="$tmp/capture/raw"
  pair=(--window "$tmp/expected.json" "$raw/baseline.calls.json" "$raw/baseline.journal.json"
        --window "$tmp/expected.json" "$raw/good.calls.json" "$raw/good.journal.json")
  for action in write verify; do
    status=0
    python3 -S scripts/audit.py "${pair[@]}" "--$action" "$tmp/batch" > "$tmp/$action.json" || status=$?
    [[ $status == 1 ]] || { echo "Expected a proven nonce collision" >&2; exit 1; }
  done
  cmp "$tmp/write.json" "$tmp/verify.json"
  python3 -S - "$tmp/verify.json" <<'PY'
import json, pathlib, sys
report = json.loads(pathlib.Path(sys.argv[1]).read_bytes())
if (report["windows"] != [True, True] or not report["verified"] or report["accepted"]
        or [int(d["nonce"], 16) for d in report["duplicates"]] != [2**255 + 17]):
    raise SystemExit("unexpected cross-window collision")
print("The two local windows pass separately. Their merged nonce history fails as expected.")
PY
  echo "Live CCTP capture, ABI log import and all four archived windows match."
fi
