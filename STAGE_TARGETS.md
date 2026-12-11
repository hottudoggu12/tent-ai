# Stage climate targets

Source of the numbers the 4x4 and 2x2 tent AIs use when a named grow stage is selected. Stage still selects climate targets only. Photoperiod, PPFD/DLI, and CO2 are documented here for reference; the AIs do not change lights (4x4 port 1 stays read-only) or a CO2 controller.

**Book:** Ernest Small, *Cannabis: A Complete Guide*, CRC Press / Taylor & Francis, 2017, ISBN 978-1-4987-6163-5. Page numbers below are the printed book pages.

**Online cross-checks:** Chandra et al. 2008 and 2011 (University of Mississippi photosynthesis papers); Fluence commercial lighting guides; Resource Innovation Institute, *Automation & Controls for Cannabis Cultivation* (Schimelpfenig, 2021); common horticultural VPD practice (HVAC Engineering Canada; GrowScope, 2026).

The 4x4 is in early flower (`flower_1_4`) with the dehumidifier (port 4) out for warranty. `no_dehum: true` in `tentai_config.json` keeps the early-flower RH high at 60% and the emergency cap at 65%, so about 60–62% RH is not treated as an emergency and the exhaust is not forced into pointless high venting that would drop temperature. A fan at 0 still vents if RH goes over the cap. Later flower stays stricter because dense buds mold more easily. The 2x2 is a permanent veg/mother/starting tent and always uses the tuned bands in `tent2x2_config.json` (RH 62–70, VPD 0.9–1.1, hard cap 70, mist stop 69, pulse ceiling 66), not the generic veg table. Humidifier `safe_target` remains 50.

## What the controller uses

| Stage | Day °F | Night °F | RH % | VPD kPa | Emergency RH cap | Photoperiod (not written) |
| --- | ---: | ---: | ---: | ---: | ---: | --- |
| seedling | 75–78 | 72–75 | 65–75 | 0.4–0.8 | 78 (high + 3) | 18/6 (or 18–24) |
| veg | 76–80 | 70–74 | 55–65 | 0.8–1.2 | 68 | 18/6 (or 18–24) |
| transition | 76–80 | 70–72 | 50–60 | 1.0–1.3 | 65 with no_dehum (else 63) | Flip toward 12/12 |
| flower_1_4 | 76–80 | 70–72 | 45–55 | 1.1–1.7 | **65** | 12/12 |
| flower_5_7 | 74–78 | 66–70 | 52–56 | 1.3–1.4 | 59 (high + 3, not loosened) | 12/12 |
| ripen | 72–76 | 64–68 | 45–50 | 1.3–1.5 | 53 | 12/12 |
| flush | 72–76 | 64–68 | 45–50 | 1.2–1.4 | 53 | 12/12 or dark (optional) |
| 2x2 veg (permanent) | 75–80 | 70–74 | 62–70 | 0.9–1.1 | 70 (config; mist stop 69, pulse ceiling 66) | 05:00–23:00 (18/6) |

Temperatures on the 4x4 `flower_1_4` row are the live tent bands, kept on purpose (see disagreements).

On 2026-12-04 the live VPD high was widened from 1.6 to 1.7 on `flower_1_4` and from 1.5 to 1.7 on `flower_5_7` (Owner approved the Dec 3 offer). On 2026-12-05 Owner chose late-flower (`flower_5_7`) targets of 52–56% RH and VPD 1.3–1.4, lights not dimmed, replacing the old 45–50% / 1.3–1.5 plan; that is live in `stages.py` as of 2026-12-06 but the stage itself is not switched until he approves it (planned Dec 8). This is still under the 2026-12-04 flower VPD ceiling of 1.5. Night temperature stays 66–70F. RH on the `flower_1_4` row here is a stale 45–55 note; the live early-flower band is 55–65 / VPD 1.1–1.3 (2026-12-04 20:50). `ripen` and `flush` bands are unchanged.

On 2026-12-04 the 2x2 mist stop was raised from 65 to 69 and the pulse ceiling (up_rh_ceiling) from 61 to 66, still under the unchanged 70% hard cap, so the humidifier can keep pulsing toward VPD 1.0 at typical day temps. The VPD band was already 0.9–1.1 and the RH band already 62–70 (retuned 2026-12-02).


