# Tent agent vs AC Infinity controller alone (read-only analysis, 2026-12-06)

Data: ~/tentai/history/full/tent_{4x4,2x2}_full.csv (rows to 2026-12-06 03:30 ET), decisions*.csv, live.log (dated by midnight rollover, checked against the 2026-11-28 15:23:53 "apply mode ENABLED" line and the LOCK timestamps), DEVLOG.md.
Script: analyze.py (needs pandas; ran on the box, inputs copied here). Independent re-computation of the headline rows by a second script (xcheck.py, written by the Grok API helper) matched exactly for every controller-only row and the 4x4 E4 row; the 2x2 agent rows differ by under 0.3 points because my version drops minutes where the loop was not live.

## Verdict
UNCLEAR, and not the big win that the earlier 90% claim implied. The data does not show the agent measurably better at holding VPD overall.
- 4x4, lights on, VPD within 1.2 +/- 0.15: controller-only 30.6% (17 lit days) vs agent 46.5% (5.8 lit days). Mean absolute miss from 1.2 is the same (0.239 vs 0.246 kPa). Mean VPD 1.437 vs 1.421. The agent's 15 point edge comes almost entirely from its last 31 hours (E4, 79.1%, MAD 0.090); in its first 3 days it was worse than the controller (E1: 26.5%, MAD 0.361).
- 4x4, lights off: controller-only 87.1% vs agent 57.6% (agent worse; E4 alone 96.2%).
- 2x2, lights on, VPD within 1.0 +/- 0.15 (temperature-corrected, as the AI sees it): controller-only 49.2% (19.3 days) vs agent 23.9% (5.9 days). Agent worse in all three of its eras (26.5 / 23.4 / 19.8%). Covariate-standardised gap -24 points, 95% interval -38 to -13.
- 2x2, lights off: controller-only 38.6% vs agent 57.3%; this is the one clear VPD gain, but it fades to 19.8% in the newest era.
- Where the agent is clearly different: temperature. Lit-time temperature inside the stage band: 4x4 62% vs 37%, 2x2 73% vs 0.7%. It also changes devices about 20x less (4x4 exhaust 15 vs 282 speed changes/day, 2x2 fan 18.5 vs 225/day). But night-time temperature in band is worse (4x4 41.5% vs 69.9%; 2x2 7.7% vs 49.9%) and RH over the cap is more frequent (4x4 28 vs 0.06 min/day; 2x2 41 vs 6 min/day).
So: it moves the tents toward the temperature targets and is calmer, but on the metric that matters here (VPD vs target) it is not shown to beat the controller, and on the 2x2 lit VPD it looks worse. The 65% figure (4x4, since Dec 4 9 PM) is real but it is the best 31 hours, not representative of the full run, and has no like-for-like controller comparison.

## Regime timeline (ET)
4x4 (12/12 lights 17:00-05:00 since the Nov 10-11 flip; lights column is broken Nov 27 17:00-Nov 29, schedule used instead):
- CTRL_ONLY: Nov 11 00:00 to Nov 28 12:12. Port 2 on the controller's own Auto (changed speed 282 times/day). Before Nov 11 the tent ran 18/6, excluded.
- TRANSITION (excluded, 3 h): Nov 28 12:13-15:23. Port 2 moved to fixed On by a phone-approved suggestion, no agent writes.
- AGENT: apply mode live from Nov 28 15:24 (first write p2 6->5), p2 on fixed On and written by the loop. Splits: Nov 28 15:24 to Dec 1 17:12 and Dec 3 11:10 to now. Loop-not-live minutes (HA down, reboots) are labelled STALE_HOLD and excluded (under 1% of the agent era).
- CTRL_P2_AUTO (inside the agent era): Dec 1 17:13 to Dec 3 11:09. Port 2 handed back to the controller Auto (82F / 65% RH triggers) as the standalone fallback, the loop held p2 and only managed port 5. This is the only same-weather-period controller exhaust window: 1.9 lit days.
- Agent eras for target/hardware changes: E1 to Dec 2 19:55 (VPD 1.0-1.4), E2 to Dec 4 13:53 (RH 45-55, VPD 1.1-1.6/1.7/1.5), E3 to Dec 4 20:47 (dehumidifier back from Dec 4 13:53, dehumidifier trigger AI from 14:07), E4 from Dec 4 20:47 (VPD 1.1-1.3, RH 55-65; Owner set port 2 7 -> 4 by hand at that time).
2x2 (lights 05:00-23:00):
- CTRL_EARLY_HUMID Oct 30 - Nov 7 (RH 69%, VPD 0.83; different set-up, excluded), CTRL_ONLY Nov 8 00:00 to Nov 28 17:03, TRANSITION Nov 28 17:04 to Nov 29 12:26 (fan AI on, humidifier AI paused 22:10 on Nov 28 after failed writes, both cleared 12:26, excluded), AGENT from Nov 29 12:27 (live-loop minutes only; 621 min labelled STALE_HOLD). Eras: E1 to Dec 2 12:40 (VPD 0.8-1.1), E2 to Dec 4 11:09 (0.9-1.1), E3 from Dec 4 11:09 (humidifier stop raised, park VPD at 1.0).
- Pauses and outages: Nov 28 18:46-18:57 fan pause; Nov 28 22:10 to Nov 29 12:26 humidifier pause; HA down Nov 28 19:12-19:28 / 21:23, Nov 29 15:31 / 16:27 / 20:16, Dec 1 16:28-16:44 and 18:39-18:48, Dec 2 10:54-11:02, Dec 3 10:21-11:09. The 4x4 "paused 15 min from dashboard" lines were resumed in the same second (no effect).
- Dehumidifier: the cloud log shows port 4 at zero from about Oct 3 until Dec 4 13:53 (when Owner put it back on Auto trigger 58), so it was out for about two months, not only Nov 30 - Dec 1. It is in the data for just the last 1.6 lit days of the 4x4 agent era.

