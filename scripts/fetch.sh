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

# The second RPC exercise deploys the official FiatTokenV2_2 implementation.
dir=.work/fiat
rev=405efc100c016ed1a437063b6274b4e24ea7b8b1
if [[ ! -e "$dir" ]]; then
  git clone --depth 1 --branch v2.2.0 \
    https://github.com/circlefin/stablecoin-evm.git "$dir"
fi
test "$(git -C "$dir" rev-parse HEAD)" = "$rev"
