# Task Board

## Now
Handoff note for the next agent (Claude Code or Codex, D42). Replace this block at the end of each working session; no personal data.

- **Updated** 2026-12-14 by Codex.
- **Done this session** D44 blocks load increases and weight-increase XP from reduced-set gym sessions. Updated the season engine, missions, methodology, decisions, and regression tests. Deployed on the Mac mini and verified corrected targets and save confirmation for the current down week.
- **Tests/lint** 214 passed (existing Starlette warning), ruff clean.
- **Publication** This commit includes D44, T031, and the pending season and handoff updates. The user authorized this publication.
- **Next** User verifies T031 resume and lift swaps on the phone. Keep the scheduled down week.

## Tasks

| ID | Task | Owner | Status | Depends on |
|---|---|---|---|---|
| T001 | Scaffold + pure engine core | Claude (D21) | done (superseded the DeepSeek spec) | — |
| T002 | Normalize the lb sheet → `program/private/deadlift-program.json`; real on-ramp sessions | Claude | done | — |
| T017 | Shorthand parser + `gigalegs log` CLI | Claude (D21) | done | T001 |
| T003 | Config, multi-user-ready DB models + Alembic, program loader, JSONL export | Claude (D21) | done | T001 |
| T004 | Web MVP: Today (daily recommendation, plan, plates, readiness), session logger, quick log, ride/recovery/rest, History, Insights charts, Path (timeline, bike stages, route map), PWA | Claude (D21) | done | T003, T017 |
| T005 | Weekly streaks + badges | DeepSeek | done (verified by Claude) | T004 |
| T018 | Edit/delete logged entries from History (sessions, sets, rides, metrics), recomputing XP | DeepSeek | done (verified by Claude 2026-10-20: 114 tests, ruff clean) | T005 |
| T019 | Simple after-the-fact logging (one prefilled form, no readiness prompts) + on-ramp floor (D23, D24) | Claude | on hold: rescope after the pivot (on-ramp floor is obsolete) | T018 |
| T020 | Pivot docs: METHODOLOGY v2, SEASON_PLAN, NUTRITION, GAMIFICATION (D27–D32) | Claude | done | — |
| T021 | Plan as data: `program/season-2026.json` (34 weeks, gym A/B/U slots, floor menu, push add-ons) + `engine/season.py` | Claude | done 2026-10-21 | T020 |
| T022 | Engine + glue: suggestion with ordering rules, run/long-ride level lag (D35), double progression, daily streak + freezes, mission XP, week bonus (`missions.py`) | Claude | done 2026-10-21 | T021 |
| T023 | UI: Today = mission + floor buttons + week checklist (no soreness), run/ride + gym forms, Season page | Claude | done 2026-10-21; phone check by user | T022 |
| T024 | Later: badges v2 (Never Zero, Nonstop, Half…), level titles, shorthand for runs/floors, weight-increase XP | agent | planned | T023 |
| T025 | D37 forgive-week + honest level-lag notice; 9 correctness fixes (pain after clear / on unplanned logs, XP on edits, repeated-slot XP, mission date moves, later-week bonus re-sync, floor/push XP on delete, history labels) | Claude + subagents | done 2026-11-11 | T023 |
| T026 | Insights v2 (lift progress with engine targets, run/ride minutes, floor counts as active) | Claude + subagent | done 2026-11-11; phone check by user | T023 |
| T027 | Week recap `/week/N` + Last-week card | Claude + subagent | done 2026-11-11; phone check by user | T025 |
| T024a | Weight-increase XP + Progress Machine + v2 level titles (D38) | Claude + subagent | done 2026-11-11 | T023 |
| T028 | D39: pain holds the next load, week levels freeze at first log, taper-jump warning | Claude | done 2026-11-11 | T025 |
| T030 | D41: heavy hinge (deadlift) slot first in Gym A, 2 × 3–5, leg rules | Claude | done 2026-11-22 | — |
| T031 | D43: persistent gym drafts and exercise-only swaps | Codex | done 2026-12-12; phone check by user | T023 |
| T029 | Unplanned season run/ride edits still earn v1 ride XP (needs a marker column + migration) | agent | planned, low | — |
| D25 | On-ramp accessories by feel (full volume, no cap); gate uses main lifts only | Claude | done | — |
| T006 | Measure + review the commute route | Claude | done (D18, D22) | — |
| T007 | Nutrition targets incl. ride days | Claude | done | — |
| T008 | Weekly check-in procedure (Phase 1 coach) → `data/checkins/` | agent | planned | first week of logs |
| T009 | Private hosting: app on Mac mini, Tailscale serve on the Pi, app-side login gate (D34, `docs/HOSTING.md`) | Claude + user | done 2026-10-20 (verified: tailnet 200, LAN direct 403 incl. forged login) | T004 |
| T010 | In-app coach (Claude API, engine as tools) | agent | planned | T008 |
| T011–T016 | Wearable sync (watch, Oura, merge) | — | deferred (D19) | — |

One agent does all work: Claude Code or Codex (D26, D42). Owner "Claude" on finished rows is history; open rows say "agent". The next step lives in **Now** above.
