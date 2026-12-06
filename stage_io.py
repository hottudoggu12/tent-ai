#!/usr/bin/env python3
"""Stage state machine I/O: ~/tentai/stage_state.json and HA sensors.

Never auto-changes stage or lights. The 2x2 is a permanent veg/mother/starting
tent: no flip, flower, or harvest proposals. 4x4 proposals go to Owner's
phone as an approve/not-yet push. See STAGES_API.md.
"""
from __future__ import annotations

import json
import os
import tempfile
from datetime import date, datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import stages

TZ = ZoneInfo("America/New_York")
DIR = Path.home() / "tentai"
STATE_FILE = DIR / "stage_state.json"
SCHEMA = "tentai.stage_state.v1"
NOTIFY = "mobile_app_phone"

# Typical lengths for planning and 4x4 suggestions only.
PLAN = {
    "seedling": {"days": 14, "next": "veg", "suggest_after": 10},
    "veg": {"days": None, "next": "transition", "suggest_after": None},  # open; 4x4 may suggest a flip, 2x2 never
    "transition": {"days": 7, "next": "flower_1_4", "suggest_after": 5},
    "flower_1_4": {"days": 28, "next": "flower_5_7", "suggest_after": 26},
    "flower_5_7": {"days": 21, "next": "ripen", "suggest_after": 19},
    "ripen": {"days": 10, "next": "flush", "suggest_after": 7},
    "flush": {"days": 7, "next": None, "suggest_after": None},
    "current": {"days": None, "next": None, "suggest_after": None},
}

# 2x2 may not be placed in these stages. Seedling is allowed as a start, but
# there is still no automatic proposal off of it.
FLOWER_OR_HARVEST = {"transition", "flower_1_4", "flower_5_7", "ripen", "flush",
                     "flower", "flip", "stretch", "midflower", "late_flower",
                     "fade", "dark"}

# Inferred 4x4 12/12 flip from cloud history (port 1 on 17:00-05:00 from this day).
INFERRED_4X4_FLOWER_START = date(2026, 11, 10)


def now_et():
    return datetime.now(TZ)


def today_et(now=None):
    return (now or now_et()).astimezone(TZ).date()


def load():
    if not STATE_FILE.exists():
        return empty_state()
    try:
        data = json.loads(STATE_FILE.read_text())
    except Exception:
        return empty_state()
    if not isinstance(data, dict) or "tents" not in data:
        return empty_state()
    return data


def empty_state():
    return {"schema": SCHEMA, "updated_at": now_et().isoformat(timespec="seconds"), "tents": {}}


def atomic_write(path: Path, text: str):
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=str(path.parent), prefix=".stage_state.", suffix=".tmp")
    try:
        with os.fdopen(fd, "w") as f:
            f.write(text)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)
    except Exception:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def save(state):
    state["schema"] = SCHEMA
    state["updated_at"] = now_et().isoformat(timespec="seconds")
    atomic_write(STATE_FILE, json.dumps(state, indent=2) + "\n")
    return state


def _label(stage, tent=None):
    if tent == "2x2" and stage in ("veg", "current"):
        return "Veg / mother (permanent)"
    if stage == "current":
        return "Current (saved bands)"
    try:
        return stages.profile(stage)["label"]
    except Exception:
        return stage


def _climate_blob(tent, stage, cfg=None):
    cfg = cfg or {}
    if tent == "2x2":
        # Always the tuned 2x2 bands while this is a mother/veg tent.
        td = tuple(cfg.get("temp_day") or (75, 80))
        tn = tuple(cfg.get("temp_night") or (70, 74))
        rh = tuple(cfg.get("rh") or (60, 70))
        vpd = tuple(cfg.get("vpd") or (0.8, 1.1))
        cap = float(cfg.get("down_rh_cap") or 73)
        return {"temp_day": list(td), "temp_night": list(tn), "rh": list(rh), "vpd": list(vpd), "rh_cap": cap}
    # 4x4: applied climate, including no_dehum
    try:
        cl = stages.climate_for("4x4", "flower_1_4" if stage == "current" else stage)
        cl = stages.apply_no_dehum(cl, bool(cfg.get("no_dehum", False)))
        return {
            "temp_day": list(cl["temp_day"]), "temp_night": list(cl["temp_night"]),
            "rh": list(cl["rh"]), "vpd": list(cl["vpd"]),
            "rh_cap": float(cl.get("rh_cap") or stages.down_rh_cap(cl["rh"][1])),
        }
    except Exception:
        return None


def _plan_for(tent, stage):
    if tent == "2x2":
        return {"days": None, "next": None, "suggest_after": None}
    return PLAN.get(stage) or {"days": None, "next": None, "suggest_after": None}


