# tentai-pi fallback autopilot (v2.2, LIVE since 2026-12-01 16:47 ET)

Pi-side backup controller for both grow tents. It is **passive** while the small rig (the primary tent runner) is alive and takes over only when
the small rig is **down** by Owner's definition: no ping, loops stale, no control changes, readings out of the safe range.
Failover order agreed: small rig, then main rig (4x4 only, AC Infinity cloud), then Pi. See "Main-rig step-in tier" below. It hands each tent back by itself as soon as that tent's rig loop is alive again.

## What it does

Every 2 minutes (`tentautopilot.timer`) it reads two Home Assistant heartbeat helpers and logs one line. Nothing else.
In normal operation it makes **no writes and sends no notifications**.

**Takeover gate** (all true for 5 consecutive runs, about 10 minutes):
1. 4x4 loop heartbeat `input_datetime.tentai_last_cycle` older than 12 min (same stale rule as `tentai_lock`) or unreadable.
2. 2x2 loop heartbeat `sensor.tent2x2_ai_heartbeat` older than 12 min or unreadable.
3. If either looks stale, a second opinion over SSH (mtime of the small rig's `state.json` / `state2x2.json`, like the watchdog)
   must also be stale. A fresh file means the loop is alive.
4. The Pi can reach its own LAN gateway. If it cannot, the Pi is the one cut off: the count is held, never advanced.
5. The small rig does not answer ping (`growrig.example.lan`, `growrig-ts.example.lan`). Any reply resets the count (tentalert alerts instead).
6. No control changes in the last 30 min on 4x4 port 2/5 `on_power`, the 2x2 fan setting, the humidifier mist level or
   humidifier entity (HA `last_changed`). A recent change means someone is still controlling: count reset.
   If HA is unreachable there is nothing to see, which counts as "no changes".
7. At least one tent is outside tentalert's safe range (4x4 from HA; 2x2 from HA or, if HA is down, from a Bluetooth scan).
   In range, or unreadable, means "not an emergency yet": count reset.
At takeover the Pi reads the main-rig tier status (`tentalert health` facts.stepin over the restricted SSH key). If that tier is
LIVE, fresh (<6 min) and able to act, the Pi takes the **2x2 only** and leaves the 4x4 to it (never two writers). Otherwise
(DRY-RUN, killed, stale, unreachable, cloud down) the Pi owns both. While active this is re-checked every run: the Pi releases
the 4x4 when the main tier becomes able, and takes it (warn) when the main tier cannot act.
Timeline from a rig dying: 12 min until the heartbeat is stale, then about 10 min of confirmation.

**Hand-back (per tent):** that tent's heartbeat is younger than 8 min. The heartbeat is also re-read right before every
write, so a returning loop is never fought. The autopilot never touches `tentai_active_host` or `tentai_last_cycle`:
it can never look like a healthy loop (which would hide an outage from tentalert), and a returning loop just claims the
stale lock itself.

**What it may write when live (HA unless noted):**
- 4x4: inline fan (port 2) and canopy fan (port 5) only. Never ports 1, 3, 4, 6. Never the heater (read-only).
- 2x2: inline fan (never 0) and humidifier OFF only (no mist pulses, ever). Fan falls back to the MQTT bridge if HA's write fails,
  then (with `ALLOW_DIRECT_BLE=1`) to direct Bluetooth.
- HA down + `TENTAUTOPILOT_ALLOW_DIRECT_BLE=1`: the 2x2 fan only (level 1..10, +/-1 steps), over Bluetooth. The autopilot never opens
  its own BLE connection: it drops `/var/lib/tentai-pi/ble-cmd/request.json` and the `tent2x2-ble` bridge (the single BLE link
  holder, also serving the loops' MQTT commands, one at a time) writes port 1 level_on, reads it back and answers in
  `result.json`. The local channel refuses 0, mode changes and anything but the fan; 20 s flood guard. Mist is never touched.
- The one write funnel (`check_write`) refuses anything else, so a rules bug cannot reach a forbidden port.

**Rules** (conservative, one +/-1 step, 20 min cooldown, 30 min reversal guard, max 3 steps/h):
- Fans at 0 are lifted (4x4 port 2 to 2, port 5 to 1, 2x2 fan to 1). At night with the heater high and temp under 70 F the 4x4 exhaust is never raised (minimum 1) and is stepped down if at 6 or more.
- Hot (4x4 over 82 F, 2x2 over 82 F): exhaust +1 every 10 min up to the hot target. Cold at night: exhaust down only toward the safe default.
- Otherwise move exhaust only when clearly outside the stage band. Targets come from the small rig's `stage_state.json`
  (cached hourly in `/var/lib/tentai-pi/autopilot-stage.json`, defaults: 4x4 flower_1_4, 2x2 veg).
- No exhaust reduction when CO2 is over 1000.

**Notifications** (ntfy through `tentalert send`): takeover (warn), hand-back per tent (info), any failed write (warn).
Urgent only if a tent stays outside tentalert's safe range for 3 takeover runs (then once, plus an info when it recovers).

**Limits you should know:**
- Home Assistant lives on the small rig (haos-standby, ha.example.lan via Wi-Fi DNAT). When the small rig is down, HA is
  normally down too: the Pi can then read the 2x2 over Bluetooth and step only the 2x2 fan; it cannot read or change the 4x4
  or the humidifier. The takeover notice says which case applies. The 4x4's own on-device settings are what keep it safe then.
- Direct BLE was tested 2026-12-01 16:53 ET: 1->2 and back 2->1, both verified by readback, between 2x2 loop runs.

## Kill switch

```
touch /etc/tentai-pi/autopilot.kill        # stop everything NOW: no writes, no takeover; releases a takeover on the next run
rm /etc/tentai-pi/autopilot.kill           # re-arm
python3 /usr/local/lib/tentai-pi/autopilot.py --status   # shows mode KILLED / LIVE / DRY-RUN
```
Other ways off: set `TENTAUTOPILOT_LIVE=0` (or `TENTAUTOPILOT_DRYRUN=1`) in `/etc/tentai-pi/autopilot.env` (log-only, no writes),
or `sudo systemctl disable --now tentautopilot.timer` (stops it entirely).

## Files

- `/usr/local/lib/tentai-pi/autopilot.py`, `/etc/tentai-pi/autopilot.env`, `/etc/systemd/system/tentautopilot.{service,timer}`
- State `/var/lib/tentai-pi/autopilot-state.json`, log `/var/lib/tentai-pi/autopilot.log` (mirrored to `/srv/tentbackups/logs/autopilot.log` while that folder exists)
- Backups of the previous version: `/var/lib/tentai-pi/backup-20261201_pre_takeover/`, source and tests on the small rig in `~/tentai/tentautopilot-src/`

## Testing without touching anything

```
/home/piuser/tent2x2/venv/bin/python /usr/local/lib/tentai-pi/autopilot.py --selftest   # synthetic scenarios, no network
/home/piuser/tent2x2/venv/bin/python /usr/local/lib/tentai-pi/autopilot.py --simulate   # real readings, stale heartbeats faked; writes and notifications only recorded
```

## Modes

| env | result |
|---|---|
| `DRYRUN=1` (any LIVE) | takes the same decisions, logs `WOULD-WRITE`, no writes, no notifications |
| `DRYRUN=0` and `LIVE=1` | live (still passive until the small rig is down by the gate above) |
| `ALLOW_DIRECT_BLE=1` | HA-down 2x2 fan steps over Bluetooth (only while taken over) |
| kill file present | passive, never writes |

## Main-rig step-in tier (built 2026-12-01, DRY-RUN until Owner approves)

Main rig `~/tentstepin/` (docs: `~/tentstepin/STEPIN.md`, source copy: small rig `~/tentai/tentstepin-src/`). 4x4 ports 2/5 only
through the AC Infinity cloud (the main rig has no Bluetooth and HA lives on the small rig, so the 2x2 stays with the Pi).
Gate: small rig no ping + loop heartbeats stale (read from this Pi's `tentalert health` facts.autopilot) + no port 2/5 changes
for 30 min + 4x4 out of range + cloud OK + Pi not already owning the 4x4 live, 5 runs. Hands back when the small rig pings.
Kill there: `touch ~/.config/tentstepin/stepin.kill`.

## v2.3 (2026-12-01 17:10)
Port 2 on controller Auto (82F / 65% RH triggers): the autopilot never writes port 2 while HA shows it in Auto (HA on_power is the unused On level). Port 5 still steered.
