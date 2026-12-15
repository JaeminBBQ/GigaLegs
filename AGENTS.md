# AGENTS.md

Instructions for any coding agent working in this repo: **Claude Code** (reads `CLAUDE.md`, which imports this file) or **Codex** (reads this file). Both follow the same rules, and either one must be able to pick up where the other stopped. "The agent" below means whichever one is running.

GigaLegs is a gamified but legitimate training coach: a phone-first web app plus a coach agent, for one athlete (the user). Since the pivot (D27, 2026-10-20) it covers full-body gym work + endurance (run and bike) toward the 2026–27 events, with a short "floor" option for bad days. Goals: be fit and look good, stay consistent. The app runs the v2 plan (`program/season-2026.json`, `docs/training/`).

## Roles (D26, D42)
- **The agent (Claude or Codex; builder + coach):** owns product, architecture, implementation, tests, and **all training decisions**, within METHODOLOGY and the hard rules below. Either agent has the same authority; neither defers to the other. History in docs and on the board says "Claude" because Claude was the only agent until D42; read it as "the agent".
- **User (human in the loop):** answers product/training questions, provides athlete data (logs, how sessions felt), does browser/visual/phone testing, manages accounts and secrets, runs all git commits.

## Start of every session (handoff)
The two agents share no memory. Everything the next agent needs lives in the repo:
1. Read `handoffs/BOARD.md`, starting with **Now** (the last session's state and next step), then `handoffs/HUMAN.md`.
2. Run `git status` and `git diff --stat`: uncommitted changes may be the other agent's unfinished or uncommitted work. Don't revert or "clean up" changes you didn't make; ask if their purpose is unclear.
3. Skim the latest entries in `docs/DECISIONS.md` before changing behavior.

## End of every session (handoff)
Before ending a turn that finishes or pauses a piece of work, update **Now** in `handoffs/BOARD.md`: date, which agent, what changed (files), test/lint status, what's uncommitted, and the next step. Keep it short and replace it each time; durable facts belong in DECISIONS, METHODOLOGY, or the task table, not in Now. Never put athlete numbers or personal data in it (the repo is public).

## Workflow
1. Work is tracked in `handoffs/BOARD.md`; things the user must do go in `handoffs/HUMAN.md`. Write a task spec in `handoffs/tasks/` only when the work is big enough to need one.
2. The agent implements, then runs `uv run pytest -q` and `uv run ruff check .` itself before calling anything done.
3. When work is done, the agent checks `git status` for leaks and gives the user the exact `git add/commit` command. **The user runs all commits; agents never commit, push, or amend.**
4. Subagents/parallel workers are optional helpers (Claude Code has them, Codex may not). Nothing in this repo depends on them.

## Discord notifications (always)
The user may be away from the terminal. Before ending any turn where the user must act (answer a question, run a commit, do a browser test), send, with your own name:
- Claude Code: `python3 tools/notify.py --from claude --kind input "<exactly what to do>"`
- Codex: `python3 tools/notify.py --from codex --kind input "<exactly what to do>"`

Use `--kind done` for finished milestones and `--kind blocked` for blockers. The script reads `DISCORD_WEBHOOK_URL` from the environment or `.env`; never print it or `.env`. It needs network access (Codex: allowed by the user's sandbox config, or request escalation). It always exits 0; a "not set" or "failed" line on stderr means the ping didn't go out, so say so in your reply. Automatic end-of-turn pings are configured per machine outside the repo (Claude Code hooks, Codex `notify`), not a substitute for the explicit ping.

## Source of truth
- `docs/PRODUCT.md`: what we're building, athlete goals and starting point
- `docs/ARCHITECTURE.md`: stack, layout, data model, engine and agent design
- `docs/DECISIONS.md`: decision log (append-only; add a new row, never edit old ones)
- `docs/GAMIFICATION.md`: XP, levels, streaks, badges, commute map
- `docs/training/METHODOLOGY.md`: the training rulebook the engine implements (hard rules)
- `docs/training/SEASON_PLAN.md`: the 2026–27 calendar (half → Tahoe ride → fall marathon)
- `docs/training/BIKE_COMMUTE_PLAN.md`: commute route, safety, bike basics (side quest)
- `docs/training/NUTRITION.md`: slow cut with high protein
- `docs/HOSTING.md`: private hosting via Tailscale on the Pi → Mac mini (D34)
- `docs/LOGGING.md`: manual logging shorthand + what the agent does with a log message
- `docs/WATCH_SYNC.md`, `docs/OURA_SYNC.md`: **deferred** (D19) wearable designs
- `program/private/`: normalized purchased program + concrete on-ramp sessions (gitignored)
- `athlete/PROFILE.md`: **private** personal data (address, bodyweight, maxes); gitignored
- `program/source/`: the purchased program files (read-only)
- `handoffs/BOARD.md`: task status + **Now**; `handoffs/HUMAN.md`: what's needed from the user

## Logging and coaching from the app's data
- The web app is the main way to log. It runs in Docker on the Mac mini (`docker compose`, D34); its DB `data/gigalegs.db` is the source of truth.
- **Never open `data/gigalegs.db` from the Mac while the container runs** (no `uv run gigalegs ...`, `sqlite3`, or Python on the host). The DB is in WAL mode, and the container's locks aren't visible across Docker's file share, so a host process thinks it's alone and deletes the container's `-wal` file on close. That lost 11 days of logs on 2026-12-03 until a clean `docker stop` wrote them back. Run every DB command inside the container: `docker exec gigalegs-gigalegs-1 /app/.venv/bin/gigalegs <cmd>`. (Codex: `docker` talks to a socket outside the workspace sandbox, so it may need an approved/escalated command. If it's refused, ask the user; never fall back to the host DB.)
- When the user sends a session/ride in chat, convert it to the shorthand (`docs/LOGGING.md`) and save it with `docker exec gigalegs-gigalegs-1 /app/.venv/bin/gigalegs log "<text>" --save`, so chat and app logs land in the same place. Reply with the prescribed-vs-done table, decisions, and XP the command prints. Never invent missing numbers: ask.
- To coach (weekly check-in, questions), run `docker exec gigalegs-gigalegs-1 /app/.venv/bin/gigalegs export` and read `data/logs/*.jsonl`.
- `uv run pytest` is always safe: tests use temp DBs and `tests/fixtures/`, never `data/`.

## Hard rules
- **Training safety beats game mechanics.** No feature may reward exceeding prescribed RPE, extra unprescribed volume, skipping deloads, or training through pain. If a game idea conflicts with METHODOLOGY, METHODOLOGY wins.
- **Loads come from the deterministic engine, never from an LLM.** Agents (including an in-app coach) explain and propose; the engine computes. Rule changes go into METHODOLOGY + DECISIONS first, with the user's approval.
- **Never invent athlete numbers.** Unknown 1RM, bodyweight, or program load → leave it null and add a question to `handoffs/HUMAN.md`.
- Don't edit `program/source/`. Normalize into `program/` and document the derivation.
- Pain (joint, sharp) is never "push through". Persistent pain → recommend a professional.
- Never print, log, or commit `.env` contents.
- **The GitHub repo is public (D10).** Personal data (address, bodyweight, maxes, logs) lives only in gitignored `athlete/` and `data/`. The purchased program lives only in gitignored `program/source/` and `program/private/`. Never copy either into committed docs, code, tests, task specs, or the board's **Now** note. Before giving the user a commit command, check `git status` for leaks.
- Build multi-user-ready (D8): `user_id` on user-owned tables, programs as data, no hard-coded athlete.
- Agent-private memory (Claude's `~/.claude` memory, Codex's memories) is not shared. Anything the other agent must know goes in the repo docs above, never only in private memory.

## Environment notes
- Stack (D3): Python 3.12 via `uv`, FastAPI + Jinja2 + HTMX, SQLite + SQLAlchemy + Alembic, pytest, ruff. System Python is 3.9; always `uv run ...` (`tools/notify.py` is stdlib-only and runs on plain `python3`).
- Code map: `src/gigalegs/engine/` (pure rules), `services.py` (DB glue), `web/` (routes, templates, static), `cli.py`. Tests use `tests/fixtures/fake-program.json`, never the real program.
- Port 8765 is used by LeagueApp; GigaLegs defaults to 8000.
- Units: lb, miles, feet. Store raw; convert only in the UI.
- Git: the user commits. Branch `main`.
