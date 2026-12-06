#!/bin/bash
# Nightly ingest of TentAI trees into rotating hardlink snapshots.
# Preferred path is a push into /srv/tentbackups/incoming from each source.
# Never deletes anything on the source hosts.
set -euo pipefail
export PATH=/usr/bin:/bin:/usr/sbin:/sbin
ROOT=/srv/tentbackups
LOG_DIR="$ROOT/logs"
KEEP=7
STAMP=$(date +%F)
mkdir -p "$LOG_DIR"
LOG="$LOG_DIR/backup-$STAMP.log"
KEY="$HOME/.ssh/id_ed25519_tentai-pi"
RSYNC=(nice -n 19 ionice -c3 rsync -aH --numeric-ids)
EXCLUDES=(
  --exclude='__pycache__/'
  --exclude='venv/'
  --exclude='.venv/'
  --exclude='*.pyc'
  --exclude='.cache/'
  --exclude='node_modules/'
  --exclude='bios-flash/'
  --exclude='.pytest_cache/'
  --exclude='history/nightly.lock'
  --exclude='dash_queue.lock'
)

log() { echo "$(date -Iseconds) $*" | tee -a "$LOG"; }

prune_old() {
  local dest="$1"
  local snaps n i
  mapfile -t snaps < <(find "$dest" -maxdepth 1 -mindepth 1 -type d -name '20*-*-*' | sort)
  n=${#snaps[@]}
  if (( n <= KEEP )); then
    return 0
  fi
  i=0
  while (( i < n - KEEP )); do
    log "prune ${snaps[$i]}"
    rm -rf "${snaps[$i]}"
    i=$((i+1))
  done
}

snapshot() {
  local name="$1"
  local src="$2"
  local dest="$ROOT/$name"
  local dest_snap tmp linkdest=()
  mkdir -p "$dest"
  dest_snap="$dest/$STAMP"
  tmp="$dest/.partial-$STAMP"
  rm -rf "$tmp"
  mkdir -p "$tmp"
  if [ -e "$dest/latest" ]; then
    linkdest=(--link-dest="$dest/latest")
  fi
  log "rsync $name from $src"
  "${RSYNC[@]}" --delete "${EXCLUDES[@]}" "${linkdest[@]}" "$src" "$tmp/"
  if [ -d "$dest_snap" ]; then
    rm -rf "$dest_snap.old"
    mv "$dest_snap" "$dest_snap.old"
  fi
  mv "$tmp" "$dest_snap"
  ln -sfn "$dest_snap" "$dest/latest"
  rm -rf "$dest_snap.old"
  prune_old "$dest"
  log "$name snapshot $(du -sh "$dest_snap" | awk '{print $1}') total=$(du -sh "$dest" | awk '{print $1}')"
}

ingest_windows() {
  local incoming="$ROOT/incoming/windows"
  local tar="$ROOT/incoming/windows.tar"
  mkdir -p "$incoming"
  if [ -f "$tar" ]; then
    log "extract $tar"
    rm -rf "$incoming"
    mkdir -p "$incoming"
    nice -n 19 ionice -c3 tar -xf "$tar" -C "$incoming"
  fi
  local src=""
  if [ -d "$incoming/TentAI/app" ]; then
    src="$incoming/TentAI/"
  elif [ -d "$incoming/app" ]; then
    src="$incoming/"
  fi
  if [ -z "$src" ]; then
    log "windows incoming not present; skip"
    return 1
  fi
  snapshot windows "$src"
  if [ -f "$tar" ]; then
    rm -f "$tar"
  fi
  rm -rf "$incoming"
  mkdir -p "$incoming"
  return 0
}

ingest_linux() {
  local incoming="$ROOT/incoming/linux"
  mkdir -p "$incoming"
  local src=""
  if [ -f "$incoming/tentai/state.json" ] || [ -f "$incoming/tentai/live.log" ]; then
    src="$incoming/tentai/"
  elif [ -f "$incoming/state.json" ] || [ -f "$incoming/live.log" ]; then
    src="$incoming/"
  fi
  if [ -z "$src" ]; then
    log "linux incoming not present; skip"
    return 1
  fi
  snapshot linux "$src"
  local stamp_dir="$ROOT/linux/$STAMP"
  local tlog="$ROOT/incoming/linux/tentlog"
  if [ -d "$tlog" ]; then
    mkdir -p "$stamp_dir/tentlog"
    "${RSYNC[@]}" "$tlog/" "$stamp_dir/tentlog/"
    log "tentlog copied into $stamp_dir/tentlog"
  fi
  archive_month "$stamp_dir"
  rm -rf "$incoming"
  mkdir -p "$incoming"
  return 0
}

# Fallback only: if the small-rig push did not stage files, try an ssh pull.
# Preferred path is the push; this does not require opening sshd if it is off.
pull_linux() {
  local target
  local hosts=("growuser@growrig-ts.example.lan" "growuser@growrig.example.lan")
  if [ ! -f "$KEY" ]; then
    log "linux pull skipped: no key"
    return 1
  fi
  for target in "${hosts[@]}"; do
    if ssh -i "$KEY" -o BatchMode=yes -o ConnectTimeout=8 -o StrictHostKeyChecking=accept-new \
        "$target" "test -d /home/growuser/tentai" >/dev/null 2>&1; then
      log "linux ssh fallback pull at $target"
      local dest="$ROOT/linux"
      local dest_snap tmp linkdest=()
      mkdir -p "$dest"
      dest_snap="$dest/$STAMP"
      tmp="$dest/.partial-$STAMP"
      rm -rf "$tmp"
      mkdir -p "$tmp"
      if [ -e "$dest/latest" ]; then
        linkdest=(--link-dest="$dest/latest")
      fi
      "${RSYNC[@]}" --delete "${EXCLUDES[@]}" "${linkdest[@]}" \
        -e "ssh -i $KEY -o BatchMode=yes -o ConnectTimeout=15" \
        "$target:/home/growuser/tentai/" "$tmp/"
      if [ -d "$dest_snap" ]; then
        rm -rf "$dest_snap.old"
        mv "$dest_snap" "$dest_snap.old"
      fi
      mv "$tmp" "$dest_snap"
      ln -sfn "$dest_snap" "$dest/latest"
      rm -rf "$dest_snap.old"
      prune_old "$dest"
      log "linux snapshot $(du -sh "$dest_snap" | awk '{print $1}') total=$(du -sh "$dest" | awk '{print $1}')"
      archive_month "$dest_snap"
      return 0
    fi
  done
  log "linux pull skipped: ssh not reachable on growrig-ts.example.lan or growrig.example.lan"
  return 1
}

ingest_ha() {
  local incoming="$ROOT/incoming/ha"
  local dest="$ROOT/ha"
  mkdir -p "$incoming" "$dest"
  local moved=0
  shopt -s nullglob
  local f s
  for f in "$incoming"/standby_full_*.tar; do
    [ -f "$f" ] || continue
    log "ingest HA $(basename "$f") ($(du -h "$f" | awk '{print $1}'))"
    mv -f "$f" "$dest/"
    for s in "$f.sha256" "$f.txt"; do
      if [ -f "$s" ]; then
        mv -f "$s" "$dest/"
      fi
    done
    moved=1
  done
  shopt -u nullglob
  python3 - "$dest" "$KEEP" << 'PY'
import sys
from pathlib import Path
d=Path(sys.argv[1]); keep=int(sys.argv[2])
tars=sorted(d.glob("standby_full_*.tar"), key=lambda p: p.stat().st_mtime, reverse=True)
for old in tars[keep:]:
    for p in (old, Path(str(old)+".sha256"), Path(str(old)+".txt")):
        if p.exists():
            p.unlink()
            print(f"prune {p}")
PY
  local latest=""
  latest=$(ls -1t "$dest"/standby_full_*.tar 2>/dev/null | head -1 || true)
  if [ -n "$latest" ]; then
    if [ -f "$dest/UNAVAILABLE.txt" ]; then
      mv -f "$dest/UNAVAILABLE.txt" "$dest/UNAVAILABLE.txt.prev"
    fi
    log "HA latest $(basename "$latest") $(du -h "$latest" | awk '{print $1}') mtime=$(date -d "@$(stat -c %Y "$latest")" +%F'T'%T)"
    return 0
  fi
  log "HA full backup not present; skip"
  return 1
}


archive_month() {
  local snap="$1"
  local dest="$ROOT/archive/$(date +%Y-%m)"
  local f destf
  mkdir -p "$dest"
  if [ ! -d "$snap" ]; then
    log "archive skip: snapshot missing $snap"
    return 0
  fi
  for f in \
    history/full/tent_4x4_full.csv \
    history/full/tent_2x2_full.csv \
    history/clean/tent_4x4.csv \
    history/clean/tent_2x2.csv \
    decisions.csv \
    decisions2x2.csv \
    history/writer_log.csv \
    history/watering_log.csv \
    history/dht11_room2x2.csv
  do
    if [ -f "$snap/$f" ]; then
      destf="$dest/$(basename "$f").gz"
      gzip -c -n "$snap/$f" > "$destf.tmp"
      mv -f "$destf.tmp" "$destf"
    fi
  done
  if [ -d "$snap/tentlog" ]; then
    nice -n 19 ionice -c3 tar -czf "$dest/tentlog.tar.gz.tmp" -C "$snap/tentlog" .
    mv -f "$dest/tentlog.tar.gz.tmp" "$dest/tentlog.tar.gz"
  fi

  if [ -f "$ROOT/logs/dht11_room2x2.csv" ]; then
    destf="$dest/dht11_room2x2.csv.gz"
    gzip -c -n "$ROOT/logs/dht11_room2x2.csv" > "$destf.tmp"
    mv -f "$destf.tmp" "$destf"
  fi
  log "archive month $dest $(du -sh "$dest" | awk '{print $1}')"
}

MODE="${1:-all}"
log "backup start mode=$MODE"
status=0
case "$MODE" in
  --windows-only)
    ingest_windows || status=1
    ;;
  --linux-only)
    ingest_linux || pull_linux || status=1
    ;;
  --ha-only)
    ingest_ha || status=1
    ;;
  all|--all|"")
    ingest_windows || log "windows ingest not run this pass"
    ingest_linux || pull_linux || log "linux backup not run this pass"
    ingest_ha || log "ha backup not run this pass"
    if [ ! -d "$ROOT/windows/latest" ] && [ ! -d "$ROOT/linux/latest" ]; then
      status=1
    fi
    ;;
  *)
    log "unknown mode $MODE"
    status=2
    ;;
esac

find "$LOG_DIR" -type f -name 'backup-*.log' -mtime +30 -delete 2>/dev/null || true
log "backup end status=$status"
exit "$status"
