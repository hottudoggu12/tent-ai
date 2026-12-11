# Tent AI: a safety-first climate controller for two indoor grow tents

A home-built controller that reads two grow tents through Home Assistant, decides small fan, dehumidifier and humidifier adjustments with trend-aware rules inside a hard safety envelope, logs every decision with its reason, and runs a nightly learned model in shadow mode so it can be judged against the stock controllers before it is ever allowed to act.

It was built by one person, with an AI agent doing most of the coding, verification and device control. The AI layer has been running since Nov 28, 2026; the AC Infinity controller history behind it goes back to March 2026. This repo is a cleaned snapshot of the live system. It is a hobby project: it works on one specific hardware setup and nothing here is a polished product.

> Honest status: the controller is live and has been writing to real devices since Nov 28, 2026. A retrospective comparison against the stock controller (not a controlled A/B test) is in `eval/agent_vs_controller_2026-12-06/`. On lights-on VPD the 4x4 agent looks better in band (46.5% vs 30.6%) but the mean miss is the same, and almost all of the gain is in the last 31 hours. The 2x2 agent is worse than the controller (23.9% vs 49.2%). The interleaved A/B test has not started. The learned model is still in shadow mode because it does not beat a no-change baseline.

## Results so far

Two kinds of numbers are below. The **agent vs controller** comparison uses a read-only analysis of the one-minute history, frozen at Dec 6, 2026, 3:30 AM ET (`eval/agent_vs_controller_2026-12-06/REPORT.md` and `out/summary_table.csv`). The **logging totals** were recounted from the live files on Dec 6, 2026, at about 6:21 PM ET. This is one grow, two tents, and the comparison is not a controlled experiment, so treat it as a status report.

Earlier short-window in-band figures are not used as headlines here. The like-for-like analysis uses the one-minute history and a fixed VPD yardstick (4x4 centre 1.2 kPa, 2x2 centre 1.0 kPa, "in band" = within ±0.15 kPa). On that yardstick the newest 4x4 era is 79.1%, and that is the best 31 hours, not the full run.

### Data and logging

| Item | Value | Source |
|---|---|---|
| 4x4 tent history table | about 359,000 one-minute rows, 2026-03-30 to 2026-12-06 | `history/full/tent_4x4_full.csv` (not in this repo) |
| 2x2 tent history table | about 53,000 one-minute rows, 2026-10-30 to 2026-12-06 | `history/full/tent_2x2_full.csv` (not in this repo) |
| 4x4 AI decisions logged | 2,304 cycles (5 minutes each); 108 resulted in a device write | `decisions.csv` |
| 2x2 AI decisions logged | 2,228 cycles; 527 resulted in a device write | `decisions2x2.csv` |
| Dehumidifier-trigger AI decisions | 619 cycles; 15 trigger moves | `decisions_dehum.csv` |
| Shadow predictions logged | 4,296 (both tents) | `predictions.csv` |
| Code | about 19,000 lines of Python, of which about 3,200 are unit tests | this repo |

Rows before Nov 28 come from the AC Infinity cloud export of the stock controller (before the AI controlled anything). The history files are not in this repo. Each decision row stores the readings, the proposed action, the limits that applied, the reason text and whether it was applied.

### Agent vs controller (lights on, VPD within ±0.15 kPa of the centre)

Same yardstick for every regime. 2x2 VPD uses the temperature-corrected reading (T − 1.5 F) that the AI steers on. Controller-only windows are the stock Auto period before the AI took over (4x4 from Nov 11, 2x2 from Nov 8, through Nov 28). Agent windows are apply-mode minutes with a live loop.

| Tent | Regime | Lit days | Mean VPD | Mean abs miss (kPa) | In band (±0.15) | Temp in band | RH over cap (min / lit days) |
|---|---|---|---|---|---|---|---|
| 4x4 | Controller only | 17.1 | 1.437 | 0.239 | 30.6% | 37.0% | 1 / 17.1 (0.06 min/day) |
| 4x4 | Agent (all) | 5.8 | 1.421 | 0.246 | 46.5% | 62.1% | 144 / 5.8 (about 25 min/day) |
| 4x4 | Agent E4 (from Dec 4, 8:47 PM ET) | 1.6 | 1.290 | 0.090 | 79.1% | 85.4% | 0 / 1.6 |
| 4x4 | Agent E1 (first 2.9 lit days) | 2.9 | 1.521 | 0.361 | 26.5% | 49.9% | 126 / 2.9 |
| 2x2 | Controller only | 19.3 | 1.099 | 0.160 | 49.2% | 0.7% | 100 / 19.3 (about 5 min/day) |
| 2x2 | Agent (all) | 5.9 | 1.257 | 0.274 | 23.9% | 73.2% | 217 / 5.9 (about 37 min/day) |

