# Interleaved A/B test plan: agent vs stock controller

Status: **planned, not started**. Results section is pending. This supersedes the shorter draft at the end of `eval/agent_vs_controller_2026-12-06/REPORT.md`.

The retrospective comparison in that report cannot separate the agent from target changes, hardware changes, weather, and plant growth. Day-to-day spread is large (about 30 points of lights-on in-band share on the 4x4, about 18 on the 2x2), so even 10 pairs can only detect a fairly big effect.

## Design

- 10 randomised day pairs per tent (20 days once a tent starts).
- 4x4 days start at 5:00 PM ET (lights on). 2x2 days start at 5:00 AM ET (lights on).
- Within each pair of consecutive days, a coin flip decides which day is the agent and which is the controller. The flips are independent per tent and are fixed before the first day of that tent's run.
- **Agent day:** the loop runs as it does now.
- **Controller day:** that tent's AI loop is paused at the day start. The 4x4 inline fan (port 2) is on controller Auto, and the 2x2 fan is on its controller setting. The 2x2 humidifier is on a fixed agreed level or off, the same on every controller day. Auto settings are agreed in advance and tuned to the same climate targets the agent is using.
- Both arms use identical targets. No one changes a setpoint, target, piece of hardware, or plant-care routine during the run except for safety.
- The first 90 minutes after each switch are excluded.
- Outdoor weather and room temperature are logged every day (Open-Meteo is already in the history pipeline).

## Primary metric

Lights-on mean absolute VPD miss from the target centre, one number per day.

- 4x4 after the late-flower switch: centre 1.35 kPa (band 1.3 to 1.4).
- 2x2: centre 1.0 kPa (band 0.9 to 1.1).
- If a target is changed mid-test, that change voids the current pair and the test pauses until the owner decides whether to restart.

Secondary metrics, reported but not used in the pass rule: share of lights-on minutes within ±0.15 kPa of the centre, temperature in the stage band, RH over-cap minutes, night RH rise after lights off, and device changes per day.

## Pass, fail, and inconclusive

The agent is judged better on a tent only if all of the following hold:

1. It wins at least 8 of 10 pairs on the primary metric (one-sided sign test p = 0.055).
2. The mean paired improvement is at least 0.05 kPa (lower miss).
3. There is no safety regression: RH over-cap minutes and out-of-band temperature minutes are no more than 25% higher than on controller days, and no alert-level event occurs on an agent day that the paired controller day did not have.

Fail: the controller wins 8 or more pairs. Then stop using the agent for that tent's VPD control and keep it as a watchdog only.

Anything in between is "no detectable difference." Choose on simplicity (the stock controller is simpler). Extend by 5 pairs only if the owner wants to.

## Early stop and void days

Stop the test for that tent immediately, mark the current day void, and do not count it for either arm, if any of the following happen:

- A tentalert urgent event.
- RH over the cap for 60 continuous minutes.
- Temperature outside the tentalert safe range (4x4 69–82 F, 2x2 64–82 F).
- A sensor or Home Assistant outage long enough that the day's lights-on record is not usable.
- Any manual setpoint, target, or hardware change other than the planned arm switch.

A voided day is replaced by a new day in the same arm, still inside its pair, or the pair is restarted. Safety comes first; the test is not more important than the plants.

## Schedule

Nothing has started.

| Tent | When it starts | Notes |
|---|---|---|
| 4x4 | After the late-flower stage switch on Mon Dec 8, 2026 | Targets from that switch: RH 52–56%, VPD 1.3–1.4, nights 66–70 F. Lights are not dimmed. About 20 calendar days once started. |
| 2x2 | After humidifier misting is fixed | Pulses in the Dec 1–6 logs and a Dec 6 test had no measurable effect on tent RH. Starting an A/B test before misting works would mostly compare two fan policies. |

Cost: 20 days per tent after that tent's start gate. Growth continues on both arms because days alternate.

## Results

Pending. No A/B days have been run. The retrospective numbers in `eval/agent_vs_controller_2026-12-06/` are not a substitute for this test.
