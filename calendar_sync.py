#!/usr/bin/env python3
"""Sync tent grow milestones to Google Calendar ("Grow Tents" calendar).

  calendar_sync.py build   -> write grow_tents.ics + gcal_events.json (no auth needed)
  calendar_sync.py push    -> upsert via Google REST (needs ~/.config/tent/gcal_oauth.json; NOT set up)
  calendar_sync.py diff    -> compare gcal_events.json with gcal_created.json (what the agent must create/update)

CURRENT PATH: events live on you@example.com primary calendar, titled "[Grow] ...", created by the
agent through its Google Calendar connector (see gcal_created.json). Run `diff`, then ask the agent
to create/update the listed events with its connector; the agent then updates gcal_created.json.
  calendar_sync.py show    -> print the event list

Inputs: ~/tentai/stage_state.json (stage + start dates per tent, from the stage build; schema read
tolerantly) and ~/tentai/calendar_plan.json (flip date, durations, watering interval; editable).
Events have stable ids, so re-running updates instead of duplicating. Never touches tent controls.

gcal_oauth.json: {"client_id": "...", "client_secret": "...", "refresh_token": "..."}
Only ever use Owner's you@example.com account.
"""
import datetime as dt, hashlib, json, os, sys, urllib.request, urllib.parse, urllib.error

HERE = os.path.dirname(os.path.abspath(__file__))
PLAN = os.path.join(HERE, "calendar_plan.json")
STATE = os.path.join(HERE, "stage_state.json")
OAUTH = os.path.expanduser("~/.config/tent/gcal_oauth.json")
ICS = os.path.join(HERE, "grow_tents.ics")
OUT = os.path.join(HERE, "gcal_events.json")
D = dt.date.fromisoformat


def load(path, default=None):
    try:
        return json.load(open(path))
    except Exception:
        return default


def parse_date(v):
    if not v:
        return None
    try:
        return D(str(v)[:10])
    except Exception:
        return None


def state_for(tent):
    """Tolerant read of stage_state.json: returns (stage, start_date, stage_start_date)."""
    s = load(STATE, {}) or {}
    node = s.get("tents", s).get(tent) if isinstance(s.get("tents", s), dict) else None
    if not isinstance(node, dict):
        return None, None, None
    stage = node.get("stage") or node.get("name")
    stage_start = start = None
    for k, v in node.items():
        kl = k.lower()
        if "start" in kl or "since" in kl or "date" in kl or "flip" in kl:
            d = parse_date(v)
            if d:
                if "stage" in kl or "since" in kl:
                    stage_start = stage_start or d
                else:
                    start = start or d
    return stage, start, stage_start


def uid(*parts):
    return hashlib.sha1("|".join(parts).encode()).hexdigest()  # hex = valid Google event id


