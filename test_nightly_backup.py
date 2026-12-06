#!/usr/bin/env python3
"""Tests for the Windows local-backup branch of tools/nightly.py. No SSH, no HA."""
from __future__ import annotations

import os
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT / "tools"))
sys.path.insert(0, str(ROOT))
import nightly as N

fails = 0


def check(name, cond, detail=""):
    global fails
    print(("OK  " if cond else "FAIL"), name, detail)
    fails += not cond


# isolation
old_env = {k: os.environ.get(k) for k in ("TENTAI_BACKUP_LOCAL", "TENTAI_BACKUP_ROOT")}

def restore():
    for k, v in old_env.items():
        if v is None:
            os.environ.pop(k, None)
        else:
            os.environ[k] = v

os.environ["TENTAI_BACKUP_LOCAL"] = "1"
check("env 1 forces local", N.use_local_backup() is True)
os.environ["TENTAI_BACKUP_LOCAL"] = "0"
check("env 0 forces remote/ssh path", N.use_local_backup() is False)
os.environ.pop("TENTAI_BACKUP_LOCAL", None)
check("default on this OS", N.use_local_backup() is (os.name == "nt"), f"os.name={os.name}")

# Build a tiny tree and run step_backup locally into a temp root
td = Path(tempfile.mkdtemp(prefix="tentai_bak_test_"))
app = td / "app"
bakroot = td / "TentAI"
for rel in ("history/clean", "history/samples", "history/models", "history/grades"):
    (app / rel).mkdir(parents=True)
(app / "history" / "clean" / "x.csv").write_text("a,b\n1,2\n", encoding="utf-8")
(app / "decisions.csv").write_text("ts\n", encoding="utf-8")
(app / "decisions2x2.csv").write_text("ts\n", encoding="utf-8")
(app / "response_models.json").write_text("{}", encoding="utf-8")
(app / "tent2x2_config.json").write_text("{}", encoding="utf-8")
(app / "stage_state.json").write_text("{}", encoding="utf-8")

# Monkeypatch module paths
N.DIR = app
N.HIST = app / "history"
N.CLEAN = N.HIST / "clean"
N.SAMPLES = N.HIST / "samples"
N.LOCAL_BAK = N.HIST / "backups"
N.MODELS = N.HIST / "models"
N.LIVE_MODEL = app / "response_models.json"

called = {"ssh": 0, "scp": 0}

def boom_ssh(*a, **k):
    called["ssh"] += 1
    raise AssertionError("ssh_ok should not be called for local backup")

def boom_scp(*a, **k):
    called["scp"] += 1
    raise AssertionError("scp should not be called for local backup")

N.ssh_ok = boom_ssh
N._scp = boom_scp

os.environ["TENTAI_BACKUP_LOCAL"] = "1"
os.environ["TENTAI_BACKUP_ROOT"] = str(bakroot)

# Force weekly=False by wrapping step_backup's weekday? We'll call the pieces.
# Stamp with a fake date through delivering after make_archive.
stamp = "2026-11-29"
arch = N.make_archive(stamp, weekly=False)
check("archive created", arch.exists() and arch.stat().st_size > 0, arch)
ok, path = N.deliver_backup_local(arch, stamp, weekly=False)
check("deliver_backup_local ok", ok is True)
latest = bakroot / "data" / "tentai-latest.tar.gz"
daily = bakroot / "backups" / "daily" / arch.name
check("latest copy exists", latest.exists() and latest.stat().st_size == arch.stat().st_size)
check("daily copy exists", daily.exists())
check("ssh was not used", called["ssh"] == 0 and called["scp"] == 0)
# weekly flag
(N.LOCAL_BAK / f"tentai-weekly-{stamp}.tar.gz").write_bytes(arch.read_bytes())
ok, _ = N.deliver_backup_local(arch, stamp, weekly=True)
check("weekly copy delivered", (bakroot / "backups" / "weekly" / f"tentai-weekly-{stamp}.tar.gz").exists())

# prune keeps last DAILY_KEEP
for i in range(1, 17):
    p = bakroot / "backups" / "daily" / f"tentai-2026-11-{i:02d}.tar.gz"
    p.write_bytes(b"x" * 10)
N.prune_backup_root(bakroot)
left = sorted(p.name for p in (bakroot / "backups" / "daily").glob("tentai-????-??-??.tar.gz"))
check("prune keeps 14 dailies", len(left) == 14, left)

# step_backup end-to-end with weekly forced off: patch datetime? Just call step_backup
# Today is Sunday so step_backup may also write weekly. That's fine.
os.environ["TENTAI_BACKUP_LOCAL"] = "1"
try:
    ok, arch2 = N.step_backup()
    check("step_backup local ok", ok is True and arch2.exists(), arch2)
    check("step_backup refreshed latest", (bakroot / "data" / "tentai-latest.tar.gz").exists())
    check("step_backup still no ssh", called["ssh"] == 0 and called["scp"] == 0)
except Exception as e:
    check("step_backup local ok", False, f"{type(e).__name__}: {e}")

restore()
print("ALL PASS" if fails == 0 else f"{fails} FAILED")
raise SystemExit(1 if fails else 0)
