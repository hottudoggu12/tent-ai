#!/usr/bin/env python3
"""Listens to HA for mobile_app_notification_action events (Approve / Ignore / Reply taps).
Apply only ever happens from an Approve tap, after re-checking readings and hard limits."""
import asyncio, json, os, sys
from datetime import datetime, timedelta
import websockets
import loop as L
import tent2x2 as T2

WS = "ws://ha.example.lan/api/websocket"


def say(title, msg, tag="tentai_status", extra=None):
    d = {"tag": tag}
    d.update(extra or {})
    try:
        L.notify(title, msg, d)
    except Exception as e:
        print("notify failed", type(e).__name__, flush=True)
        L.live(f"NOTIFY FAILED  {type(e).__name__}")


def fresh():
    now = datetime.now(L.TZ)
    states = {s["entity_id"]: s for s in L.ha_get("/api/states")}
    return now, L.get_readings(states, now), L.load_state()


def clear_pending(st, snooze=False, now=None, expire_id=None):
    pend = st.pop("pending", None)
    if expire_id or (pend and expire_id is not False):
        eid = expire_id or (pend or {}).get("id")
        if eid:
            st["expired_ids"] = list(set(st.get("expired_ids") or []) | {eid})
    if snooze:
        st["snooze_until"] = ((now or datetime.now(L.TZ)) + timedelta(minutes=L.PENDING_MIN)).isoformat()
    L.save_state(st)
    try:
        L.clear_notification("tentai")
    except Exception:
        pass


def on_approve(pid):
    if pid == "test":
        L.live("PHONE  Approve on TEST (nothing changed)")
        return say("Tent AI test", "Approve received. The test worked, nothing was changed.")
    now, r, st = fresh()
    if pid in (st.get("expired_ids") or []):
        L.live(f"PHONE  Approve {pid} rejected (expired/cancelled)")
        return say("Tent AI", "That suggestion was cancelled. Nothing changed.")
    pend = st.get("pending")
    if not pend or pend["id"] != pid:
        L.live(f"PHONE  Approve {pid} rejected (already handled or unknown)")
        return say("Tent AI", "That suggestion already expired or was handled. Nothing changed.")
    if now - datetime.fromisoformat(pend["created"]) >= timedelta(minutes=L.PENDING_MIN):
        clear_pending(st, True, now)
        L.live(f"PHONE  Approve {pid} rejected (expired after 20 min)")
        return say("Tent AI", "That suggestion expired after 20 minutes. Nothing changed.")
    plan = []
    for ps, ch in pend["changes"].items():
        p = int(ps)
        cur = r["ctl"].get(p, {}).get("on_power") if p in L.CONTROL else None
        if cur is None or cur != ch["from"]:
            return _reject(st, pid, f"{L.FAN.get(p, p)} setting changed since the suggestion")
        nv, note = L.check_limit(p, ch["action"], r, st)
        if nv is None or nv != ch["to"]:
            return _reject(st, pid, note or "limits changed")
        plan.append((p, ch["action"], cur, nv))
    done = []
    for p, a, cur, nv in plan:
        L.apply_change(p, nv)
        st[f"last_change_p{p}"] = now.isoformat()
        done.append(f"{L.FAN[p]} {cur:g} to {nv:g}")
        c = r["ctl"]
        L.log_decision(ts_local=now.isoformat(timespec="seconds"), mode="phone-approve", period=r["period"],
                       temp_f=r["t"], rh=r["rh"], vpd=r["vpd"], co2=r["co2"], ctrl_temp_f=r["ct"], ctrl_rh=r["crh"],
                       ctrl_vpd=r["cvpd"], p2_mode=c[2]["mode"], p2_on_power=c[2]["on_power"],
                       p2_cur_power=c[2]["cur"], p5_mode=c[5]["mode"], p5_on_power=c[5]["on_power"],
                       p5_cur_power=c[5]["cur"], p2_suggest=a if p == 2 else "", p5_suggest=a if p == 5 else "",
                       reason=pend["reason"], p2_would_apply=a if p == 2 else "", p5_would_apply=a if p == 5 else "",
                       limit_notes=f"pending {pid} source={pend['source']}", applied="yes", approved_by="phone")
    clear_pending(st, expire_id=False)
    # do not add to expired_ids in a way that... actually once applied, expire the id so a second tap is rejected
    st = L.load_state()
    st["expired_ids"] = list(set(st.get("expired_ids") or []) | {pid})
    L.save_state(st)
    L.live(f"PHONE  APPROVED {pid}: " + "; ".join(done) + f"  readings {L.status_line(r)}")
    say("Tent AI applied", "Done: " + "; ".join(done) + ".")


