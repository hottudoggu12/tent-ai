# Tent AI: a safety-first climate controller for two indoor grow tents

A home-built controller that reads two grow tents through Home Assistant, decides small fan, dehumidifier and humidifier adjustments with trend-aware rules inside a hard safety envelope, logs every decision with its reason, and runs a nightly learned model in shadow mode so it can be judged against the stock controllers before it is ever allowed to act.

It was built by one person, with an AI agent doing most of the coding, verification and device control. The AI layer has been running since Nov 28, 2026; the AC Infinity controller history behind it goes back to March 2026. This repo is a cleaned snapshot of the live system. It is a hobby project: it works on one specific hardware setup and nothing here is a polished product.

> Honest status: the controller is live and has been writing to real devices since Nov 28, 2026. It has **not** yet been shown to beat the stock controllers. The evaluation plan is below and has not been run. The learned model is currently held in shadow mode because it does not beat a no-change baseline.

## Results so far

All numbers are from the live system's own logs, snapshot taken Dec 5, 2026 (about 11:25 PM ET). They are a short window, a single grow, and no controlled comparison, so treat them as a status report, not a benchmark.

### Data and logging

| Item | Value | Source |
|---|---|---|
| 4x4 tent history table | about 357,000 one-minute rows, 86 columns, 2026-03-30 to 2026-12-05 | `history/full/tent_4x4_full.csv` |
| 2x2 tent history table | about 51,000 one-minute rows, 57 columns, 2026-10-30 to 2026-12-05 | `history/full/tent_2x2_full.csv` |
| 4x4 AI decisions logged | 2,079 cycles (5 minutes each); 92 resulted in a device write | `decisions.csv` |
| 2x2 AI decisions logged | 2,001 cycles; 470 resulted in a device write | `decisions2x2.csv` |
| Dehumidifier-trigger AI decisions | 395 cycles; 11 trigger moves | `decisions_dehum.csv` |
| Shadow predictions logged | 3,848 (both tents) | `predictions.csv` |
| Code | about 19,000 lines of Python, of which about 3,100 are unit tests | this repo |

Rows before Nov 28 come from the AC Infinity cloud export of the stock controller (before the AI controlled anything). The history files are not in this repo. Each decision row stores the readings, the proposed action, the limits that applied, the reason text and whether it was applied.

### Climate performance, 4x4 flower tent

Target in early flower: VPD about 1.2 kPa, band 1.1 to 1.3 (band was 1.1 to 1.5 until Dec 4, 20:50 ET). Lights on 5 PM to 5 AM ET. Measured from the 5 minute decision log in apply mode.

| Window | Lights | Mean VPD | Share of readings in 1.1 to 1.3 |
|---|---|---|---|
| Last 7 days | on | 1.43 | 32% |
| Last 7 days | off | 1.21 | 37% |
| Since Dec 4, 9 PM ET (about 26 h) | on | 1.29 | 65% |
| Since Dec 4, 9 PM ET | off | 1.17 | 87% |

The seven day number is poor because of two bad days (Nov 30 and Dec 1, lights-on mean VPD 1.66 and 1.80) while the tent's dehumidifier was out for warranty and the humidity strategy and targets were being retuned. Daily lights-on share in band from the one-minute history table: Nov 28 66%, Nov 29 16%, Nov 30 4%, Dec 1 13%, Dec 2 36%, Dec 3 45%, Dec 4 54%, Dec 5 (first 3.5 h) 90%. The trend is better, but it is a trend over a few days, not a settled result.

### Climate performance, 2x2 veg tent

Target VPD 1.0 kPa, band 0.9 to 1.1. Lights on 5 AM to 11 PM ET.

| Window | Lights | Mean VPD | Share of readings in 0.9 to 1.1 |
|---|---|---|---|
| Last 7 days | on | 1.25 | 16% |
| Last 7 days | off | 0.88 | 40% |

The 2x2 is not doing well at lights-on: the air runs drier than target (mean 1.25 versus 1.0). The humidifier is capped by safety rules (mist ceiling 66% RH, stop at 69%, hard cap 70%) and the controller prefers staying safe over chasing the band. Improving this is the next tuning job and is part of the evaluation plan.