## Key metrics (VPD yardstick: 4x4 centre 1.2, 2x2 centre 1.0, same for every regime; 2x2 uses T-1.5F as the AI does)
Lit:
| tent | regime | lit days | mean VPD | miss (kPa) | within +/-0.10 | +/-0.15 | +/-0.20 | above band | temp in band | RH>cap min | room F | outdoor F |
| 4x4 | controller only | 17.1 | 1.437 | 0.239 | 19.7 | 30.6 | 43.7 | 69.4 | 37.0 | 1 | 72.8 | 46.0 |
| 4x4 | agent (all) | 5.8 | 1.421 | 0.246 | 33.1 | 46.5 | 57.3 | 50.8 | 62.1 | 144 | 74.5 | 47.4 |
| 4x4 | agent E1 / E2 / E3 / E4 | 2.9 / 1.0 / 0.3 / 1.6 | 1.52 / 1.31 / 1.49 / 1.29 | .361 / .143 / .290 / .090 | 17/50/0/59 | 26.5/67.2/3.1/79.1 | 37/75/11/93 | 68/33/97/21 | 50/55/83/85 | 126/18/0/0 | | |
| 4x4 | controller Auto p2, agent era | 1.9 | 1.367 | 0.216 | 35.6 | 58.5 | 70.2 | 39.7 | 60.5 | 1 | 72.9 | 36.9 |
| 2x2 | controller only | 19.3 | 1.099 | 0.160 | 32.0 | 49.2 | 67.3 | 44.0 | 0.7 | 100 | 72.0 | 49.9 |
| 2x2 | agent (all) | 5.9 | 1.257 | 0.274 | 16.3 | 23.9 | 30.6 | 75.7 | 73.2 | 217 | 73.3 | 49.4 |
| 2x2 | agent E1 / E2 / E3 | 2.8 / 1.5 / 1.7 | 1.26 / 1.26 / 1.25 | .281 / .287 / .251 | 20/17/9 | 26.5/23.4/19.8 | 30/29/33 | 73/75/80 | 63/64/98 | 116/82/19 | | |
Dark:
| 4x4 | controller only | 17.0 | 1.228 | 0.075 | 79.9 | 87.1 | 89.2 | 12.6 | 69.9 | 0 | 71.5 | 49.4 |
| 4x4 | agent (all) | 5.5 | 1.268 | 0.150 | 38.4 | 57.6 | 70.3 | 32.5 | 41.5 | 15 | 72.7 | 51.2 |
| 4x4 | agent E1 / E2 / E4 | 3.0 / 1.2 / 1.0 | 1.39 / 1.06 / 1.17 | .189 / .141 / .053 | 15/54/88 | 42.9/58.6/96.2 | 62/60/100 | 57/0/0 | 37/71/18 | 0/15/0 | | |
| 2x2 | controller only | 19.8 | 1.160 | 0.188 | 29.0 | 38.6 | 49.7 | 58.8 | 49.9 | 22 | 72.3 | 44.2 |
| 2x2 | agent (all) | 6.6 | 0.884 | 0.131 | 40.4 | 57.3 | 75.6 | 1.3 | 7.7 | 37 | 74.0 | 43.5 |
| 2x2 | agent E1 / E2 / E3 | 2.9 / 2.0 / 1.8 | 0.92 / 0.90 / 0.81 | .099 / .121 / .196 | 53/47/12 | 84.3/51.4/19.8 | 97/74/43 | 14 low/47 low/79 low | 2/4/20 | 10/15/12 | | |
Dark "above band" for the 2x2 is mostly "below band" (VPD too low) in the agent era.
Other: percent of lit time within the AI's own target at that time (agent only): 4x4 E1 36.9, E2 96.0, E3 81.9, E4 64.3; 2x2 E1 23.3, E2 17.4, E3 9.1. Targets moved four times on the 4x4 in eight days, so this self-score is not comparable across eras.
Activity: 4x4 loop made 97 writes in 7.8 days (about 4.5% of its 2,171 five-minute apply cycles; since Dec 4 20:47 only 19 writes in 432 cycles, plus 3 dehumidifier-trigger writes). 2x2 loop made 476 writes (fan and humidifier).
Night RH rise after lights-off (peak in first 2 h minus the 15 min before, 5 min smoothing): 4x4 agent 80% of 5 nights rose 3+ points (median 4.0) vs controller 33% of 18 nights (median 2.5); 2x2 agent 6 of 6 nights (median 7.4, three never came back down to half before morning) vs controller 32% of 19 (median 2.4). Counts are small.
Cycling per day: 4x4 exhaust 281.6 (controller Auto) vs 15.3 (agent fixed levels), heater (controller-run both ways) 174.5 vs 30.2; 2x2 fan 224.7 vs 18.5, humidifier mist level 57.5 changes/day under the agent (no pre-agent log).