Sources: `eval/agent_vs_controller_2026-12-06/out/summary_table.csv`. Charts: `docs/agent_vs_controller_inband.png` and `docs/fan_changes_per_day.png`.

What that means, in plain terms:

- **4x4, lights on:** the agent has a higher in-band share (46.5% vs 30.6%), but the mean absolute miss from 1.2 kPa is essentially the same (0.246 vs 0.239). Almost all of the in-band edge comes from era E4 (79.1% over 1.6 lit days). In the first agent era it was worse than the controller (26.5%, miss 0.361). Lights off, the controller was better (87.1% vs 57.6%; E4 alone was 96.2%).
- **2x2, lights on:** the agent is worse than the controller on VPD (23.9% vs 49.2%), and that is true in all three of its eras (26.5%, 23.4%, 19.8%). A covariate-standardised comparison gives a gap of about −24 points (95% interval −38 to −13). Lights off is the one clear VPD gain (57.3% vs 38.6%), but it fades to 19.8% in the newest era.
- **Where the agent is clearly different:** it holds lights-on temperature in the stage band more often (4x4 62.1% vs 37.0%, 2x2 73.2% vs 0.7%) and it changes fans about 20 times less often (below). Night temperature in band is worse (4x4 41.5% vs 69.9%, 2x2 7.7% vs 49.9%), and RH over the cap is more frequent.
- **Device cycling** (`out/cycling.csv`): 4x4 exhaust speed changes per day 281.6 (controller Auto) vs 15.3 (agent). 2x2 fan 224.7 vs 18.5. The agent is much calmer.

This comparison cannot separate the agent from everything else that changed. Plant stage and size are different (controller days are roughly flower days 1–18, agent days 18–26), the 4x4 targets moved four times in eight days, the dehumidifier was off for about two months and only returned on Dec 4, a manual exhaust change landed at the start of E4, and the controller-only baseline was never tuned to the targets the agent was given. That is why a controlled A/B test is still needed (`docs/AB_TEST_PLAN.md`).

### 2x2 known issue, Dec 6 fix, and the humidifier

The 2x2 agent’s high over-cap time and weak lights-on VPD are a known issue, not a hidden footnote.

A Dec 6 control-rule fix (`ctrl2x2.py`, plus `tent2x2.py` and `tent2x2_config.json`) adds 5-minute median RH smoothing, an early return from the exhaust floor before the cap is hit, a night RH guard, and adaptive humidifier pulse length. A model-based replay of the agent era (Nov 29, 12:27 PM to Dec 6, 3:30 AM ET) compares the old code to the new code (`eval/ctrlfix_20261206/BACKTEST.md`):

| Metric (replay) | Old code | New code |
|---|---|---|
| Lights-on VPD within ±0.15 kPa | 27.4% | 22.8% |
| Lights-on minutes per day with RH above 70 (single 1-minute readings) | 43.7 | 9.1 |

The fix cuts over-cap minutes a lot and does not improve lights-on VPD in the replay (22.8% vs 27.4%; the logged run was 23.7% in band and 36.6 over-cap minutes/day). That tradeoff is accepted for now: staying under the 70% cap matters more than chasing in-band share with a fan-only policy. Raising the cap to 72 was tested in the sweep and was not deployed.

The same backtest treats humidifier pulses as having zero effect, which matches the Dec 1–6 logs and a Dec 6, 9:49 AM ET test. Until misting actually raises tent RH, the 2x2 loop is mostly steering with the fan, and that is a large part of why lights-on VPD stays high and dry. The 2x2 A/B test does not start until this is fixed.

### Learned response model (shadow mode)