def build():
    plan = load(PLAN)
    tz = plan["timezone"]
    ev = []

    def allday(key, title, start, end_incl=None, desc="", tent=""):
        end_incl = end_incl or start
        ev.append({"id": uid("tentai", key), "kind": "allday", "summary": title, "start": start.isoformat(),
                   "end": (end_incl + dt.timedelta(days=1)).isoformat(), "description": desc, "tent": tent})

    # ---- 4x4 flower milestones
    p = plan["tents"]["4x4"]
    stage, start, stage_start = state_for("4x4")
    flip = parse_date(p.get("flip_date"))
    # stage_state.json wins if it records a flip/flower start date for the 4x4 and a flower stage
    if start and stage and stage.startswith(("flower", "transition")) and not flip:
        flip = start
    if flip:
        n = p["flower_stage_days"]
        note = p.get("flip_note", "")
        allday("4x4-flip", "4x4 FLIP to 12/12 (flower day 1)", flip, desc=note + "\nStage: flower weeks 1-4.", tent="4x4")
        allday("4x4-wk5", "4x4 stage change: flower weeks 5-7 (52-56% RH, VPD 1.3-1.4)", flip + dt.timedelta(days=n["flower_5_7"] - 1),
               desc="Tent AI stage flower_5_7: RH 52-56%, VPD 1.3-1.4, nights 66-70F (Owner, 2026-12-05; replaces 45-50% / 1.3-1.5). Lights are not dimmed. Dense buds still want a drier cap than early flower because of bud rot. Approve the stage change in the AI; it does not switch automatically.", tent="4x4")
        allday("4x4-trich", "4x4 start trichome checks", flip + dt.timedelta(days=p["trichome_check_day"] - 1),
               desc="Loupe the trichomes every 2 to 3 days. Cloudy with some amber means close to harvest.", tent="4x4")
        allday("4x4-ripen", "4x4 stage change: ripen / fade", flip + dt.timedelta(days=n["ripen"] - 1),
               desc="Tent AI stage ripen: cooler nights, RH 45-50.", tent="4x4")
        a, b = p["harvest_window_days"]
        allday("4x4-harvest", "4x4 expected harvest window (8 to 10 weeks of flower)", flip + dt.timedelta(days=a),
               flip + dt.timedelta(days=b), desc="Estimate only: strain unknown. Day %d to %d of flower. Decide by trichomes, not the calendar." % (a + 1, b + 1), tent="4x4")

    # ---- 2x2: stays veg forever, so NO stage/flip/harvest events (watering reminders only, below)

    # ---- watering reminders (timed, recurring until end of 4x4 harvest window or +120 days)
    w = plan["watering"]
    until = None
    for e in ev:
        if e["id"] == uid("tentai", "4x4-harvest"):
            until = D(e["end"])
    until = until or (dt.date.today() + dt.timedelta(days=120))
    for tent, cfg in w.items():
        if not cfg.get("anchor"):  # pin the first reminder date so re-runs do not shift the recurrence
            cfg["anchor"] = (dt.date.today() + dt.timedelta(days=1)).isoformat()
            json.dump(plan, open(PLAN, "w"), indent=2)
        first = D(cfg["anchor"])
        ev.append({"id": uid("tentai", "water", tent), "kind": "recurring",
                   "summary": "Water check: %s tent%s" % (tent, " (placeholder interval)" if cfg.get("placeholder") else ""),
                   "start": "%sT%s:00" % (first, cfg["time"]), "end": "%sT%s:00" % (first, cfg["time"][:3] + "%02d" % (int(cfg["time"][3:]) + 15)),
                   "rrule": "RRULE:FREQ=DAILY;INTERVAL=%d;UNTIL=%s" % (cfg["every_days"], until.strftime("%Y%m%d")),
                   "description": plan.get("watering_note", ""), "tent": tent})
    return plan, ev