def _reject(st, pid, why):
    clear_pending(st, False)
    L.log_decision(ts_local=datetime.now(L.TZ).isoformat(timespec="seconds"), mode="phone-approve",
                   limit_notes=f"approve {pid} rejected: {why}", applied="no", approved_by="phone")
    L.live(f"PHONE  Approve {pid} rejected: {why}")
    say("Tent AI not applied", f"Not applied: {why}.")


def on_ignore(pid):
    if pid == "test":
        L.live("PHONE  Ignore on TEST")
        return say("Tent AI test", "Ignore received. The test worked.")
    now, r, st = fresh()
    pend = st.get("pending")
    if pend and pend["id"] == pid:
        clear_pending(st, True, now)
        L.log_decision(ts_local=now.isoformat(timespec="seconds"), mode="phone-ignore",
                       limit_notes=f"pending {pid} ignored", applied="no", approved_by="phone")
        L.live(f"PHONE  IGNORE {pid}")
    else:
        L.live(f"PHONE  Ignore {pid} (nothing pending)")
        try:
            L.clear_notification("tentai")
        except Exception:
            pass


def _pause(st, now, hours=1):
    st["paused_until"] = (now + timedelta(hours=hours)).isoformat()
    L.save_state(st)


def on_undo(pid):
    now, r, st = fresh()
    la = st.get("last_auto")
    msg = ""
    if la and la["id"] == pid and la["port"] in L.CONTROL and la["port"] not in L.FORBIDDEN_PORTS:
        p = la["port"]
        cur = r["ctl"][p]["on_power"]
        if cur is not None and abs(cur - la["to"]) < 0.01:
            L.apply_change(p, la["from"])
            L.record_change(st, p, "up" if la["from"] > cur else "down", cur, la["from"], now, "undo")
            msg = f"Undone: {L.FAN[p]} back to {la['from']:g}. "
            L.log_decision(ts_local=now.isoformat(timespec="seconds"), mode="phone-undo", p2_on_power=r["ctl"][2]["on_power"],
                           p5_on_power=r["ctl"][5]["on_power"], limit_notes=f"undo {pid}: p{p} {cur:g}->{la['from']:g}", applied="yes", approved_by="phone")
            L.live(f"PHONE  UNDO {pid}: p{p} {cur:g} -> {la['from']:g}")
        else:
            msg = f"{L.FAN[p]} was already changed, so I left it. "
            L.live(f"PHONE  Undo {pid} skipped, setting already {cur}")
    else:
        msg = "That change is no longer the latest, nothing undone. "
        L.live(f"PHONE  Undo {pid} not latest")
    _pause(st, now)
    L.live("PAUSED  AI paused for 1 hour by Undo")
    say("Tent AI paused", msg + "AI is paused for 1 hour.", "tentai_status",
        {"actions": [{"action": "TENTAI_RESUME_x", "title": "Resume AI"}]})


def on_pause(pid):
    now, r, st = fresh()
    _pause(st, now)
    L.live("PAUSED  AI paused for 1 hour from phone")
    say("Tent AI paused", "AI is paused for 1 hour. Fans stay where they are.", "tentai_status",
        {"actions": [{"action": "TENTAI_RESUME_x", "title": "Resume AI"}]})


def on_resume(pid):
    now, r, st = fresh()
    st.pop("paused_until", None)
    L.save_state(st)
    L.live("RESUMED  AI resumed from phone")
    say("Tent AI resumed", "AI is running again.")


CHAT_SYS = (
    "You are the AI advisor for Owner's grow tent. Owner typed you a message. Answer in at most two short sentences, "
    "plain words, using the readings given. Reply with JSON only: "
    '{"answer":"...","port2_action":"hold","port5_action":"hold"}. '
    "port2 = inline exhaust fan, port5 = canopy circulation fan. up/down means ONE step, hold means no change. "
    "Only propose a fan change if Owner asks for one or the readings clearly need it, otherwise hold both. "
    "You cannot control the heater, light or dehumidifier. Never claim a change was made, he must approve it.")