A nightly job refits a small response model that predicts the change in temperature, RH and VPD about 25 minutes after a control action. It is only allowed to influence anything if it beats both baselines on a held-out test set. Latest reported nightly fit (Dec 5, 2026, 3:30 AM ET), 4x4, 769 held-out events:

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
flowchart TB
  subgraph Tents
    T4[4x4 flower tent<br/>AC Infinity controller]
    T2[2x2 veg tent<br/>AC Infinity controller + BLE]
    SP[Zigbee soil probes]
  end
  subgraph HAHub[Home Assistant]
    HA[AC Infinity, Zigbee, MQTT integrations]
  end
  subgraph GrowRig[Grow rig]
    L4[loop.py 4x4]
    L2[tent2x2.py + ctrl2x2.py 2x2]
    DH[dehum.py trigger-only AI]
    LK[tentai_lock.py single writer]
    ST[stage_io.py stage proposals]
    PH[Phone: approve or not yet]
    SH[Local response model, shadow only]
    GT[Nightly retrain + test gate]
    DASH[dash/ web and phone page]
  end
  subgraph Pi[Raspberry Pi]
    BLE[BLE to MQTT relay]
    AP[Autopilot fallback]
    WD[tentalert watchdog mesh]
  end
  subgraph GrokSide[Grok]
    API[xAI Grok API<br/>grunt work]
    BOT[Grok Bot<br/>coding, tests, device control]
  end
  T4 --> HA
  T2 --> BLE --> HA
  SP --> HA
  HA <--> L4
  HA <--> L2
  L4 --> DH
  LK --- L4
  LK --- L2
  L4 --> ST
  L2 --> ST
  ST -->|proposal| PH
  PH -->|approved only| ST
  L4 -.-> SH
  GT --> SH
  L4 --> DASH
  WD -->|self-heal, then page| L4
  WD --> AP
  AP -->|only if grow rig is down| BLE
  API -.-> BOT
  BOT -.->|device control, never two writers| LK
