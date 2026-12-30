#!/usr/bin/env bash
# The compiler reads Git objects at these commits, never edits the checkouts.
set -euo pipefail
cd "$(dirname "$0")/.."
dir=.work/circle
rev=4061786a5726bc05f99fcdb53b0985599f0dbaf7
if [[ ! -e "$dir" ]]; then
  git clone --depth 1 --branch release-2025-10-01T154348 \
    https://github.com/circlefin/evm-cctp-contracts.git "$dir"
fi
test "$(git -C "$dir" rev-parse HEAD)" = "$rev"
git -C "$dir" submodule update --init --depth 1 lib/memview-sol lib/openzeppelin-contracts
