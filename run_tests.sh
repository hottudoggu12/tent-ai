#!/bin/bash
# The code expects the repo at ~/tentai. Run the tests under a throwaway HOME that symlinks to this checkout.
# Tests that need a live Home Assistant, history CSVs or the Pi are not included or will be skipped/fail; see README.
set -u
REPO="$(cd "$(dirname "$0")" && pwd)"
H="$(mktemp -d)"; ln -s "$REPO" "$H/tentai"
export HOME="$H" PYTHONDONTWRITEBYTECODE=1
cd "$H/tentai"; fail=0
for t in test_*.py tools/test_*.py; do
  if timeout 180 python3 "$t" >/tmp/tent_test.out 2>&1; then echo "PASS $t"; else echo "FAIL $t: $(tail -1 /tmp/tent_test.out | cut -c1-120)"; fail=1; fi
done
rm -rf "$H"; exit $fail
