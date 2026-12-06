# Evaluation artifacts

Read-only analysis of the live logs. None of these scripts write to Home Assistant or to tent devices. The raw history CSVs and decision logs are not in this repository.

| Path | What it is |
|---|---|
| `agent_vs_controller_2026-12-06/REPORT.md` | Retrospective agent vs stock controller comparison, frozen at Dec 6, 2026, 3:30 AM ET |
| `agent_vs_controller_2026-12-06/analyze.py` | Script that produced the tables (needs pandas and numpy, plus slim history inputs you supply) |
| `agent_vs_controller_2026-12-06/out/` | Summary tables, including `summary_table.csv` and `cycling.csv` |
| `ctrlfix_20261206/BACKTEST.md` | Model-based replay of the Dec 6 2x2 control-rule fix |

The planned controlled test is `docs/AB_TEST_PLAN.md`. It has not started.
