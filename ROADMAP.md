# Advanced tent AI roadmap

Goal: go from today's fan micro-adjust loop to a grow-stage controller that can, with
hard safety limits and your approval at each stage change, take a plant from seed or
clone through finish. Light control, cameras, and irrigation are later phases. Nothing
in this file changes a device by itself.

## What the history already shows (4x4 AI+)

Cloud data covers **2026-03-30 18:31 ET through 2026-11-28 19:32 ET**: 244 days of
1-minute rows (348,235 points). That lines up with the controller being set up the
day it was delivered. Only 30 March is a partial day. There are 92 gaps longer than
5 minutes; the longest is 227 minutes on 4 August 02:00–05:47 ET. Everything else is
essentially complete.

Observed range: **66.5–87.4 F** and **34–76% RH**. Both ends are outside the current
targets (night 70–72 F, day 76–80 F, RH 50–55), so the safety layer has real work to do.

Exhaust effect, measured on every ±1 or larger port 2 step in the log:

- 15 minutes after exhaust **up**: temperature about unchanged (median 0 F), RH slightly down.
- 15 minutes after exhaust **down**: temperature median **+0.1 F**, RH a little up.
- At 30 minutes the humidity effect is a bit larger (mean about **-0.2** RH after up,
  **+0.3** after down).

So the tent responds in **15–30 minutes**, which matches the 12-minute gap between
auto fan steps. The average step is small, so the AI should keep making **one-notch**
moves and then wait to see the trend, which is what it does now.

**Over-venting is recent.** Minutes where the lights were off, the heater was at 6 or
higher, exhaust was at 6 or higher, and tent temp was under 70 F: **268 minutes, all
since 1 November**. That is the same pattern as today: the heater cannot keep up when
exhaust is cranked at night. The new controller should keep treating "heater on +
temp falling + high exhaust" as a reason to step exhaust down, not up.

The current photoperiod in the last week is clean: lights on **17:00–05:00 ET**, off
the rest of the day. Port 1 already spent time at intermediate speeds (not only 0 and
10), so the stock controller already ramps somewhat. We still should not let the AI
write port 1 until you explicitly allow it.

The 2x2 Controller 69 is Bluetooth-only and is **not** on the cloud account. Home
Assistant only has it since **16:42 ET today**. Older 2x2 history has to be exported
from the app while you are next to that tent.

## Stage machine (calendar + plant signals)

A single grow-stage state machine, one active stage at a time. The AI may **propose**
a stage change; you approve it until we have proven it on a full run. Hard climate
limits still apply even if a stage is wrong.

| Stage | Day temp | Night temp | RH | VPD | Photoperiod | DLI / notes | CO2 |
|---|---|---|---|---|---|---|---|
| Seedling / clone | 75–78 F | 72–75 F | 65–75% | 0.6–0.9 | 18/6 or 24/0 | low PPFD, long soft ramps | ambient |
| Veg | 76–80 F | 70–74 F | 55–65% | 0.9–1.2 | 18/6 | raise DLI over 1–2 weeks | 400–800 ppm if sealed |
| Transition (7–10 days) | 76–80 F | 70–72 F | 50–60% | 1.0–1.3 | stretch 18/6 down to 12/12 | hold or slight DLI drop | 800–1000 |
| Flower weeks 1–4 | 76–80 F | 68–72 F | 50–55% | 1.2–1.4 | 12/12 | full DLI, smooth sunrise/sunset | 800–1200 |
| Flower weeks 5–7 | 74–78 F | 66–70 F | 45–50% | 1.3–1.5 | 12/12 | watch density / mold | 800–1000 |
| Ripen / fade | 72–76 F | 64–68 F | 45–50% | 1.3–1.5 | 12/12, maybe 11/13 late | taper DLI | back to ambient |
| Flush / dark (optional) | as ripen | as ripen | 45–50% | 1.2–1.4 | off or short | lights out only with your OK | ambient |

Numbers are starting defaults, then tuned from this tent's logs and from plant
signals as those sensors arrive. The 4x4 current targets (day 76–80 F, night 70–72 F,
RH 50–55, VPD 1.2–1.4, 17:00–05:00) already match mid flower.

A stage change looks at **calendar time in stage**, plus (when available) canopy size,
internode stretch, pistil / trichome cues from the camera, transpiration response, and
substrate dry-back. Calendar alone is the fallback. You approve the jump until the
"trusted autonomy" phase.

## Light ramps (needs your OK to write port 1)

Port 1 is still **forbidden** for AI writes. When you want light control, the plan is:

- A DLI target per stage, delivered as a PPFD schedule (sunrise ramp, plateau, sunset ramp).
- 20–45 minute ramps, longer for seedlings. No instant 0-to-10.
- Same quiet window after a photoperiod flip that fans already use (20 minutes).
- A hard cap on PPFD/DLI and a "lights out" fail-safe if canopy temp is too high.
- The existing 17:00–05:00 clock stays the source of truth until a stage change moves it,
  and only after you approve that change.

## Plant signals (in order of usefulness vs cost)

