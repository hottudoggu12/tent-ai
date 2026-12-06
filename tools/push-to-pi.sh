#!/bin/bash
# Push /home/growuser/tentai to tentai-pi staging, then ask tentai-pi to take a hardlink snapshot.
# Read-only on the source tree. Never deletes source files. Never touches tent loops.
set -euo pipefail
export PATH=/usr/bin:/bin:/usr/sbin:/sbin
SRC=/home/growuser/tentai
LOG_DIR="$SRC/history"
LOG="$LOG_DIR/push-to-pi.log"
REMOTE_INCOMING=/srv/tentbackups/incoming/linux/tentai
mkdir -p "$LOG_DIR"

log() { echo "$(date --iso-8601=seconds) $*" | tee -a "$LOG"; }

pi_host() {
  if ssh tentai-pi "test -x /usr/local/lib/tentai-pi/backup.sh && echo ok" >/dev/null 2>&1; then
    echo tentai-pi
    return 0
  fi
  if ssh tentai-pi-ts "test -x /usr/local/lib/tentai-pi/backup.sh && echo ok" >/dev/null 2>&1; then
    echo tentai-pi-ts
    return 0
  fi
  return 1
}

log "push start"
PI=$(pi_host) || { log "ERROR: tentai-pi not reachable on LAN or Tailscale"; exit 1; }
log "using $PI"

EXCLUDES=(
  --exclude='__pycache__/'
  --exclude='venv/'
  --exclude='.venv/'
  --exclude='*.pyc'
  --exclude='.cache/'
  --exclude='node_modules/'
  --exclude='.pytest_cache/'
  --exclude='bios-flash/'
  --exclude='history/nightly.lock'
  --exclude='dash_queue.lock'
)

ssh "$PI" "mkdir -p $REMOTE_INCOMING /srv/tentbackups/incoming/linux/tentlog"
nice -n 10 ionice -c3 rsync -aH --numeric-ids "${EXCLUDES[@]}" \
  -e "ssh -o BatchMode=yes" \
  "$SRC/" "$PI:$REMOTE_INCOMING/"
log "rsync tentai done"
if [ -d "$HOME/tentlog" ]; then
  nice -n 10 ionice -c3 rsync -aH --numeric-ids \
    --exclude='*.log' \
    -e "ssh -o BatchMode=yes" \
    "$HOME/tentlog/" "$PI:/srv/tentbackups/incoming/linux/tentlog/"
  log "rsync tentlog done"
fi
ssh "$PI" "/usr/local/lib/tentai-pi/backup.sh --linux-only"
log "push ok"
