#!/bin/bash
# flock + nice + ionice wrapper for the nightly tent pipeline.
set -euo pipefail
DIR="${HOME}/tentai"
LOCK="${DIR}/history/nightly.lock"
mkdir -p "${DIR}/history"
exec 9>"${LOCK}"
if ! flock -n 9; then
  echo "nightly already running"
  exit 0
fi
export PATH="/usr/bin:/bin:${HOME}/.local/bin"
LOG="${DIR}/history/nightly.log"
{
  echo "===== $(date) ====="
  nice -n 10 ionice -c3 /usr/bin/python3 "${DIR}/tools/nightly.py" "$@"
} >>"${LOG}" 2>&1