## Confounders handled, and not
- Weather and room temperature: block-level matching and a regression exist (comparisons.csv) but there are only 6 lit agent blocks per tent (2 in E4), so intervals are very wide (4x4 lit, +/-0.15: raw difference +14 points, 95% interval -14 to +40). A covariate-standardised comparison (outdoor temp x room temp strata, standardised_comparison.csv) gives 4x4 lit +20 points (-3 to +44), E4 +42 (22 to 71, but only 2 agent days, so that interval is not trustworthy), 2x2 lit -24 (-38 to -13, 7 agent days).
- Not controlled: plant stage and size (controller days are about flower day 1-18, agent days about 18-26), four target changes on the 4x4, the dehumidifier returning Dec 4, Owner's manual port 2 change at Dec 4 20:47, an unknown controller Auto set-up before Nov 28 (Auto range and triggers were not logged; the Dec 1 triggers 82F/65% were different), the tent temperature on the 2x2 rising about 5F in the agent era for reasons not in the logs (humidifier capacity and warmer room are candidates), and unlogged manual humidifier use on the 2x2 before Nov 28.
- Data gaps: 2x2 sensor dropouts (up to 14% of minutes missing on some days) and the 4x4 Nov 27 outage are excluded, not filled.
- The controller-only baseline was never tuned to the targets the agent was given. Beating or losing to an untuned controller is not the same as beating a well-tuned one.

## Reconciliation with the README numbers
- 4x4 lit VPD 1.1-1.3 since Dec 4 21:00: 65.0%, mean 1.288 (README 65%, 1.29) exact.
- 4x4 lit last 7 days: 32.7% / 1.427 for a window ending Dec 6 00:00; 33.9% / 1.436 ending at the table end 03:30 (README 32%, 1.43). Within about 1 point; the exact figure depends on the cut-off time.
- 2x2 VPD 0.9-1.1, lit only, last 7 days: 17.0% on the stored (raw) VPD, 17.3% with the temperature correction (README 16%). All hours: 24.4%. Since Dec 4 21:00 only 8.2-9.8%.
The earlier 90%+ claim cannot be reproduced from any of these windows.

## Interleaved A/B plan (for Owner to approve; nothing started)
Why: the old data cannot separate the agent from targets, hardware, weather and plant growth. Day-to-day spread is large (4x4 lit daily in-band share has an SD of about 30 points; 2x2 about 18), so 10 AI days vs 10 controller days can only detect big effects (roughly 30 points on 4x4, 18 points on 2x2, or 0.14 kPa on 4x4 miss).
Design: 10 randomised pairs per tent (20 days, 4x4 days start at 17:00 lights-on, 2x2 days at 05:00): within each pair of consecutive days a coin flip decides which day is AI and which is controller-only. Independent coin flips per tent.
- AI day: the loop runs as now. Controller day: AI loop paused for that tent (pause at the day start), port 2 on controller Auto (and on the 2x2 the fan on its controller setting, humidifier on a fixed agreed level or off, same on every controller day). Owner agrees the controller Auto settings in advance so the baseline is tuned to the same targets; both arms use identical targets and no one touches any setpoint, target, hardware or plant-care routine except for safety.
- Exclude the first 90 minutes after each switch. Log outdoor weather and room temp every day.
- Primary metric: lit-time mean absolute VPD miss from the target centre (4x4 1.2, 2x2 1.0), one number per day. Secondary: share within +/-0.15, temp in band, RH over cap minutes, night RH rise, device changes per day.
- Pass rule: the AI is judged better if it wins at least 8 of 10 pairs on the primary metric (one-sided sign test p = 0.055) and the mean paired improvement is at least 0.05 kPa, with no safety regression (RH-over-cap minutes and out-of-band temperature minutes no more than 25% higher than on controller days, and no alert-level event on an AI day that the controller day did not have). Fail rule: the controller wins 8 or more pairs, then stop using the AI for that tent's VPD and keep it as a watchdog. Anything between is "no detectable difference": choose on simplicity, and extend by 5 pairs only if Owner wants.
- Stop early at any time on a safety trigger (tentalert urgent, RH over cap for 60 min, temperature outside the tentalert safe range, 4x4 69-82F / 2x2 64-82F), mark that day void, and do not count it for either arm.
- Cost: 20 days; the plants' normal growth stays the same across arms since days alternate. Expected spread of pair differences in the logs is large, so treat a result below the detectable sizes above as inconclusive.