def on_reply(pid, text):
    text = (text or "").strip()
    if not text:
        return
    L.log_chat("owner", text, pid)
    L.live(f"PHONE  REPLY {pid}: {text}")
    if pid == "test":
        return say("Tent AI test", "Reply received: " + text[:100])
    now, r, st = fresh()
    pend = st.get("pending")
    L.live("READINGS  " + L.status_line(r))
    ctx = {"readings": r["ctx"], "pending_suggestion": pend, "owner_says": text}
    try:
        d = L.chat_json(CHAT_SYS, json.dumps(ctx), 250)
    except Exception as e:
        L.live(f"AI ERROR  {type(e).__name__}")
        return say("Tent AI", f"Sorry, the AI model didn't answer ({type(e).__name__}).", "tentai_chat")
    ans = str(d.get("answer", "")).strip()[:400] or "No answer."
    norm = lambda v: v if v in ("up", "down") else "hold"
    changes, blocked, raw = {}, [], {}
    for p, key in ((2, "port2_action"), (5, "port5_action")):
        a = norm(d.get(key))
        raw[p] = a
        if a == "hold":
            continue
        sa, note = L.sanitize_action(a, r)
        if sa != a:
            blocked.append(note)
            L.live(f"OVERRIDE  model p{p} {a} -> hold  {note}")
            continue
        nv, note = L.check_limit(p, sa, r, st)
        if nv is None:
            blocked.append(note)
            L.live(f"LIMIT  p{p} {sa}  {note}")
        else:
            changes[p] = (sa, r["ctl"][p]["on_power"], nv)
    L.log_chat("ai", ans + (" | proposed " + json.dumps({k: v[0] for k, v in changes.items()}) if changes else "")
               + (" | blocked: " + "; ".join(blocked) if blocked else ""), pid)
    L.live(f"AI ANSWER  {ans}  raw p2={raw.get(2)} p5={raw.get(5)}")
    if changes:
        L.post_pending(st, r, changes, f'Per your message: "{text[:60]}". Nothing changes unless you tap Approve.', "reply")
    else:
        if blocked:
            ans += " (Can't change that right now: " + "; ".join(blocked) + ".)"
        say("Tent AI", ans, "tentai_chat", {"actions": [
            {"action": "TENTAI_REPLY_chat", "title": "Reply", "behavior": "textInput"}]})


def handle(ev):
    action = ev.get("action") or ""
    if not action.startswith("TENTAI_"):
        return
    print("action", action.split("_")[1], flush=True)
    kind, _, pid = action[len("TENTAI_"):].partition("_")
    try:
        if kind == "APPROVE":
            on_approve(pid)
        elif kind == "IGNORE":
            on_ignore(pid)
        elif kind == "UNDO2H":
            T2.phone_undo_h(pid, say)
        elif kind == "PAUSE2H":
            T2.phone_pause_h(pid, say)
        elif kind == "RESUME2H":
            T2.phone_resume_h(pid, say)
        elif kind == "UNDO2":
            T2.phone_undo(pid, say)
        elif kind == "PAUSE2":
            T2.phone_pause(pid, say)
        elif kind == "RESUME2":
            T2.phone_resume(pid, say)
        elif kind == "UNDO":
            on_undo(pid)
        elif kind == "PAUSE":
            on_pause(pid)
        elif kind == "STAGEOK":
            import stage_io
            if (pid or "").lower() == "2x2":
                say("Tent stage", "The 2x2 stays veg. No stage change.")
            else:
                obj = stage_io.apply_proposal("4x4", True, L.load_ai_config())
                if obj:
                    # persist the climate stage too
                    L.apply_stage(obj["stage"], persist=True)
                    stage_io.tick("4x4", L.load_ai_config(), ha_post=L.ha_post, notify=None)
                    say("Tent stage", f"4x4 is now {obj.get('label') or obj.get('stage')}. Lights were not changed.")
                else:
                    say("Tent stage", "No pending 4x4 stage proposal to approve.")
        elif kind == "STAGENO":
            import stage_io
            if (pid or "").lower() == "2x2":
                say("Tent stage", "The 2x2 stays veg. No stage change.")
            else:
                stage_io.apply_proposal("4x4", False, L.load_ai_config())
                say("Tent stage", "4x4 stage left as it is. I will not ask again today.")
        elif kind == "RESUME":
            on_resume(pid)
        elif kind == "REPLY":
            on_reply(pid, ev.get("reply_text"))
    except Exception as e:
        print("handler error", type(e).__name__, e, flush=True)
        L.live(f"PHONE ERROR  {type(e).__name__}: {e}")
        say("Tent AI", f"Something went wrong handling that ({type(e).__name__}). Nothing was changed.")


async def run():
    async with websockets.connect(WS, max_size=2**22) as ws:
        await ws.recv()
        await ws.send(json.dumps({"type": "auth", "access_token": L.token()}))
        if json.loads(await ws.recv()).get("type") != "auth_ok":
            raise RuntimeError("auth failed")
        await ws.send(json.dumps({"id": 1, "type": "subscribe_events", "event_type": "mobile_app_notification_action"}))
        print("listening", flush=True)
        L.live("LISTENER  connected to Home Assistant")
        async for raw in ws:
            m = json.loads(raw)
            if m.get("type") == "event":
                await asyncio.to_thread(handle, m["event"].get("data", {}))


async def main():
    while True:
        try:
            await run()
        except Exception as e:
            print("ws error", type(e).__name__, flush=True)
            L.live(f"LISTENER  reconnecting after {type(e).__name__}")
        await asyncio.sleep(5)


if __name__ == "__main__":
    asyncio.run(main())