def days_in_stage(started_on, now=None):
    if not started_on:
        return None
    if isinstance(started_on, str):
        started = date.fromisoformat(started_on[:10])
    else:
        started = started_on
    return (today_et(now) - started).days


def tent_object(tent, stage, started_on=None, started_on_source=None, proposal=None, cfg=None, now=None):
    if tent == "2x2":
        stage = "veg"
        proposal = None
        started_on_source = started_on_source or ("user" if started_on else "unknown")
    plan = _plan_for(tent, stage)
    return {
        "id": tent,
        "stage": stage,
        "label": _label(stage, tent),
        "started_on": started_on,
        "started_on_source": started_on_source,
        "days_in_stage": days_in_stage(started_on, now),
        "planned_days": plan["days"],
        "next_stage": plan["next"],
        "permanent_veg": tent == "2x2",
        "climate": _climate_blob(tent, stage, cfg),
        "photoperiod_note": (
            "18/6 (05:00-23:00). This tent stays veg; stage and lights are never flipped from this machine."
            if tent == "2x2"
            else "12/12 (17:00-05:00) in flower. Photoperiod is documented only; port 1 is never written."
        ),
        "proposal": proposal,
    }


def bootstrap(cfg4=None, cfg2=None, now=None):
    """Create or refresh both tents. Does not invent a 2x2 start date."""
    state = load()
    tents = state.setdefault("tents", {})
    now = now or now_et()
    # 4x4
    existing = tents.get("4x4") or {}
    stage = (cfg4 or {}).get("stage") or existing.get("stage") or "flower_1_4"
    stage = stages.normalize(stage) or "flower_1_4"
    started = existing.get("started_on")
    source = existing.get("started_on_source")
    if not started and stage in ("flower_1_4", "flower", "transition"):
        started = INFERRED_4X4_FLOWER_START.isoformat()
        source = "inferred_from_photoperiod"
    tents["4x4"] = tent_object("4x4", stage, started, source, existing.get("proposal"), cfg4, now)
    # 2x2 is always veg; keep a user start date if one was already stored, else leave unknown
    existing2 = tents.get("2x2") or {}
    tents["2x2"] = tent_object(
        "2x2", "veg",
        existing2.get("started_on"),
        existing2.get("started_on_source") or ("user" if existing2.get("started_on") else "unknown"),
        None, cfg2, now,
    )
    return save(state)


def blocked_2x2_stage(name):
    key = stages.normalize(name) if name else None
    if key is None:
        return "unknown stage"
    if key in FLOWER_OR_HARVEST or key in ("transition",):
        return "the 2x2 is a permanent veg / mother / starting tent; flower, flip, and harvest stages are not used there"
    return None


def set_stage(tent, stage, started_on=None, source="user", cfg=None, now=None):
    """Apply a Owner-approved stage or start-date change. Returns the tent object."""
    tent = "2x2" if str(tent).lower() in ("2x2", "tent2x2", "c69") else "4x4"
    now = now or now_et()
    state = load()
    tents = state.setdefault("tents", {})
    cur = tents.get(tent) or {}
    if tent == "2x2":
        err = blocked_2x2_stage(stage or "veg")
        if err:
            raise ValueError(err)
        stage = "veg"
        obj = tent_object("2x2", "veg", started_on if started_on is not None else cur.get("started_on"),
                          source if started_on is not None else (cur.get("started_on_source") or "unknown"),
                          None, cfg, now)
        tents["2x2"] = obj
        save(state)
        return obj
    key = stages.normalize(stage) or cur.get("stage") or "flower_1_4"
    start = started_on
    src = source
    if start is None:
        if key == cur.get("stage") and cur.get("started_on"):
            start, src = cur["started_on"], cur.get("started_on_source") or "user"
        else:
            start, src = today_et(now).isoformat(), "user"
    if isinstance(start, date) and not isinstance(start, datetime):
        start = start.isoformat()
    tents[tent] = tent_object(tent, key, start, src, None, cfg, now)
    save(state)
    return tents[tent]


def set_started_on(tent, started_on, source="user", cfg=None, now=None):
    tent = "2x2" if str(tent).lower() in ("2x2", "tent2x2", "c69") else "4x4"
    state = load()
    cur = (state.get("tents") or {}).get(tent) or {}
    stage = "veg" if tent == "2x2" else (cur.get("stage") or "flower_1_4")
    if isinstance(started_on, date) and not isinstance(started_on, datetime):
        started_on = started_on.isoformat()
    return set_stage(tent, stage, started_on, source, cfg, now)