```


### Control loops
`loop.py` (4x4) and `tent2x2.py` (2x2) run on systemd timers. Each cycle reads sensors from Home Assistant's REST API, computes VPD, applies stage targets (`stages.py`, `STAGE_TARGETS.md`), and proposes at most one small step. The 4x4 loop manages the inline exhaust and canopy fans; the 2x2 loop (`tent2x2.py` plus `ctrl2x2.py` helpers) manages a fan and a humidifier mist level. Stage changes are proposed and wait for a phone approval; they are never applied automatically. Outside the temporary treatment override and the manual work mode, lights are never written by the AI. The only heater write is the one-time night backup target described below.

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
`dash/` serves a live view (readings, AI decisions, shadow comparison, guard state, watering log, live log) and a phone page with a box for sending corrections to the AI (advisory only) and a button to notify the operator. A Home Assistant Lovelace dashboard is generated by `tools/build_dashboard.py`.

## How Grok was used

This project was built with Grok as the main engineer-in-the-loop:

- **Grok Bot (agent)** wrote and reviewed most of the code, ran the unit tests, made timestamped backups before each edit, kept a development log entry for every change (what changed, which files, how to undo), and did the device control and verification on the machines. It also acts as the first responder for urgent alerts from the watchdog mesh: alerts go to a Grok routine first, and the owner is only paged when someone has to physically step in.
- **xAI API (`grok-4.20` family) for grunt work**: drafting boilerplate, digging through logs, analyzing data tables and writing first drafts of scripts go through a small API helper that logs token cost, to keep spend low. The agent verifies the output before anything is used.
- **What Grok is not doing**: the live control loop does not call a cloud model. Actions come from rules; the on-box LLM only writes explanations. Putting a Grok model in the loop for supervised, shadow-mode suggestions is on the roadmap, not done.

The development log, with timestamps and undo notes for each change, is kept in the live repo but is not included in this snapshot.

## Changes since the Dec 6 snapshot (Dec 7 to Dec 11)

This refresh syncs the live code as of Dec 11, 2026. No new performance numbers are claimed here; the results above are still the Dec 6 analysis.

- **Late-flower targets and temp-first rule (4x4).** `flower_5_7` targets moved to RH 52 to 56% and VPD 1.3 to 1.4 (lights not dimmed for this). After the stage switch on Dec 8, a new temp-first rule lets the exhaust step up when the lights-on temperature is high in late flower (`flower_5_7`, `ripen`, `flush`), even if RH is low or VPD is high, as long as RH is at least 40% or the room air is not drier than the tent. A separate check stops VPD-low from voting the exhaust up at night when the VPD target cannot be reached inside the RH band. The lights-on RH cap for `flower_5_7` is 59% outside the treatment override.
- **Night dehumidifier as heat (4x4).** With lights off in `flower_5_7` and later, the dehumidifier is the primary night heat source and the heater is backup. The loop still writes only the port 4 humidity-high trigger, and the RH floor is at least the stage RH low. Settings are under `night_dehu` in `tentai_config.json`.
- **Temporary spider-mite treatment override (4x4).** `treatment_override` in `tentai_config.json` replaces the stage targets through `stages.effective_climate()` from Dec 8, 17:00 ET until it expires on Dec 19, 2026, 17:00 ET, without editing the stage. It raises the canopy fan floor, clamps the dehumidifier trigger range, and allows gradual dimming of the grow light (port 1, Schedule ON level) when the tent stays hot with the exhaust already high, never below 80% of the starting level, with automatic restore at lights-off and at expiry. Tests: `test_mites.py`.
- **Light level write fix (`acloud.py`).** In Schedule mode the cloud API silently ignored a light level change sent with the plain Schedule id list. `set_light` adds the ON-level id 18 (`[16,22,23,40,18]`), and the readback checks the level and that the mode and schedule times did not change. A failed light write disables dimming instead of retrying every cycle.
- **Manual tent modes.** `manual_modes.py` adds spray, release and work modes for the 4x4, started only from dashboard buttons (`dash/static/modes.js`, `/api/mode`). Modes are mutually exclusive, expire on their own, save and restore the previous fan and light levels, and survive a loop restart. `tools/climate_alert.py` alerts on RH problems during these modes. Tests: `test_modes.py`, `test_modes_alert.py`.
- **Heat escape (4x4).** When the temperature is at least 2 F above the top of the band (`heat_escape_f`), an exhaust step up may skip the minimum interval and reversal guards. Hourly caps and the other guards still apply.
- **2x2 floor release.** The floor release (fan 1 to 0 when RH is low) gained an in-cycle release watch, chaining after a floor return, release at night, an undo of a floor return made inside the light-flip quiet window, and a floor-return watch after a release-watch release. Settings are under `floor_release` in `tent2x2_config.json`.
- **Soil watering alerts.** Per-plant dry thresholds were reset from observed dryback, dry alerts are urgent, and unavailable or stuck probes send a quiet banner. `test_water_alert.py` and `test_tentalert_soil.py` joined the nightly test gate.

Public snapshot notes: `test_modes.py` starts from synthetic Home Assistant states instead of one live read, so it runs offline without a token. `stage_state.json` is included as a sample stage state because some tests read it. `tentstepin-src/vendor/` holds the MIT-licensed `const.py` from the AC Infinity Home Assistant integration that `acloud.py` imports.

## Evaluation plan

The retrospective comparison above is not a controlled test. The planned test is a set of 10 randomised day pairs per tent, with the stock controller Auto tuned to the same targets as the agent. The primary metric is lights-on mean absolute VPD miss from the target centre. The agent passes only if it wins at least 8 of 10 pairs **and** is at least 0.05 kPa better on average **and** there is no safety regression (RH over-cap minutes and temperature excursions). Early-stop rules and the day-by-day schedule are in `docs/AB_TEST_PLAN.md`.

Schedule, not started:

- 4x4 starts after the Dec 8, 2026 late-flower stage switch (targets RH 52–56%, VPD 1.3–1.4).
- 2x2 starts after humidifier misting is fixed.

Results: pending.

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
| `loop.py`, `tent2x2.py`, `ctrl2x2.py`, `dehum.py`, `stages.py`, `tentai_lock.py` | Control loops, 2x2 helpers, dehumidifier AI, stage targets, writer lock |
| `response_model.py`, `fit_response.py` | Learned response model and shadow policy comparison |
| `stage_io.py`, `corrections.py`, `listener.py`, `dash_cmd.py` | Stage state, phone corrections, HA event listener, dashboard commands |
| `dash/` | Web dashboard and phone page |
| `tools/` | Ingest, nightly pipeline, sampling, weather, watering alerts, backups, helpers |
| `pi/`, `bridge/` | Raspberry Pi watchdog, backup, autopilot, BLE relay, systemd units |
| `tentalert-src/` | Watchdog mesh script and unit files |
| `config.example/` | What you need to configure; no secrets are stored here |
| `test_*.py`, `run_tests.sh` | Unit tests |
| `STAGE_TARGETS.md`, `STAGES_API.md`, `ROADMAP.md` | Target ranges with sources, stage state API, roadmap notes |
| `eval/` | Agent vs controller analysis and the Dec 6 2x2 control-fix backtest |
| `docs/AB_TEST_PLAN.md` | Interleaved A/B test plan (results pending) |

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
