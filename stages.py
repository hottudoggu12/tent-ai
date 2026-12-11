#!/usr/bin/env python3
"""Grow-stage climate profiles for the 4x4 and 2x2 tent AIs (Phase 1).

Stage only selects temperature / RH / VPD targets. Photoperiod and lights are
not changed here (port 1 stays read-only until Owner explicitly allows it).
Default 4x4 stage is flower_1_4 (76-80 / 70-72 / 50-60 / 1.0-1.4). Early-flower
RH was relaxed to 50-60 (emergency cap 65) while the dehumidifier is out.
See STAGE_TARGETS.md for book and online citations. Default 2x2 stage is "current", which keeps the
already-tuned bands in tent2x2_config.json until a named stage is chosen.
"""
from __future__ import annotations

import os

# Roadmap starting defaults. flower_1_4 night is 70-72 (the live 4x4 band),
# not 68-72 from the table, so enabling the default stage does not retune
# an already-running tent.
PROFILES = {
    "seedling": {
        "label": "Seedling / clone",
        "temp_day": (75, 78),
        "temp_night": (72, 75),
        "rh": (65, 75),
        "vpd": (0.4, 0.8),
    },
    "veg": {
        "label": "Veg",
        "temp_day": (76, 80),
        "temp_night": (70, 74),
        "rh": (55, 65),
        "vpd": (0.8, 1.2),
    },
    "transition": {
        "label": "Transition",
        "temp_day": (76, 80),
        "temp_night": (70, 72),
        "rh": (50, 60),
        "vpd": (1.0, 1.3),
    },
    "flower_1_4": {
        "label": "Flower weeks 1-4",
        "temp_day": (76, 80),
        "temp_night": (70, 72),
        "rh": (55, 65),  # 2026-12-04 20:50 Owner: hold VPD ~1.2 lights-on (was rh 45-55)
        "vpd": (1.1, 1.3),  # 2026-12-04 20:50 Owner: target VPD 1.2 lights-on (was 1.1-1.5)  # 2026-12-04 19:20 Owner: flower VPD cap 1.5 (was 1.7)
        "rh_cap": 65.0,  # 2026-12-03 cap back to 65: cap 60 forced night venting that beat the heater (68F); 2026-12-02 Owner: aim 50% RH in early flower (was 50-60, VPD 1.0-1.4, cap 65)
    },
    "flower_5_7": {
        "label": "Flower weeks 5-7",
        "temp_day": (74, 78),
        "temp_night": (66, 70),  # unchanged; Dec 8 heater target should move to ~68F (whole C steps) by hand
        "rh": (52, 56),  # 2026-12-06: Owner chose 52-56 on Dec 5 (was 45-50)
        "vpd": (1.3, 1.4),  # 2026-12-06: Owner chose 1.3-1.4 on Dec 5 (was 1.3-1.5). Still under the 2026-12-04 flower VPD ceiling of 1.5 (that ceiling was itself cut from 1.7).
    },
    "ripen": {
        "label": "Ripen / fade",
        "temp_day": (72, 76),
        "temp_night": (64, 68),
        "rh": (45, 50),
        "vpd": (1.3, 1.5),
    },
    "flush": {
        "label": "Flush / dark (optional)",
        "temp_day": (72, 76),
        "temp_night": (64, 68),
        "rh": (45, 50),
        "vpd": (1.2, 1.4),
    },
}

ALIASES = {
    "seed": "seedling",
    "clone": "seedling",
    "seedling_clone": "seedling",
    "vegging": "veg",
    "flip": "transition",
    "stretch": "transition",
    "flower": "flower_1_4",
    "flower1": "flower_1_4",
    "flower1-4": "flower_1_4",
    "flower_weeks_1_4": "flower_1_4",
    "midflower": "flower_1_4",
    "flower5": "flower_5_7",
    "flower5-7": "flower_5_7",
    "late_flower": "flower_5_7",
    "fade": "ripen",
    "ripen_fade": "ripen",
    "dark": "flush",
    "current": "current",
}