def maybe_propose(tent, now=None, notify=None, cfg=None):
    """Open a pending 4x4 proposal and push if it is time. Never proposes for the 2x2."""
    tent = "4x4" if tent != "2x2" else "2x2"
    if tent == "2x2":
        return None
    now = now or now_et()
    state = load()
    t = (state.get("tents") or {}).get("4x4")
    if not t:
        return None
    plan = _plan_for("4x4", t["stage"])
    nxt, after = plan.get("next"), plan.get("suggest_after")
    if not nxt or after is None or t.get("days_in_stage") is None:
        return None
    if t["days_in_stage"] < after:
        return None
    prop = t.get("proposal") or {}
    today = today_et(now).isoformat()
    if prop.get("status") == "pending":
        return prop
    if prop.get("status") in ("rejected", "snoozed") and prop.get("suggested_on") == today:
        return prop  # already answered today
    reason = (
        f"The 4x4 has been in {t['label']} for {t['days_in_stage']} days "
        f"(typical {plan['days']} days). Suggested next stage is {_label(nxt)}. "
        "This only changes climate targets. Lights will not be changed."
    )
    prop = {
        "to": nxt,
        "reason": reason,
        "suggested_on": today,
        "status": "pending",
        "decided_at": None,
        "notify_tag": "tentai_stage_4x4",
    }
    t["proposal"] = prop
    state["tents"]["4x4"] = t
    save(state)
    if notify:
        try:
            notify(
                "Tent stage",
                reason + " Approve the stage change?",
                {
                    "tag": "tentai_stage_4x4",
                    "actions": [
                        {"action": "TENTAI_STAGEOK_4x4", "title": "Approve stage"},
                        {"action": "TENTAI_STAGENO_4x4", "title": "Not yet"},
                    ],
                },
            )
        except Exception:
            pass
    return prop


def apply_proposal(tent, approved, cfg=None, now=None):
    """Owner answered a 4x4 proposal. The 2x2 has no proposals."""
    tent = "4x4" if tent != "2x2" else "2x2"
    if tent == "2x2":
        return None
    now = now or now_et()
    state = load()
    t = (state.get("tents") or {}).get("4x4") or {}
    prop = t.get("proposal") or {}
    if prop.get("status") != "pending":
        return t
    if approved:
        nxt = prop.get("to")
        if not nxt:
            return t
        return set_stage("4x4", nxt, today_et(now).isoformat(), "user", cfg, now)
    prop["status"] = "rejected"
    prop["decided_at"] = now.isoformat(timespec="seconds")
    t["proposal"] = prop
    state["tents"]["4x4"] = t
    save(state)
    return t


def publish_sensors(state, ha_post):
    """POST /api/states/sensor.tent_*_stage and days. Never prints the token."""
    if not ha_post:
        return
    for tent, t in (state.get("tents") or {}).items():
        prop = t.get("proposal") or {}
        attrs = {
            "friendly_name": f"{tent} grow stage",
            "label": t.get("label"),
            "started_on": t.get("started_on"),
            "started_on_source": t.get("started_on_source"),
            "days_in_stage": t.get("days_in_stage"),
            "planned_days": t.get("planned_days"),
            "next_stage": t.get("next_stage"),
            "permanent_veg": bool(t.get("permanent_veg")),
            "proposal_status": prop.get("status"),
            "proposal_to": prop.get("to"),
            "icon": "mdi:sprout",
        }
        ha_post(f"/api/states/sensor.tent_{tent}_stage", {"state": t.get("stage") or "unknown", "attributes": attrs})
        days = t.get("days_in_stage")
        ha_post(
            f"/api/states/sensor.tent_{tent}_days_in_stage",
            {
                "state": days if days is not None else "unknown",
                "attributes": {
                    "friendly_name": f"{tent} days in stage",
                    "started_on": t.get("started_on"),
                    "unit_of_measurement": "d",
                    "icon": "mdi:calendar",
                },
            },
        )


def tick(tent, cfg=None, now=None, ha_post=None, notify=None):
    """Refresh JSON + sensors. Maybe propose a 4x4 transition. Safe to call every cycle."""
    now = now or now_et()
    state = load()
    if "4x4" not in (state.get("tents") or {}) or "2x2" not in (state.get("tents") or {}):
        cfg4 = cfg if tent == "4x4" else None
        cfg2 = cfg if tent == "2x2" else None
        state = bootstrap(cfg4, cfg2, now)
    # refresh days / climate on the called tent
    tents = state["tents"]
    cur = tents.get(tent)
    if cur:
        if tent == "2x2":
            tents["2x2"] = tent_object("2x2", "veg", cur.get("started_on"), cur.get("started_on_source"), None, cfg, now)
        else:
            tents["4x4"] = tent_object(
                "4x4", cur.get("stage") or "flower_1_4",
                cur.get("started_on"), cur.get("started_on_source"),
                cur.get("proposal"), cfg, now,
            )
        state = save(state)
    if tent == "4x4":
        maybe_propose("4x4", now, notify, cfg)
        state = load()
    try:
        publish_sensors(state, ha_post)
    except Exception:
        pass
    return state