## Lighting and CO2 (reference only)

| Stage | PPFD µmol/m²/s | DLI mol/m²/day | CO2 ppm |
| --- | --- | --- | --- |
| seedling / clone | 100–300 (Fluence) | 15–20 (RII 2021) | ambient, or up to ~800 if enriching |
| veg / mother | 400–600 (Fluence) | 20–40 (RII 2021) | 800–1200 if enriching (see CO2 note) |
| flower | 600+ starting point (Fluence); raise only after acclimation | 25–50 (RII 2021) | 800–1200 if enriching; often tapered late |

The 4x4 already runs a 12-hour photoperiod (17:00–05:00). That matches the book. Do not change port 1 unless Owner explicitly allows it.

## Book takeaways (with pages)

- **Photoperiod.** Vegetative or mother plants are typically held at 18 hours of light (p. 355). Reducing light to a 12-hour day is almost universally recommended to induce flowering of marijuana strains; 12 hours is usually the minimum that still flowers those strains (p. 71).
- **Temperature.** Field and general cultivation: plants grow best between 14°C and 27°C (57–80°F); the warmer part of that range promotes growth. Optimal temperatures for photosynthesis are 25–30°C (77–86°F), depending on variety (p. 125). For indoor marijuana, Small says strains generally want at least 25°C and often perform best near 30°C daylight, but facilities are often kept cooler than that because cooling is expensive and high heat is hard on workers and mites (p. 359). The book does not give a night-temperature table.
- **Humidity.** Cuttings are generally raised at about 75% RH because the new roots cannot take up much water, and growers often mist until they are rooted (p. 359). Grow rooms and greenhouses easily go very humid; if that lasts, fungal infection is encouraged. Air exchange is essential to hold moderate humidity of about 50–60%, with fans for even conditions (p. 359). That 50–60% figure is a general grow-room range, not a late-flower number.
- **Mold.** Indica-type dense flowering tops hold moisture in high-humidity climates and can get bud mold from *Botrytis cinerea* and *Trichothecium roseum* (p. 125). That is why later flower and ripen stay drier (45–50% RH, cap 53) even while the dehumidifier is out.
- **Light intensity.** *C. sativa* is a full-sun plant; indoor intensity is usually the limit on yield. Chandra et al. (2008) reported benefit up to a photon flux of 1500 µmol/m²/s (p. 357). Cultivation guides cited in the book commonly recommend about 600 W/m² of HPS, with the lamps 30–60 cm above the canopy (p. 358). The book does not give DLI targets.
- **CO2.** Growth rate rises when CO2 is elevated (Chandra et al. 2011a). Some rooms raise CO2 to about four times ambient, around 1600 ppm (p. 360).
- **Cuttings environment, second mention.** On p. 356 the rooting protocol is described as moist, about 50% humidity, about 25°C, under diffused light. That 50% conflicts with the 75% in the humidity section on p. 359 (see below).

## Online cross-checks

- Chandra et al. 2008 (*Physiol. Mol. Biol. Plants*): photosynthesis peaked at 30°C and 1500 µmol/m²/s PPFD; those leaf measurements were made at 55 ± 5% RH, which sits inside the book's 50–60% moderate range. Elevated CO2 at 750 ppm already raised photosynthesis about 50% versus 350 ppm. This is the same paper the book cites for the 1500 µmol figure.
- Chandra et al. 2011a: about 38–48% more photosynthesis at 700 ppm CO2 versus ambient, at 25°C, 55% RH, and 700 PPFD. Chandra et al. 2011b: optimum temperature varies by variety, roughly 25–35°C (77–95°F).
- Fluence lighting guides: clones 100–300 µmol/m²/s on an 18–24 hour cycle; veg 400–600; flower starts at 600+ and is raised only after photoacclimation (high-PPFD rooms may later go much higher).
- Resource Innovation Institute 2021: indoor photoperiods 14–24 hours (clone/seedling), 18–24 (veg), 12 (flower); DLI about 15–20, 20–40, and 25–50 mol/m²/day respectively.
- VPD practice (not in the book): seedling/clone about 0.4–0.8 kPa; veg 0.8–1.2; early to mid flower 1.0–1.4; late flower 1.2–1.6, with a drier RH ceiling to protect buds. At this tent's 76–80°F day and 50–60% RH, VPD naturally lands around 1.1–1.5, which matches early flower practice.

