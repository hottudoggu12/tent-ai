# 2x2 ctrlfix backtest (2026-12-06, Grok)
Window: Nov 29 12:27 -> Dec 6 03:30 ET (agent era, 6.6 days), minute data from history/full/tent_2x2_full.csv.
Method: model-based replay (bt/sim.py). The REAL decide / coordinate_fan / check_limit code of the old and new
tent2x2.py runs every 5 min on simulated readings. Plant model fitted from the logs: fan 0 -> RH +20.3*(1-exp(-t/12.8))
(fits +11 @10 min, +14 @15 min, 51 episodes), T +1.6F (tau 15); back at fan 1 the RH excess decays with tau 3 min;
fan 2 -> RH -5 (tau 5), T -0.4F (tau 20). Baseline = logged fan-1 data (fan-0/2 stretches + 10 min interpolated with
resampled sensor noise). Humidifier pulses given zero effect (matches Dec 1-6 logs and the Dec 6 09:49 test).
Validation: the OLD-code replay reproduces the logged run within a few points (lit VPD +/-0.15 27.4% vs 23.7% logged,
lit RH>70 43.7 vs 36.6 min/day, fan at 0 27.7% vs 21.9% of lit time, 25 vs 19 fan changes/day).

| metric (VPD centre 1.0, corrected T) | logged | old code (replay) | new code (replay) |
|---|---|---|---|
| lit VPD within +/-0.15 | 23.7% | 27.4% | 22.8% |
| lit mean abs VPD miss | 0.274 | 0.244 | 0.260 |
| lit RH>70 min/day (single 1-min readings) | 36.6 | 43.7 | 9.1 |
| lit RH>70 min/day (5-min median) | 31.4 | 33.4 | 2.9 |
| dark RH>70 min/day | 6.0 | 5.6 | 0.8 |
| dark VPD within +/-0.15 | 57.4% | 58.8% | 61.4% |
| lit temp in band 75-80 | 80.3% | 80.9% | 79.4% |
| dark temp in band 70-74 | 9.7% | 10.7% | 9.8% |
| fan changes/day | 18.7 | 25.2 | 35.2 |
Parameter sweep (sweep.sh / sweep2.sh): no fan-only setting beats the old lit VPD share without returning the RH>70
minutes; raising the cap to 72 (not deployed, needs Owner) only reached 29.6% lit in-band with 39.9 min/day over 70.