TENTS = ("4x4", "2x2")
DEFAULT_STAGE = {"4x4": "flower_1_4", "2x2": "current"}
HA_ENTITIES = {
    "4x4": "input_select.tent_4x4_grow_stage",
    "2x2": "input_select.tent_2x2_grow_stage",
}
# Measured 15-30 min exhaust response from the 4x4 cloud log. One notch,
# then wait this long before another exhaust step so the trend can show.
SETTLE_MIN = 20
TREND_WINDOW_MIN = 30
TREND_AHEAD_MIN = 20
HEATER_HIGH = 6
EXHAUST_HIGH = 6
OVERVENT_TEMP = 70.0


def normalize(name: str | None) -> str | None:
    if name is None:
        return None
    key = str(name).strip().lower().replace(" ", "_").replace("/", "_").replace("-", "_")
    if key in PROFILES or key == "current":
        return key
    return ALIASES.get(key)


def names() -> list[str]:
    return ["current"] + list(PROFILES)


def profile(name: str) -> dict:
    key = normalize(name)
    if key is None or key == "current":
        raise KeyError(name)
    p = dict(PROFILES[key])
    p["name"] = key
    return p



# Early flower / transition only. Later flower stays strict because dense
# buds mold more easily (Botrytis). Used when the 4x4 dehumidifier is out.
EARLY_FLOWER_STAGES = ("transition", "flower_1_4")
NO_DEHUM_RH_HIGH = 60.0
NO_DEHUM_RH_CAP = 65.0


def apply_no_dehum(climate: dict, enabled: bool = False) -> dict:
    """Relax early-flower RH high/cap while the dehumidifier is out.

    60-62% RH is not treated as an emergency. Later flower (flower_5_7,
    ripen, flush) is unchanged. A fan at 0 still vents if RH exceeds the
    (possibly raised) cap.
    """
    out = dict(climate)
    lo, hi = tuple(out["rh"])
    name = out.get("name")
    if enabled and name in EARLY_FLOWER_STAGES:
        out["rh"] = (lo, max(float(hi), NO_DEHUM_RH_HIGH))
        out["rh_cap"] = float(NO_DEHUM_RH_CAP)
        out["no_dehum"] = True
        return out
    cap = out.get("rh_cap")
    out["rh_cap"] = float(cap) if cap is not None else down_rh_cap(hi)
    out["no_dehum"] = False
    return out


def down_rh_cap(rh_high: float, extra: float = 3.0) -> float:
    """Do not lower exhaust once RH is already this far above the stage cap."""
    return float(rh_high) + extra


def watch_cold(night_floor: float, hard: float = 70.0) -> float:
    """Urgent cold line. Stays at 70 F unless the stage night floor is below 70."""
    return min(float(hard), float(night_floor))


def resolve_name(tent: str, cli: str | None = None, cfg_stage: str | None = None,
                 ha_states: dict | None = None) -> str:
    """Priority: CLI/env, then HA input_select if present, then config, then default."""
    tent = "2x2" if str(tent).lower() in ("2x2", "tent2x2", "c69") else "4x4"
    env_key = "TENTAI_STAGE_2X2" if tent == "2x2" else "TENTAI_STAGE_4X4"
    for raw in (cli, os.environ.get("TENTAI_STAGE"), os.environ.get(env_key)):
        key = normalize(raw)
        if key:
            return key
    if ha_states:
        ent = HA_ENTITIES[tent]
        st = ha_states.get(ent) or {}
        key = normalize(st.get("state"))
        if key:
            return key
    key = normalize(cfg_stage)
    if key:
        return key
    return DEFAULT_STAGE[tent]