1. **What we already have:** probe temp / RH / VPD, CO2 + light, port speeds, heater duty,
   8 months of 1-minute history, and the 2x2 BLE feed in Home Assistant (from today).
2. **Camera (TASK, later):** canopy coverage, leaf color, stretch, flower set, obvious
   stress. Used as a *signal*, not as a direct actuator. Still needs your review early on.
3. **Leaf IR** (one or two MLX90614 / similar, ~$15–30): leaf-to-air delta, better VPD.
4. **Substrate moisture** (see irrigation). Optionally EC / pH.
5. **Pot weight / load cells** (~$20–40 per pot): dry-back and irrigation volume.
6. **Transpiration proxy:** how fast RH rises when exhaust is held, already computable
   from the history and the live loop.

## Irrigation (hardware, later phase)

The AI should not run a pump until sensors and a leak fail-safe exist. Rough parts cost
for a 4x4 with 4–6 pots, ESPHome or Zigbee, no brand-name controller required:

- Capacitive soil moisture, 4–6 probes, ESPHome or Zigbee: **$40–80**
- Peristaltic or small dosing pump plus a dry-contact/SSR relay on ESPHome: **$25–70**
- Reservoir, tubing, drip stakes: **$20–40**
- Optional leak sensor (Zigbee water leak, already HA-friendly): **$15–25**
- Optional pot load cells: **$80–200**
- Optional in-line or pot EC/pH: **$80–250**

Total for a solid first irrigation setup: about **$100–200** without EC/pH, **$250–450**
with weight and EC/pH. Control stays in Home Assistant (ESPHome/Zigbee). The tent AI only
requests a dose; HA enforces max runtime, max daily volume, and "no pump if leak or
sensor stale."

Do not hook this to the 2x2 humidifier path. That tent already has its own dead-man and
RH cap automations, and the humidifier should stay off-limits to the AI.

## Safety architecture

Already in place and must stay above the "smart" layer:

- Hard limits on fan writes: ports 2 and 5 only, one step, bounds 2–8 and 1–6, never off,
  12-minute spacing, hourly caps, no moves in the 20 minutes after a 05:00/17:00 flip,
  CO2 air-exchange floor, sanity rules (no exhaust up when RH is already low or temp is
  at the night floor).
- Ports 1, 3, 4, and 6 are never written. The heater is read-only.
- Watchdog: night below 70 F or above 82 F, urgent push, only move fans toward the safe
  default when that direction is actually safe.
- Stale probe or HA unreachable: hold and alert.
- Phone Undo / Pause (1 hour) and `tentpause` / `tentresume`.
- HA automations (including the 2x2 humidifier dead-man and RH cap) remain independent.

New rules as features unlock:

- Stage changes and photoperiod changes require your approval until you turn that off.
- Light writes (port 1) stay locked until you explicitly allow them.
- Irrigation: max dose, max daily volume, leak trip, stale moisture sensor, pump timeout.
- A "human is in the loop" heartbeat for full seed-to-finish runs (pause if you have not
  checked in for a set number of days).

## Phases and what to buy

**Phase 0 — now (done or in progress).** HA safety alerts, suggest-then-apply fan loop,
history logging, 8 months of cloud data, live console. No purchase.

**Phase 1 — smarter climate, still fans only (done, 28 Nov 2026).** Fitted the 15–30 minute
response (20 min settle/cooldown) and the night over-venting rule into the deterministic
controller. Manual grow-stage setting via `tentstage` and config (HA input_select not
present, so not added). Fan range is now 0–10 on the 2x2 exhaust and 4x4 ports 2 and 5
(4x4 max still 8 / 6; ports 1, 3, 4, 6 never written). RH-cap and hot-watchdog still force
the fan up; stale/pause fallback lifts a fan at 0 to a safe idle. Retrain thresholds after
another few weeks of the auto loop. No purchase.

**Phase 2 — official stage machine.** Calendar plus the current sensors, with approval
cards for stage changes. Optional: a cheap leaf IR sensor ($15–30) if we want better VPD.

**Phase 3 — lights, only after you say port 1 is allowed.** Software ramps and DLI
targets. No new hardware if the AI+ light sensor is good enough; add a quantum sensor
later only if DLI estimates look off (~$50–150).

**Phase 4 — plant signals.** The camera plan (TASK). Maybe a second angle. Software to
turn frames into features (canopy fill, color, stretch), not into unsupervised actions.

**Phase 5 — irrigation.** Buy the $100–200 moisture + pump + leak kit (or the fuller
$250–450 kit). Run weeks in "suggest a dose" mode before any auto watering.

**Phase 6 — seed-to-finish autonomy.** Only after a full run where the AI proposed every
stage and irrigation change and you mostly agreed. Then you can loosen approvals, still
keeping hard limits, leak/stale fail-safes, and a check-in heartbeat.

The 2x2 can follow the same safety pattern once we have a real history export from the
app and you want it under the same stage machine. Until then it stays on its current
HA automations and the Bluetooth MQTT feed.
