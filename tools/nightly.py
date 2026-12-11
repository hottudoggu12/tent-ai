#!/usr/bin/env python3
"""Nightly pipeline: export, ingest, shadow retrain with a no-worse gate, tests, backup to F:\\TentAI.

Never auto-promotes the response model to live control. Never writes tent ports or the 4x4 heater.
Usage: python3 ~/tentai/tools/nightly.py
       python3 ~/tentai/tools/nightly.py --skip-fit     # backup + ingest only
       python3 ~/tentai/tools/nightly.py --backup-only
"""
from __future__ import annotations

import argparse, json, os, shutil, subprocess, sys, time
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

DIR = Path.home() / "tentai"
HIST = DIR / "history"
CLEAN = HIST / "clean"
SAMPLES = HIST / "samples"
LOCAL_BAK = HIST / "backups"
MODELS = HIST / "models"
LIVE_MODEL = DIR / "response_models.json"
SSH_KEY = Path.home() / ".config" / "tent" / "id_tentai_backup"
KNOWN = Path.home() / ".config" / "tent" / "known_hosts_mainpc"
REMOTE = "mainuser@mainrig-ts2.example.lan"
REMOTE_ROOT = "F:/TentAI"

# Windows local-backup branch. Linux behavior is unchanged unless TENTAI_BACKUP_LOCAL=1.
# TENTAI_BACKUP_LOCAL=1 forces local copy; =0 forces the SSH path.
# TENTAI_BACKUP_ROOT overrides the destination root (default F:/TentAI).


def use_local_backup():
    env = os.environ.get("TENTAI_BACKUP_LOCAL", "").strip().lower()
    if env in ("1", "true", "yes"):
        return True
    if env in ("0", "false", "no"):
        return False
    return os.name == "nt"


def backup_root():
    return Path(os.environ.get("TENTAI_BACKUP_ROOT", REMOTE_ROOT))


def tar_bin():
    if os.name == "nt":
        p = Path(os.environ.get("SYSTEMROOT", r"C:\Windows")) / "System32" / "tar.exe"
        if p.exists():
            return str(p)
    return "tar"

TZ = ZoneInfo("America/New_York")
DAILY_KEEP = 14
WEEKLY_KEEP = 8
TESTS = [
    "test_rules.py", "test_stage_io.py", "test_response.py",
    "test_tent2x2.py", "test_ingest.py", "test_sample_minute.py", "test_build_full.py",
    "test_watering_log.py", "test_dehum.py", "test_ctrl2x2.py",
    "test_water_alert.py", "test_tentalert_soil.py",
]


def ssh_cmd():
    return ["ssh", "-i", str(SSH_KEY), "-o", f"UserKnownHostsFile={KNOWN}",
            "-o", "IdentitiesOnly=yes", "-o", "BatchMode=yes", "-o", "ConnectTimeout=20"]


def log(msg):
    print(f"[{datetime.now(TZ).strftime('%H:%M:%S %Z')}] {msg}", flush=True)


