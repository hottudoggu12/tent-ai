#!/usr/bin/env python3
"""acloud: minimal stdlib AC Infinity cloud helper for the 4x4 loop (port 2 only).
Mirrors the HA ac_infinity integration 3.0.2 AI-controller path (vendored key lists in tentstepin-src/vendor):
read port settings with getdevModeSettingList; write with PUT /api/dev/modeAndSetting carrying every
ModeAndSettingKeys value (existing values round-tripped, only the requested keys changed).
CLI:  acloud.py get PORT                -> JSON settings subset
      acloud.py set-low PORT LEVEL      -> loop lever in Auto mode: offSpead only (1..onSpead), port 2 only
Login: ~/.config/tentai/acinfinity.json (600). Never printed."""
import json, os, sys, urllib.parse, urllib.request
from pathlib import Path
sys.path.insert(0, str(Path.home() / "tentai/tentstepin-src/vendor"))
from custom_components.ac_infinity.const import ModeAndSettingKeys, HOST  # noqa: E402

CRED = Path.home() / ".config/tentai/acinfinity.json"
CTRL_TYPE = 20
KEYS = [getattr(ModeAndSettingKeys, a) for a in dir(ModeAndSettingKeys) if not a.startswith("_")]
SUBSET = ("atType", "onSelfSpead", "onSpead", "offSpead", "settingMode", "activeHt", "devHt", "devHtf", "activeLt",
          "activeHh", "devHh", "activeLh", "targetTSwitch", "targetHumiSwitch")
ID_STR = {1: "[16,17]", 2: "[16,18]", 3: "[112,16,19,32,98,99]", 4: "[16,20,21]", 5: "[16,20,21]", 6: "[16,22,23,40]",
          7: "[16,22,23,40]", 8: "[16,81,32,98,99]"}


class CloudError(Exception):
    pass


def _req(method, path, data=None, token=None, minver=False, timeout=15):
    h = {"User-Agent": "okhttp/4.12.0"}
    if token:
        h["token"] = token
    if minver:
        h["minversion"] = "3.5"
    body = urllib.parse.urlencode(data).encode() if data is not None else None
    if body is not None:
        h["Content-Type"] = "application/x-www-form-urlencoded"
    r = urllib.request.Request(HOST + path, data=body, headers=h, method=method)
    with urllib.request.urlopen(r, timeout=timeout) as resp:
        j = json.loads(resp.read())
    if j.get("code") != 200:
        raise CloudError(f"{path.split('?')[0]} code {j.get('code')}")
    return j


class Cloud:
    def __init__(self):
        c = json.loads(CRED.read_text())
        j = _req("POST", "/api/user/appUserLogin", {"appEmail": c["email"], "appPasswordl": c["password"][:25]})
        self.token = j["data"]["appId"]
        ctrls = _req("POST", "/api/user/devInfoListAll", {"userId": self.token}, token=self.token)["data"]
        d = next((x for x in ctrls if x.get("devType") == CTRL_TYPE), None)
        if d is None:
            raise CloudError("4x4 AI+ controller not found")
        self.dev_id = d["devId"]

    def settings(self, port):
        return _req("POST", "/api/dev/getdevModeSettingList", {"devId": self.dev_id, "port": port}, token=self.token)["data"]

    def update(self, port, new_values, id_str=None):
        """Exactly the integration's update_ai_device_control_and_settings(). id_str: optional explicit modeAndSettingIdStr
        (2026-12-08 dimfix: Schedule mode only applies the level when the ON-level id 18 is added to [16,22,23,40])."""
        existing = _req("POST", "/api/dev/getdevModeSettingList", {"devId": self.dev_id, "port": port}, token=self.token, minver=True)["data"]
        flat = dict(existing.get("devSetting") or {})
        flat.update(existing)
        upd = {}
        for k in KEYS:
            v = new_values.get(k, flat.get(k, 0))
            if v is None:
                upd[k] = 0
            elif isinstance(v, (dict, list)):
                upd[k] = json.dumps(v)
            elif isinstance(v, bool):
                upd[k] = str(v).lower()
            else:
                upd[k] = v
        upd["modeAndSettingIdStr"] = id_str or ID_STR.get(upd["atType"], "[16,97,32,98,99]")
        _req("PUT", "/api/dev/modeAndSetting?" + urllib.parse.urlencode(upd), token=self.token, minver=True)


