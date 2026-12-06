# Stage plan API

This is the contract for the Calendar build and the Dashboard build. Both should read this file and `~/tentai/stage_state.json`. The tent AIs are the only writers of that JSON. Other tools must not write it, change a stage, or change lights.

The stage machine never auto-changes stage or lights (4x4 port 1 stays read-only). Proposed transitions go to Owner as a Home Assistant push on `notify.mobile_app_phone` and wait for an Approve or Not yet tap (or a `tentstage` command). Until he approves, `stage` stays where it is.

**The 2x2 is a permanent veg / mother / starting tent.** Its stage is always `veg`. Climate stays the already-tuned bands in `tent2x2_config.json` (day 75–80 F, night 70–74 F, RH 60–70, VPD 0.8–1.1, emergency cap 73). Those bands are not replaced by the generic veg table in `STAGE_TARGETS.md` (which uses RH 55–65). Humidifier `safe_target` stays 50. `next_stage` is always null, `proposal` is always null, and this machine will never suggest a flip, flower, or harvest for the 2x2, and will refuse `tentstage 2x2` into those stages. Lights on the 2x2 stay 18/6 (05:00–23:00).

## File

- Path: `/home/growuser/tentai/stage_state.json`
- Encoding: UTF-8 JSON, pretty-printed, atomic replace (write a temp file, then rename).
- Updated at least every AI cycle (about 5 minutes) and whenever Owner sets a stage or start date.
- Times that include a clock are ISO-8601 with an offset in America/New_York. Dates that are just a day (`started_on`) are `YYYY-MM-DD` in that same zone, not UTC.

## Schema

```json
{
  "schema": "tentai.stage_state.v1",
  "updated_at": "2026-11-28T20:45:00-05:00",
  "tents": {
    "4x4": { "...": "see tent object below" },
    "2x2": { "...": "see tent object below" }
  }
}
```

### Tent object

| Field | Type | Meaning |
| --- | --- | --- |
| `id` | string | `"4x4"` or `"2x2"` |
| `stage` | string | Canonical stage id: `seedling`, `veg`, `transition`, `flower_1_4`, `flower_5_7`, `ripen`, `flush`, or `current` (2x2 saved bands until a named stage is chosen). |
| `label` | string | Human label, e.g. `"Flower weeks 1-4"`. |
| `started_on` | string or null | First day in this stage, `YYYY-MM-DD`. Null if unknown. |
| `started_on_source` | string or null | `user` (set by Owner), `inferred_from_photoperiod`, or `unknown`. Inferred dates need his confirmation. |
| `days_in_stage` | integer or null | `(today - started_on)` in America/New_York calendar days. Null if `started_on` is null. 0 on the start date. |
| `planned_days` | integer or null | Typical length of this stage in days, or null if open-ended (veg, or `current`). |
| `next_stage` | string or null | Suggested next canonical id, or null if none. |
| `climate` | object | `{ "temp_day": [lo, hi], "temp_night": [lo, hi], "rh": [lo, hi], "vpd": [lo, hi], "rh_cap": number }` as currently applied (including `no_dehum` on the 4x4). |
| `photoperiod_note` | string | What the book or plan says. Informational only. Lights are never written from this file. |
| `permanent_veg` | boolean | Always `true` on the 2x2, `false` on the 4x4. |
| `proposal` | object or null | Pending 4x4 transition, or always null on the 2x2. |

### Proposal object (null when idle)

| Field | Type | Meaning |
| --- | --- | --- |
| `to` | string | Canonical next stage. |
| `reason` | string | Short plain-language reason, no light-change promise. |
| `suggested_on` | string | `YYYY-MM-DD` when the proposal was first opened. |
| `status` | string | `pending`, `approved`, `rejected`, or `snoozed`. |
| `decided_at` | string or null | ISO-8601 when Owner answered, else null. |
| `notify_tag` | string | HA notification tag, `tentai_stage_4x4` or `tentai_stage_2x2`. |

Approved proposals are applied (stage + `started_on` = today, source `user`) and then cleared or left with `status: "approved"` only until the next publish, which writes `proposal: null` for the new stage. Rejected or snoozed proposals do not change the stage. A rejected proposal is not re-pushed until the next calendar day (or until the stage or start date changes).

## Home Assistant sensors

Republished at least every cycle. They may vanish on an HA restart until the next publish; the JSON file is the durable source.

| Entity | State | Main attributes |
| --- | --- | --- |
| `sensor.tent_4x4_stage` | canonical stage id | `friendly_name`, `label`, `started_on`, `started_on_source`, `days_in_stage`, `planned_days`, `next_stage`, `proposal_status`, `proposal_to` |
| `sensor.tent_4x4_days_in_stage` | days as an integer, or `"unknown"` | `started_on`, `unit_of_measurement: "d"` |
| `sensor.tent_2x2_stage` | same pattern | same attributes |
| `sensor.tent_2x2_days_in_stage` | same pattern | same attributes |

Dashboard and Calendar should treat `unknown` / missing `started_on` as “ask Owner for a start date,” not as day 0.

## How to set a stage or start date

- `tentstage` — show both tents
- `tentstage 4x4 flower_1_4` — set stage, keep the existing start date if the stage is unchanged, otherwise start today
- `tentstage 4x4 flower_1_4 2026-11-10` — set stage and start date (source `user`)
- `tentstage 4x4 started 2026-11-10` — set or confirm the start date only
- Phone Approve on a 4x4 stage proposal
- `tentstage 2x2 …` will not accept flower, flip, transition, ripen, or flush. The 2x2 stays veg. A start date is optional (`tentstage 2x2 started YYYY-MM-DD`) and does not create a transition.

Do not change lights from these commands. Climate targets follow the stage as in `STAGE_TARGETS.md`.

## Typical stage lengths (planning only)

| Stage | Planned days | Next |
| --- | ---: | --- |
| seedling | 14 | veg |
| veg | open | transition (flip is a suggestion only; lights stay untouched) |
| transition | 7 | flower_1_4 |
| flower_1_4 | 28 | flower_5_7 |
| flower_5_7 | 21 | ripen |
| ripen | 10 | flush (optional) |
| flush | 7 | none |
| current | open | none (legacy alias) |
| 2x2 `veg` (permanent) | open | **none** — never flip, flower, or harvest |

## Consumers

- Calendar build: use `started_on`, `planned_days`, and `next_stage` to place a stage block and a suggested transition day. Do not mark a transition as done unless `stage` has already changed in this file. For the 2x2, draw an open-ended veg/mother block and do not invent a flip or harvest date.
- Dashboard build: show `stage`, `label`, `days_in_stage`, climate, and any `proposal.status == "pending"`.