def write_files(plan, ev):
    json.dump({"calendar_name": plan["calendar_name"], "timezone": plan["timezone"], "events": ev}, open(OUT, "w"), indent=2)
    tz = plan["timezone"]
    now = dt.datetime.now(dt.timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    esc = lambda s: s.replace("\\", "\\\\").replace(";", "\\;").replace(",", "\\,").replace("\n", "\\n")
    L = ["BEGIN:VCALENDAR", "VERSION:2.0", "PRODID:-//tentai//grow tents//EN", "X-WR-CALNAME:" + plan["calendar_name"], "X-WR-TIMEZONE:" + tz]
    for e in ev:
        L += ["BEGIN:VEVENT", "UID:%s@tentai" % e["id"], "DTSTAMP:" + now, "SUMMARY:" + esc(e["summary"]), "DESCRIPTION:" + esc(e["description"])]
        if e["kind"] == "allday":
            L += ["DTSTART;VALUE=DATE:" + e["start"].replace("-", ""), "DTEND;VALUE=DATE:" + e["end"].replace("-", "")]
        else:
            f = lambda s: s.replace("-", "").replace(":", "")
            L += ["DTSTART;TZID=%s:%s" % (tz, f(e["start"])), "DTEND;TZID=%s:%s" % (tz, f(e["end"])), e["rrule"],
                  "BEGIN:VALARM", "ACTION:DISPLAY", "DESCRIPTION:" + esc(e["summary"]), "TRIGGER:PT0M", "END:VALARM"]
        L.append("END:VEVENT")
    L.append("END:VCALENDAR")
    open(ICS, "w", newline="").write("\r\n".join(L) + "\r\n")


# ---------------- Google Calendar REST (stdlib only)
def token():
    c = load(OAUTH)
    if not c:
        sys.exit("No %s yet. Calendar auth not set up. grow_tents.ics and gcal_events.json are ready to import." % OAUTH)
    data = urllib.parse.urlencode({"client_id": c["client_id"], "client_secret": c["client_secret"],
                                   "refresh_token": c["refresh_token"], "grant_type": "refresh_token"}).encode()
    return json.load(urllib.request.urlopen(urllib.request.Request("https://oauth2.googleapis.com/token", data)))["access_token"]


def api(tok, method, path, body=None):
    r = urllib.request.Request("https://www.googleapis.com/calendar/v3" + path, method=method,
                               data=json.dumps(body).encode() if body is not None else None,
                               headers={"Authorization": "Bearer " + tok, "Content-Type": "application/json"})
    try:
        return json.load(urllib.request.urlopen(r))
    except urllib.error.HTTPError as ex:
        return {"_err": ex.code, "_body": ex.read().decode()[:300]}


def push(plan, ev):
    tok = token()
    cals = api(tok, "GET", "/users/me/calendarList?minAccessRole=owner")
    cid = next((c["id"] for c in cals.get("items", []) if c.get("summary") == plan["calendar_name"]), None)
    if not cid:
        cid = api(tok, "POST", "/calendars", {"summary": plan["calendar_name"], "timeZone": plan["timezone"]})["id"]
        print("created calendar", plan["calendar_name"])
    tz = plan["timezone"]
    for e in ev:
        b = {"id": e["id"], "summary": e["summary"], "description": e["description"]}
        if e["kind"] == "allday":
            b["start"], b["end"] = {"date": e["start"]}, {"date": e["end"]}
        else:
            b["start"], b["end"] = {"dateTime": e["start"], "timeZone": tz}, {"dateTime": e["end"], "timeZone": tz}
            b["recurrence"] = [e["rrule"]]
            b["reminders"] = {"useDefault": False, "overrides": [{"method": "popup", "minutes": 0}]}
        r = api(tok, "POST", "/calendars/%s/events" % urllib.parse.quote(cid), b)
        if r.get("_err") == 409:
            r = api(tok, "PUT", "/calendars/%s/events/%s" % (urllib.parse.quote(cid), e["id"]), b)
        print("ok " if "_err" not in r else "ERR %s %s" % (r["_err"], r["_body"]), e["summary"])


if __name__ == "__main__":
    cmd = sys.argv[1] if len(sys.argv) > 1 else "build"
    plan, ev = build()
    write_files(plan, ev)
    if cmd == "show":
        for e in ev:
            print(e["start"][:16], "->", e["end"][:16], "|", e["summary"])
    elif cmd == "diff":
        made = (load(os.path.join(HERE, "gcal_created.json"), {}) or {}).get("events", {})
        prev = load(os.path.join(HERE, "gcal_created.prev.json"), {}) or {}
        new = [e["summary"] for e in ev if e["id"] not in made]
        changed = [e["summary"] for e in ev if e["id"] in made and prev.get(e["id"]) not in (None, json.dumps(e, sort_keys=True))]
        stale = [i for i in made if i not in {e["id"] for e in ev}]
        print("to create:", new or "none"); print("to update:", changed or "none"); print("to delete (no longer planned):", stale or "none")
        json.dump({e["id"]: json.dumps(e, sort_keys=True) for e in ev}, open(os.path.join(HERE, "gcal_created.prev.json"), "w")) if not prev else None
    elif cmd == "push":
        push(plan, ev)
    else:
        print("wrote", ICS, "and", OUT, "(%d events)" % len(ev))