## Disagreements (brief)

1. **Cuttings RH in the book.** p. 356 says about 50%; p. 359 says about 75%. Practice and the dedicated humidity section support 65–75% (our seedling band), not 50%.
2. **Day temperature.** The book often points at ~30°C (86°F) for indoor marijuana (p. 359) and 25–30°C for photosynthesis (p. 125). This tent already holds 76–80°F (about 24–27°C), which is in the book's "grow best" 14–27°C range and at the "at least 25°C" line, and it matches usual LED-tent practice (about 75–82°F). We are not raising the day target toward 86°F: cultivar optima vary (Chandra 2011b), warmer rooms are harder without a dehumidifier, and the live band is already stable.
3. **Night temperature.** The book does not specify a night drop. We keep the live 4x4 flower night band of 70–72°F (a small day/night drop, which is standard practice).
4. **CO2.** The book reports rooms at about 1600 ppm. Chandra's actual measurements already show large photosynthetic gains at 700–750 ppm. Typical enrichment practice is 800–1200 ppm, often tapered late in flower. 1600 ppm is a high-end observation, not a required target. Last 4x4 reading was about 674 ppm (near ambient). The AI still will not step exhaust down when CO2 is over 1000.
5. **1500 µmol PPFD.** That is a photosynthetic saturation point from Chandra 2008, not a starting canopy target. Fluence and RII recommend much lower light until plants are acclimated. Some high-PPFD LED rooms later go toward 1200–1800 µmol, which needs a harden-off period.
6. **No per-stage RH or VPD table in the book.** 50–60% is a general grow-room humidity (p. 359). Tightening to 45–50% in weeks 5–7 and ripen is based on the book's own bud-mold warning (p. 125) plus standard late-flower practice, not a printed stage table. VPD numbers come from horticultural practice, not from Small.

## How this applies to Owner's 4x4 right now

Early-flower RH around 60–62% is at the top of the book's 50–60% moderate grow-room range and of common early-flower practice. It is not ideal forever, and it will be harder to hold both temperature and RH without the dehumidifier, but it is not a mold emergency in weeks 1–4 the way the same RH would be in late flower. The previous cap of 58 was treating 61% as an emergency vent, which would have pushed exhaust up and dropped temperature for little gain. The emergency cap is now 65%. RH just above 60% can still earn a normal +1 exhaust step after the 20-minute settle, but only if the temperature floor allows it. Over-cap venting from a fan at 0 is unchanged once RH is truly high (over 65% now, or over 59% in late flower). When the dehumidifier is back, set `"no_dehum": false` in `tentai_config.json` if you want to revisit a tighter early-flower band (for example 50–55).

## Dehumidifier trigger (added 2026-12-04)

With `no_dehum` false the loop steers only the port 4 controller humidity-high trigger, between (stage RH high - 5) and the stage RH high, clamped 45-62 (flower_5_7 at RH 52-56: trigger 51-56). Live flower_1_4 RH high is 65, so the trigger clamps to 60-62. It never changes port 4 mode or the enable switch. Kill switch: `"dehum_ai": false` in `tentai_config.json`. Decisions: `decisions_dehum.csv`. See DEVLOG 2026-12-04 14:08.

## Night dehumidifier as heat (2026-12-08, flower_5_7 and later)

With the lights OFF (4x4: 05:00-17:00) in `flower_5_7`, `ripen` and `flush`, the dehumidifier (port 4) is the primary heat source and the heater (port 3) is backup only. Settings live under `night_dehu` in `tentai_config.json` (`enabled false` switches it off). The loop still writes only the port 4 humidity-high trigger (down by 2 toward 48 while the tent is under the top of the night band minus 1F and RH is at least 47; never under 46, so RH is not dried below about 45) and, once the stage is approved, lowers the port 3 Target once to 68F (previous value is restored when the rule is switched off). Inactive in `flower_1_4`. Tests: `test_dehum.py`.