def climate_for(tent: str, stage: str, current: dict | None = None) -> dict:
    """Return temp_day/temp_night/rh/vpd tuples. 'current' uses the tent's saved bands."""
    if stage == "current":
        if not current:
            raise ValueError("current stage needs saved climate bands")
        return {
            "name": "current",
            "label": "Current (saved bands)",
            "temp_day": tuple(current["temp_day"]),
            "temp_night": tuple(current["temp_night"]),
            "rh": tuple(current["rh"]),
            "vpd": tuple(current["vpd"]),
        }
    p = profile(stage)
    if "rh_cap" not in p:
        p["rh_cap"] = down_rh_cap(p["rh"][1])
    return p


def over_venting(lights_on: bool, temp_f, heater: dict | None, exhaust=None) -> bool:
    """Night + heater high + temp under 70 F. Exhaust level is not required to detect the condition."""
    if lights_on:
        return False
    if temp_f is None or temp_f >= OVERVENT_TEMP:
        return False
    heater = heater or {}
    power = heater.get("power")
    if power is not None:
        return power >= HEATER_HIGH
    return bool(heater.get("on"))


def exhaust_is_high(level) -> bool:
    return level is not None and level >= EXHAUST_HIGH


# ---- 2026-12-08 temporary treatment override (spider mites, 4x4). Config only: tentai_config.json["treatment_override"].
# It never edits stage_state.json or the stage; every reader that wants the EFFECTIVE targets calls effective_climate().
# After "expires" (ET) the override is ignored on the very next read, so targets fall back to the stage profile.
def _parse_ts(v):
    from datetime import datetime
    from zoneinfo import ZoneInfo
    if not v:
        return None
    d = datetime.fromisoformat(str(v))
    return d if d.tzinfo else d.replace(tzinfo=ZoneInfo("America/New_York"))


OVERRIDES_ENABLED = True   # tests that pin stage bands set this False so the live override cannot leak into them


def treatment_override(tent, cfg, now=None):
    """The active override dict for this tent, or None (disabled, wrong tent, not started, expired, malformed)."""
    from datetime import datetime
    from zoneinfo import ZoneInfo
    if not OVERRIDES_ENABLED:
        return None
    try:
        ov = (cfg or {}).get("treatment_override")
        if not isinstance(ov, dict) or not ov.get("enabled") or ov.get("tent", "4x4") != tent:
            return None
        now = now or datetime.now(ZoneInfo("America/New_York"))
        if now.tzinfo is None:
            now = now.replace(tzinfo=ZoneInfo("America/New_York"))
        exp = _parse_ts(ov.get("expires"))
        if exp is None or now >= exp:
            return None
        st = _parse_ts(ov.get("start"))
        if st is not None and now < st:
            return None
        for k in ("temp_day", "temp_night", "rh"):
            b = ov.get(k)
            if not (isinstance(b, (list, tuple)) and len(b) == 2 and float(b[0]) < float(b[1])):
                return None
        return ov
    except Exception:
        return None


def effective_climate(tent, climate, cfg, now=None):
    """(climate', override or None). Applies the override on top of a stage climate dict (tuples or lists).
    Adds vpd_day / vpd_night when the override has them; 'vpd' becomes their union so single-band readers stay valid."""
    ov = treatment_override(tent, cfg, now)
    if ov is None:
        return climate, None
    out = dict(climate)
    mk = tuple if isinstance(climate.get("temp_day"), tuple) else list
    for k in ("temp_day", "temp_night", "rh"):
        out[k] = mk(ov[k])
    vd, vn = ov.get("vpd_day"), ov.get("vpd_night")
    if vd and vn:
        out["vpd_day"], out["vpd_night"] = mk(vd), mk(vn)
        out["vpd"] = mk((min(vd[0], vn[0]), max(vd[1], vn[1])))
    elif ov.get("vpd"):
        out["vpd"] = mk(ov["vpd"])
    if ov.get("rh_cap") is not None:
        out["rh_cap"] = float(ov["rh_cap"])
    out["treatment_override"] = ov.get("name") or "treatment override"
    out["treatment_override_expires"] = ov.get("expires")
    return out, ov