def subset(s):
    return {k: s.get(k) for k in SUBSET}


def set_low(port, level):
    """Loop lever with port 2 in controller Auto: the Auto LOW level only. Never mode/triggers/other ports."""
    if port != 2:
        raise CloudError("only port 2")
    c = Cloud()
    s = c.settings(port)
    if s.get("atType") != 3:
        raise CloudError(f"port {port} not in Auto (atType {s.get('atType')})")
    hi = int(s.get("onSpead") or 0)
    if not isinstance(level, int) or not (1 <= level <= hi):
        raise CloudError(f"low level {level} outside 1..{hi}")
    if s.get("offSpead") == level:
        return {"ok": True, "note": "no change", "after": subset(s)}
    c.update(port, {"offSpead": level})
    import time; time.sleep(2)
    a = c.settings(port)
    ok = a.get("offSpead") == level and a.get("atType") == 3 and a.get("onSpead") == hi and a.get("devHtf") == s.get("devHtf") and a.get("devHh") == s.get("devHh")
    return {"ok": ok, "note": "written, readback " + ("ok" if ok else "MISMATCH"), "after": subset(a)}


SCHED_LEVEL_ID_STR = "[16,22,23,40,18]"   # schedule ids (mode, start, end, 40) + ON-level id 18
MIN_LIGHT = 5   # absolute safety floor for the 4x4 light level (of 10); the loop's own floor is 80% of the starting level


def set_light(level, floor=None):
    """2026-12-08 mite treatment: port 1 (grow light) in Schedule mode only: the schedule ON level (onSpead) and nothing else.
    Never mode, schedule times, triggers or other ports. Returns 'before' so the caller can remember the baseline."""
    c = Cloud()
    s = c.settings(1)
    if s.get("atType") != 7:
        raise CloudError(f"port 1 not in Schedule (atType {s.get('atType')})")
    before = int(s.get("onSpead") or 0)
    lo = MIN_LIGHT if floor is None else max(1, min(int(floor), MIN_LIGHT))   # 2026-12-09 work mode may go to a lower floor (never under 1)
    if not isinstance(level, int) or not (lo <= level <= 10):
        raise CloudError(f"light level {level} outside {lo}..10")
    if before == level:
        return {"ok": True, "note": "no change", "before": before, "after": subset(s)}
    # 2026-12-08 18:51 dimfix: with the plain Schedule idStr [16,22,23,40] the level change was silently ignored (onSpead and speak
    # stayed 10). Adding the ON-mode level id 18 -> "[16,22,23,40,18]" made onSpead 10 -> 9 stick and the light follow (speak 9).
    c.update(1, {"onSpead": level}, id_str=SCHED_LEVEL_ID_STR)
    import time; time.sleep(2)
    a = c.settings(1)
    ok = (a.get("onSpead") == level and a.get("speak") == level and a.get("atType") == 7
          and a.get("onSelfSpead") == s.get("onSelfSpead")
          and a.get("schedStartTime") == s.get("schedStartTime") and a.get("schedEndtTime") == s.get("schedEndtTime")
          and a.get("devHtf") == s.get("devHtf") and a.get("devHh") == s.get("devHh"))
    return {"ok": ok, "note": "written, readback " + ("ok" if ok else "MISMATCH"), "before": before, "after": subset(a)}


def main(argv):
    try:
        if argv[:1] == ["get"]:
            out = {"ok": True, "settings": subset(Cloud().settings(int(argv[1])))}
        elif argv[:1] == ["set-low"]:
            out = set_low(int(argv[1]), int(argv[2]))
        elif argv[:1] == ["set-light"]:
            out = set_light(int(argv[1]), int(argv[2]) if len(argv) > 2 else None)
        else:
            out = {"ok": False, "error": "usage: get PORT | set-low PORT LEVEL | set-light LEVEL [FLOOR]"}
    except Exception as e:
        out = {"ok": False, "error": f"{type(e).__name__}: {str(e)[:120]}"}
    print(json.dumps(out))
    return 0 if out.get("ok") else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