### Learned response model (shadow mode)

A nightly job refits a small response model that predicts the change in temperature, RH and VPD about 25 minutes after a control action. It is only allowed to influence anything if it beats both baselines on a held-out test set. Latest nightly fit (Dec 5, 3:30 AM ET), 4x4, 769 held-out events:

| Metric (mean abs error) | Model | No-change baseline | Persistence baseline |
|---|---|---|---|
| Temperature (F) | 0.454 | 0.429 | 0.722 |
| RH (%) | 1.055 | 1.077 | 1.844 |
| VPD (kPa) | 0.037 | 0.036 | 0.061 |

Verdict from the gate: HOLD. The model beats persistence by a lot, but does not beat "predict no change" on temperature, so it stays in shadow. Numbers move a little each night. The 2x2 model also fails the gate on 88 held-out events (too little data after the humidifier change).

## What is deterministic and what is learned

To be clear about what "AI" means here:

- The live decisions come from **deterministic, trend-aware rules** with a safety envelope (below). A small local LLM (Qwen3 8B via Ollama) only writes the human-readable reason text and answers chat messages. It does not choose actions.
- A **learned response model** (linear, fit nightly) and a **one-step model predictive policy** run in **shadow mode**: they log what they would have done and how they would have scored, and are compared with the rules. They are not promoted yet.
- An optional **dehumidifier AI** moves only one setting, the humidity trigger of the dehumidifier port, inside a stage based range, with its own rate limits. The controller's own Auto mode stays in place as the failsafe.

## Architecture

```mermaid
flowchart LR
  subgraph Tents
    T4[4x4 flower tent<br/>AC Infinity controller]
    T2[2x2 veg tent<br/>AC Infinity controller + BLE]
    SP[Zigbee soil probes]
  end
  subgraph GrowRig[Grow rig, Ubuntu]
    HA[Home Assistant OS VM<br/>integrations: AC Infinity, Zigbee, MQTT]
    L4[loop.py<br/>4x4 control loop, 5 min timer]
    L2[tent2x2.py<br/>2x2 control loop]
    SE[Safety envelope<br/>rate limits, lockouts, caps, kill switches]
    DH[dehum.py<br/>trigger-only dehumidifier AI]
    LK[tentai_lock.py<br/>single writer lock]
    DASH[dash/ web dashboard + phone page]
    NR[Nightly pipeline<br/>ingest, clean, retrain, test gate]
    SH[Shadow response model + MPC policy]
  end
  subgraph Pi[Raspberry Pi]
    BLE[tent2x2_ble.py<br/>BLE to MQTT relay]
    AP[autopilot.py<br/>rule-based fallback]
    WD[watchdog.py + tentalert]
    BK[backup.sh<br/>archive, never pruned]
  end
  subgraph Main[Second PC]
    TA[tentalert watchdog]
    LLM[Local LLM / coding agent]
    BK2[Backup target]
  end
  T4 --> HA
  T2 --> BLE --> HA
  SP --> HA
  HA <--> L4
  HA <--> L2
  L4 --> SE
  L2 --> SE
  L4 --> DH --> SE
  LK --- L4
  LK --- L2
  SE -->|bounded writes| HA
  L4 --> SH
  L4 --> DASH
  NR --> SH
  NR --> BK
  NR --> BK2
  WD -->|health, self-heal| L4
  WD --> AP
  AP -->|only if grow rig is down| BLE
  TA --- WD
  WD -->|ntfy / webhook| Alerts[Phone push and alert responder]
```

### Control loops
`loop.py` (4x4) and `tent2x2.py` (2x2) run on systemd timers. Each cycle reads sensors from Home Assistant's REST API, computes VPD, applies stage targets (`stages.py`, `STAGE_TARGETS.md`), and proposes at most one small step. The 4x4 loop manages the inline exhaust and canopy fans; the 2x2 loop manages a fan and a humidifier mist level. Lights and heaters are never written by the AI.