def run(cmd, cwd=None, timeout=None, check=True):
    log("$ " + " ".join(str(c) for c in cmd))
    p = subprocess.run(cmd, cwd=cwd or DIR, timeout=timeout, text=True,
                       stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
    if p.stdout:
        sys.stdout.write(p.stdout)
        if not p.stdout.endswith("\n"):
            sys.stdout.write("\n")
    if check and p.returncode != 0:
        raise RuntimeError(f"command failed ({p.returncode}): {cmd[0]}")
    return p


def mae_pair(payload, tent):
    try:
        m = payload["tents"][tent]["test_mae"]["model"]
        return float(m["temp_f"]["mae"]), float(m["rh"]["mae"])
    except (KeyError, TypeError, ValueError):
        return None


def not_worse(new, old):
    """True if new T and RH MAE are no higher than old on both tents. Missing old -> install."""
    reasons = []
    if old is None:
        return True, "no previous model; installing shadow file"
    for tent in ("4x4", "2x2"):
        n, o = mae_pair(new, tent), mae_pair(old, tent)
        if n is None:
            return False, f"{tent} new model missing test MAE"
        if o is None:
            reasons.append(f"{tent} no baseline MAE")
            continue
        nt, nr = n
        ot, orh = o
        if nt > ot + 1e-9 or nr > orh + 1e-9:
            return False, f"{tent} worse MAE T {nt} vs {ot} / RH {nr} vs {orh}"
        reasons.append(f"{tent} T {nt}<= {ot} RH {nr}<= {orh}")
    return True, "; ".join(reasons)


def step_export():
    script = DIR / "tools" / "export_latest.py"
    if not script.exists():
        log("export_latest.py missing, skip")
        return
    try:
        run([sys.executable, str(script)], timeout=180, check=False)
    except Exception as e:
        log(f"export_latest failed (continuing): {e}")



def step_full():
    """Append/rebuild history/full tables after ingest. Never writes tent ports.
    A failure is logged and must not abort ingest, tests, or the loops."""
    if os.environ.get("TENTAI_SKIP_FULL", "").strip().lower() in ("1", "true", "yes"):
        log("build_full skipped (TENTAI_SKIP_FULL)")
        return
    script = DIR / "tools" / "build_full.py"
    if not script.exists():
        log("build_full.py missing, skip")
        return
    try:
        run([sys.executable, str(script)], timeout=1800, check=True)
    except Exception as e:
        log(f"build_full failed (continuing): {e}")


def step_ingest():
    run([sys.executable, str(DIR / "tools" / "ingest.py"), "--no-seed"], timeout=600)


def step_grade():
    script = DIR / "tools" / "grade_decisions.py"
    if not script.exists():
        log("grade_decisions.py missing, skip")
        return
    run([sys.executable, str(script)], timeout=300, check=False)


def step_fit():
    MODELS.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(TZ).strftime("%Y%m%d_%H%M")
    dest = MODELS / stamp
    dest.mkdir(parents=True, exist_ok=True)
    out_json = dest / "response_models.json"
    out_txt = dest / "response_backtest.txt"
    p = run([sys.executable, str(DIR / "fit_response.py"),
             "--from-clean", "--no-install",
             "--out-json", str(out_json), "--out-txt", str(out_txt)],
            timeout=3600, check=False)
    if p.returncode != 0 or not out_json.exists():
        log("fit_response failed; leaving live shadow model untouched")
        return False, "fit failed"
    new = json.loads(out_json.read_text())
    old = json.loads(LIVE_MODEL.read_text()) if LIVE_MODEL.exists() else None
    ok, why = not_worse(new, old)
    (dest / "gate.txt").write_text(f"{'INSTALL' if ok else 'HOLD'} {why}\n")
    log(f"no-worse gate: {'INSTALL' if ok else 'HOLD'} ({why})")
    if ok:
        if LIVE_MODEL.exists():
            shutil.copy2(LIVE_MODEL, dest / "response_models.prev.json")
        shutil.copy2(out_json, LIVE_MODEL)
        if out_txt.exists():
            shutil.copy2(out_txt, HIST / "response_backtest.txt")
        log("installed new shadow model (not promoted to live control)")
    return ok, why


def step_tests():
    failed = []
    for name in TESTS:
        path = DIR / name
        if not path.exists():
            continue
        p = run([sys.executable, str(path)], timeout=180, check=False)
        if p.returncode != 0:
            failed.append(name)
    if failed:
        raise RuntimeError("tests failed: " + ", ".join(failed))
    log("all tests passed")


def rollback_model(reason):
    # If a just-installed model is suspected, restore dest/response_models.prev if present
    cands = sorted(MODELS.glob("*/response_models.prev.json"), key=lambda p: p.stat().st_mtime, reverse=True)
    if not cands or not LIVE_MODEL.exists():
        log(f"rollback skipped ({reason})")
        return
    latest_prev = cands[0]
    # only roll back if live was just copied from the same stamp dir
    if latest_prev.parent.joinpath("response_models.json").exists():
        shutil.copy2(latest_prev, LIVE_MODEL)
        log(f"rolled live shadow model back from {latest_prev}")


def ssh_ok():
    if not SSH_KEY.exists() or not KNOWN.exists():
        return False
    p = subprocess.run(ssh_cmd() + [REMOTE, "cmd.exe /c if exist F:\\TentAI\\data (echo SSH_OK) else (echo NO_DIR)"],
                       timeout=25, text=True, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
    out = (p.stdout or "").strip()
    log("ssh probe: " + out.replace("\r", " ").split("\n")[-1][:120])
    return p.returncode == 0 and "SSH_OK" in out


def _scp(src, dest):
    cmd = ["scp", "-i", str(SSH_KEY), "-o", f"UserKnownHostsFile={KNOWN}",
           "-o", "IdentitiesOnly=yes", "-o", "BatchMode=yes", "-o", "ConnectTimeout=20",
           str(src), f"{REMOTE}:{dest}"]
    return run(cmd, timeout=1800, check=False)


def _remote(cmd):
    return run(ssh_cmd() + [REMOTE, cmd], timeout=60, check=False)


def make_archive(stamp, weekly=False):
    LOCAL_BAK.mkdir(parents=True, exist_ok=True)
    name = f"tentai-{stamp}.tar.gz"
    path = LOCAL_BAK / name
    members = []
    for rel in ("history/clean", "history/samples", "history/models", "history/grades",
                "history/full", "history/weather",
                "history/writer_log.csv", "history/watering_log.csv", "history/dht11_room2x2.csv",
                "decisions.csv", "decisions2x2.csv", "response_models.json",
                "tent2x2_config.json", "stage_state.json", "DEVLOG.md"):
        if (DIR / rel).exists():
            members.append(rel)
    # include latest ingest report if present
    cmd = [tar_bin(), "-czf", str(path), "-C", str(DIR)] + members
    tentlog = Path.home() / "tentlog"
    if tentlog.exists():
        cmd += ["-C", str(Path.home()), "tentlog"]
    run(cmd, timeout=600)
    return path


def prune_local():
    dailies = sorted(LOCAL_BAK.glob("tentai-????-??-??.tar.gz"))
    for p in dailies[:-DAILY_KEEP]:
        p.unlink()
        log(f"pruned local daily {p.name}")
    weeklies = sorted(LOCAL_BAK.glob("tentai-weekly-*.tar.gz"))
    for p in weeklies[:-WEEKLY_KEEP]:
        p.unlink()
        log(f"pruned local weekly {p.name}")


def prune_remote():
    # PowerShell on the Windows host
    ps = (
        f"$d='{REMOTE_ROOT}/backups/daily'; $w='{REMOTE_ROOT}/backups/weekly'; "
        f"Get-ChildItem $d -Filter 'tentai-*.tar.gz' -ErrorAction SilentlyContinue | "
        f"Sort-Object Name | Select-Object -SkipLast {DAILY_KEEP} | Remove-Item -Force; "
        f"Get-ChildItem $w -Filter 'tentai-weekly-*.tar.gz' -ErrorAction SilentlyContinue | "
        f"Sort-Object Name | Select-Object -SkipLast {WEEKLY_KEEP} | Remove-Item -Force; "
        "echo PRUNE_OK"
    )
    _remote(f"powershell.exe -NoProfile -Command \"{ps}\"")



def prune_backup_root(root=None):
    """Prune daily/weekly archives on a local backup root (Windows F: or a test dir)."""
    root = Path(root or backup_root())
    dailies = sorted((root / "backups" / "daily").glob("tentai-????-??-??.tar.gz"))
    for p in dailies[:-DAILY_KEEP]:
        p.unlink()
        log(f"pruned backup-root daily {p.name}")
    weeklies = sorted((root / "backups" / "weekly").glob("tentai-weekly-*.tar.gz"))
    for p in weeklies[:-WEEKLY_KEEP]:
        p.unlink()
        log(f"pruned backup-root weekly {p.name}")


def deliver_backup_local(arch, stamp, weekly=False):
    """Copy the archive to TENTAI_BACKUP_ROOT (default F:/TentAI) without SSH."""
    root = backup_root()
    (root / "data").mkdir(parents=True, exist_ok=True)
    (root / "backups" / "daily").mkdir(parents=True, exist_ok=True)
    (root / "backups" / "weekly").mkdir(parents=True, exist_ok=True)
    shutil.copy2(arch, root / "data" / "tentai-latest.tar.gz")
    shutil.copy2(arch, root / "backups" / "daily" / arch.name)
    log(f"local copy {arch.name} -> {root / 'data' / 'tentai-latest.tar.gz'}")
    if weekly:
        src = LOCAL_BAK / f"tentai-weekly-{stamp}.tar.gz"
        if src.exists():
            shutil.copy2(src, root / "backups" / "weekly" / src.name)
            log(f"local weekly copy -> {root / 'backups' / 'weekly' / src.name}")
    prune_backup_root(root)
    log(f"local backup OK -> {root}")
    return True, arch



LINUX_REMOTE = "mainuser@mainrig-ts.example.lan"
LINUX_ROOT = "TentAI-backups"


def deliver_backup_linux(arch, stamp, weekly):
    """Fallback when the main rig is booted into Ubuntu instead of Windows."""
    base = ["-i", str(SSH_KEY), "-o", f"UserKnownHostsFile={KNOWN}", "-o", "StrictHostKeyChecking=accept-new",
            "-o", "IdentitiesOnly=yes", "-o", "BatchMode=yes", "-o", "ConnectTimeout=20"]
    p = run(["ssh"] + base + [LINUX_REMOTE, f"mkdir -p {LINUX_ROOT}/daily {LINUX_ROOT}/weekly && echo LX_OK"], timeout=40, check=False)
    if "LX_OK" not in (p.stdout or ""):
        log("ubuntu fallback probe failed")
        return False
    r = run(["scp"] + base + [str(arch), f"{LINUX_REMOTE}:{LINUX_ROOT}/daily/{arch.name}"], timeout=1800, check=False)
    ok = r.returncode == 0
    if weekly and ok:
        w = LOCAL_BAK / f"tentai-weekly-{stamp}.tar.gz"
        ok = run(["scp"] + base + [str(w), f"{LINUX_REMOTE}:{LINUX_ROOT}/weekly/{w.name}"], timeout=1800, check=False).returncode == 0
    run(["ssh"] + base + [LINUX_REMOTE, f"cd {LINUX_ROOT}/daily && ls -1 tentai-*.tar.gz | head -n -{DAILY_KEEP} | xargs -r rm -f; "
         f"cd ../weekly && ls -1 tentai-weekly-*.tar.gz | head -n -{WEEKLY_KEEP} | xargs -r rm -f"], timeout=60, check=False)
    log("ubuntu fallback backup " + ("OK -> main rig ~/TentAI-backups" if ok else "FAILED"))
    return ok

def step_backup():
    now = datetime.now(TZ)
    stamp = now.strftime("%Y-%m-%d")
    weekly = now.weekday() == 6  # Sunday
    arch = make_archive(stamp, weekly=weekly)
    # also keep a weekly-named copy locally on Sundays
    if weekly:
        w = LOCAL_BAK / f"tentai-weekly-{stamp}.tar.gz"
        if not w.exists():
            shutil.copy2(arch, w)
    prune_local()
    if use_local_backup():
        return deliver_backup_local(arch, stamp, weekly)
    if not ssh_ok():
        ok_lx = deliver_backup_linux(arch, stamp, weekly)
        if not ok_lx:
            log(f"main PC unreachable (Windows and Ubuntu); kept local copy at {arch}")
        return ok_lx, arch
    # data tree (current clean + samples + models + key files)
    # tar is the durable daily; also refresh F:/TentAI/data with a latest copy of the same archive
    r1 = _scp(arch, f"{REMOTE_ROOT}/data/tentai-latest.tar.gz")
    r2 = _scp(arch, f"{REMOTE_ROOT}/backups/daily/{arch.name}")
    r3_ok = True
    if weekly:
        r3 = _scp(LOCAL_BAK / f"tentai-weekly-{stamp}.tar.gz",
                  f"{REMOTE_ROOT}/backups/weekly/tentai-weekly-{stamp}.tar.gz")
        r3_ok = r3.returncode == 0
    prune_remote()
    ok = r1.returncode == 0 and r2.returncode == 0 and r3_ok
    log("remote backup " + ("OK" if ok else "FAILED (local copy kept)"))
    return ok, arch


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--skip-fit", action="store_true")
    ap.add_argument("--backup-only", action="store_true")
    ap.add_argument("--skip-backup", action="store_true")
    ap.add_argument("--skip-tests", action="store_true")
    args = ap.parse_args(argv)
    t0 = time.time()
    log("nightly start")
    fitted = None
    try:
        if not args.backup_only:
            step_export()
            step_ingest()
            step_full()
            step_grade()
            if not args.skip_fit:
                fitted = step_fit()
            if not args.skip_tests:
                try:
                    step_tests()
                except Exception:
                    if fitted and fitted[0]:
                        rollback_model("tests failed after model install")
                    raise
        if not args.skip_backup:
            step_backup()
    except Exception as e:
        log(f"NIGHTLY FAILED: {e}")
        return 1
    log(f"nightly done in {int(time.time()-t0)}s")
    return 0


if __name__ == "__main__":
    sys.exit(main())
