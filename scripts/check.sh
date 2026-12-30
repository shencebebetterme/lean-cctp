#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")/.."
export LEAN_NUM_THREADS="${LEAN_NUM_THREADS:-4}"
if (( $# > 1 )) || [[ $# == 1 && $1 != --evm ]]; then
  echo "usage: $0 [--evm]" >&2
  exit 2
fi
lake build
lake env leanchecker --verbose CCTP
lake env lean --trust=0 -DwarningAsError=true scripts/assumptions.lean
python3 -S scripts/test_offline.py
if (( $# )); then
  tmp=$(mktemp -d)
  trap 'rm -rf "$tmp"' EXIT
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
  echo "Live CCTP capture, ABI log import and all four archived windows match."
fi