### Safety envelope
Enforced in code, after the decision logic, so a bad decision cannot bypass it:
- One step per change, a minimum gap per device, and hourly caps (4x4: 3 changes per port and 5 total per rolling hour).
- A 30 minute lockout before reversing direction, and no changes within 20 minutes of a light flip.
- CO2 above 1000 ppm blocks turning the exhaust down.
- Stale probe data (10 to 15 minutes, per tent) means hold and alert.
- RH hard caps can override cooldowns (4x4 65%, 2x2 70%).
- Every feature has a kill switch, and a single writer lock keeps two loops (or two hosts) from writing at once.
- Self-checks: a dead-man switch on the 2x2 humidifier and an independent HA automation RH cap, outside this code.

### Dehumidifier AI (`dehum.py`)
Moves only the dehumidifier's humidity-high trigger within a stage based range (45 to 62% RH), with its own rate limits. The controller stays in Auto, so if the AI dies the dehumidifier keeps working on its last trigger.

### Raspberry Pi: relay, watchdog, autopilot
The Pi relays the 2x2 controller's Bluetooth to MQTT (`bridge/tent2x2_ble.py`), runs a watchdog and backups, and runs `pi/autopilot.py`, a standalone rule-based fallback that stays passive unless the grow rig is confirmed down (no ping, stale loop heartbeats, no control changes, out-of-range readings, for five consecutive runs). It ships log-only (`pi/autopilot.env.example`). See `pi/AUTOPILOT.md`.

### Watchdog mesh (`tentalert-src/`)
One stdlib script on the Pi, the grow rig and a second PC. Each checks the others plus Home Assistant data freshness, tries a local self-heal first (restart a stuck loop, reconnect Bluetooth, hand off to the autopilot), and only pages when the fix did not work. Routine notices are silent banners; urgent ones push to the phone via ntfy and a signed webhook (HMAC SHA-256) to an alert responder.

### Nightly retrain and test gate
`tools/nightly.py` ingests and cleans the history, rebuilds the training tables, refits the response model (`fit_response.py`) and runs the test gate. A new model is promoted only if it beats the live model and the baselines on held-out data. Today it does not, so it stays in shadow.

### Backups
Nightly copies go to a Pi (with a monthly archive that is never pruned), a second PC and an external drive. Home Assistant gets a daily full backup pushed to the Pi.

### Dashboards
`dash/` serves a read-only live view (readings, AI decisions, shadow comparison, guard state, watering log, live log) and a phone page with a box for sending corrections to the AI (advisory only) and a button to notify the operator. A Home Assistant Lovelace dashboard is generated by `tools/build_dashboard.py`.

## How Grok was used

This project was built with Grok as the main engineer-in-the-loop:

- **Grok Bot (agent)** wrote and reviewed most of the code, ran the unit tests, made timestamped backups before each edit, kept a development log entry for every change (what changed, which files, how to undo), and did the device control and verification on the machines. It also acts as the first responder for urgent alerts from the watchdog mesh: alerts go to a Grok routine first, and the owner is only paged when someone has to physically step in.
- **xAI API (`grok-4.20` family) for grunt work**: drafting boilerplate, digging through logs, analyzing data tables and writing first drafts of scripts go through a small API helper that logs token cost, to keep spend low. The agent verifies the output before anything is used.
- **What Grok is not doing**: the live control loop does not call a cloud model. Actions come from rules; the on-box LLM only writes explanations. Putting a Grok model in the loop for supervised, shadow-mode suggestions is on the roadmap, not done.

The development log, with timestamps and undo notes for each change, is kept in the live repo but is not included in this snapshot.

## Evaluation plan (not yet run)

Goal: show with data whether the AI keeps each tent in band better than the stock controller, without more device wear.

Metrics, computed per tent and per light period:
1. **In-band %**: share of one-minute readings within the target VPD band, plus temperature and RH bands.
2. **Mean absolute deviation** of VPD from the target.
3. **Overshoots**: count and total minutes outside the hard limits (and RH above the mold cap).
4. **Device cycling**: changes per day per device, plus dehumidifier and humidifier on/off transitions.
5. **Night RH spike recovery**: minutes from lights-off RH rise above the cap to back under it, and the peak RH.
6. **Safety events**: stale data holds, guard blocks, watchdog escalations, writes that failed.

Design:
- A baseline period with the controller in charge, and **interleaved A/B days** (about 10 days each, alternating, with day assignment fixed in advance) so weather and growth stage affect both arms. Open-Meteo outdoor data is already logged for adjustment.
- **Pass rule (to be fixed before the run):** the AI passes if in-band % is higher by a pre-set margin, overshoot minutes and mold-cap violations are not worse, and device cycling is no more than a set percent higher. Anything else is a fail, and it is reported as such.
- Limits to state up front: one grow, two tents, a stage that changes over the test, and a very small number of days. Results will be indicative, not statistically strong.

## Roadmap

1. **Failover:** a second Home Assistant VM on another PC that takes over only when the grow rig is confirmed down, gated and notify-only first, using an atomic lease file held by the Pi as the arbiter to avoid two writers. Known gap today: if the grow rig dies, the exhaust holds its last level until the autopilot takes over.
2. **Better control than rules:** system identification and a constrained model predictive controller on top of the same safety envelope, trained from the logged history. Full reinforcement learning is out of scope at this data scale.
3. **Plant camera:** phone snapshots every 15 to 30 minutes, zero-shot vision-language checks (Qwen2.5-VL or Gemma 3) first, a custom YOLO11 model later for stress, deficiency or mold. Flagging only, no actuation.
4. **Late flower strategy:** VPD target 1.3 to 1.4 without dimming lights, and handling night RH spikes without over-venting.
5. **Hardware:** move the system to a faster machine as the new grow rig and home server; get the room DHT11 sensor reporting.
6. **Supervised Grok in the loop:** let a Grok model propose actions in shadow mode and score them against the rules.

## Repository layout

| Path | What it is |
|---|---|
| `loop.py`, `tent2x2.py`, `dehum.py`, `stages.py`, `tentai_lock.py` | Control loops, dehumidifier AI, stage targets, writer lock |
| `response_model.py`, `fit_response.py` | Learned response model and shadow policy comparison |
| `stage_io.py`, `corrections.py`, `listener.py`, `dash_cmd.py` | Stage state, phone corrections, HA event listener, dashboard commands |
| `dash/` | Web dashboard and phone page |
| `tools/` | Ingest, nightly pipeline, sampling, weather, watering alerts, backups, helpers |
| `pi/`, `bridge/` | Raspberry Pi watchdog, backup, autopilot, BLE relay, systemd units |
| `tentalert-src/` | Watchdog mesh script and unit files |
| `config.example/` | What you need to configure; no secrets are stored here |
| `test_*.py`, `run_tests.sh` | Unit tests |
| `STAGE_TARGETS.md`, `STAGES_API.md`, `ROADMAP.md` | Target ranges with sources, stage state API, roadmap notes |

## Running the tests

```bash
./run_tests.sh
```

The tests do not need Home Assistant, the Pi or real data: they use stubs and temporary files, and `run_tests.sh` runs them under a throwaway HOME because the code expects the repo at `~/tentai`. Python 3.11+ and the standard library are enough for most of them.

## Setup and limits

- Hostnames in the code are placeholders (`ha.example.lan`, `tentai-pi`, and so on). See `config.example/README.md` for what to change. Set `TENTAI_HA_URL` for the main loops and tools.
- Everything is tied to one hardware setup: AC Infinity controllers, a Vivosun AeroStream humidifier, Zigbee soil probes, a Raspberry Pi, and Home Assistant OS. Entity IDs are in the code.
- The default mode of the 4x4 loop is suggest-only. Live writes need `TENTAI_MODE=apply`. Read the safety section and run in dry run first.
- This controls real equipment. Use it at your own risk.
- `STAGE_TARGETS.md` cites published cultivation references for the target ranges. Check the targets for your crop and setup.

## License

MIT. See `LICENSE`.
