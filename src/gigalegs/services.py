"""Glue between the pure engine and the database. Every number comes from engine/ (D2)."""

import json
from collections import defaultdict
from dataclasses import asdict, dataclass, field, replace
from datetime import UTC, date, datetime, timedelta
from functools import lru_cache
from pathlib import Path
from zoneinfo import ZoneInfo

from sqlalchemy import func, select, true
from sqlalchemy.orm import Session as Db

from . import engine as E
from .config import get_settings
from .db import LOCAL_USER_ID, utcnow
from .engine import badges as B
from .engine import streaks as ST
from .engine import xp as X
from .engine.program import HEAVY_CATEGORIES
from .engine.shorthand import ParseResult
from .models import Badge, DayLog, Metric, PhaseState, Ride, Session, SetLog, User, XpEvent

SQUAT_KEYS = ("high_bar_paused_squat", "back_squat")
DEADLIFT_KEYS = ("deadlift", "deficit_deadlift")


# ---------- basics ----------


def today() -> date:
    return datetime.now(ZoneInfo(get_settings().timezone)).date()


@lru_cache
def _load_program_file(path: str, mtime: float) -> E.Program:
    return E.load_program(json.loads(Path(path).read_text()))


def get_program() -> E.Program | None:
    p = get_settings().program_path
    if not p.exists():
        return None
    return _load_program_file(str(p), p.stat().st_mtime)


def ensure_user(db: Db, uid: int = LOCAL_USER_ID) -> PhaseState:
    if db.get(User, uid) is None:
        db.add(User(id=uid, display_name="Athlete", created_at=utcnow()))
        db.flush()
    st = db.get(PhaseState, uid)
    if st is None:
        st = PhaseState(
            user_id=uid,
            phase="onramp",
            week="A",
            day=1,
            gate_pending=False,
            bike_stage=get_settings().bike_stage,
            updated_at=utcnow(),
        )
        db.add(st)
        db.commit()
    return st


def add_xp(db: Db, uid: int, source: str, amount: int, ref: str = "", detail=None) -> int:
    if amount:
        db.add(
            XpEvent(user_id=uid, ts=utcnow(), source=source, amount=amount, ref=ref, detail=detail)
        )
    return amount


@dataclass
class LevelInfo:
    total: int
    level: int
    title: str
    into_level: int
    level_span: int

    @property
    def pct(self) -> int:
        return round(100 * self.into_level / self.level_span) if self.level_span else 0


def level_info(db: Db, uid: int = LOCAL_USER_ID) -> LevelInfo:
    total = (
        db.scalar(select(func.coalesce(func.sum(XpEvent.amount), 0)).where(XpEvent.user_id == uid))
        or 0
    )
    lvl = X.level(total)
    floor, ceil = X.level_floor(lvl), X.level_floor(lvl + 1)
    return LevelInfo(total, lvl, X.level_title(lvl), total - floor, ceil - floor)


# ---------- prescriptions ----------


def position(st: PhaseState) -> E.Position:
    return E.Position(st.phase, st.week, st.day)


def _exposure_decisions(
    db: Db, uid: int, key: str, day: int
) -> tuple[float | None, E.Decision | None]:
    """Replay every finished program-phase exposure of (exercise, day) through decide()."""
    rows = db.execute(
        select(Session.id, SetLog)
        .join(SetLog, SetLog.session_id == Session.id)
        .where(
            Session.user_id == uid,
            Session.status == "done",
            Session.phase == "program",
            Session.day == day,
            SetLog.exercise == key,
            SetLog.reps.is_not(None),
        )
        .order_by(Session.started_at, SetLog.id)
    ).all()
    by_session: dict[int, list[SetLog]] = defaultdict(list)
    for sid, s in rows:
        by_session[sid].append(s)
    misses = 0
    last_lb = None
    decision = None
    for sets in by_session.values():
        results = [
            E.SetResult(s.prescribed_reps or s.reps or 0, s.reps or 0, s.rpe_cap, s.rpe, s.form_ok)
            for s in sets
        ]
        decision, misses = E.decide(results, misses)
        last_lb = max((s.weight_lb or 0) for s in sets) or None
    return last_lb, decision


def plan_for(
    db: Db, uid: int, pos: E.Position, readiness: E.Adjustment | None = None
) -> E.DayPlan | None:
    program = get_program()
    if program is None:
        return None
    plan = E.day_plan(program, pos)
    out = []
    for ex in plan.exercises:
        if pos.phase == "program" and ex.kind == "weight" and ex.weight_lb is not None:
            last_lb, decision = _exposure_decisions(db, uid, ex.key, pos.day)
            ex = replace(ex, weight_lb=E.adjust_program_weight(ex.weight_lb, last_lb, decision))
        if readiness is not None and ex.kind in ("weight", "rpe"):
            p = E.apply_adjustment(
                E.Prescription(ex.sets, ex.reps, ex.weight_lb, ex.rpe_cap), readiness
            )
            ex = replace(ex, weight_lb=p.weight_lb, rpe_cap=p.rpe_cap)
        out.append(ex)
    return E.DayPlan(pos, out)


def plates(weight_lb: float | None) -> str:
    if weight_lb is None:
        return ""
    try:
        side = E.plates_per_side(weight_lb)
    except ValueError:
        return ""
    if not side:
        return "empty bar"
    return " + ".join(f"{p:g}" for p in side) + " / side"


# ---------- daily recommendation ----------


def _finished_sessions(db: Db, uid: int, since: datetime) -> list[Session]:
    return list(
        db.scalars(
            select(Session)
            .where(Session.user_id == uid, Session.status == "done", Session.finished_at >= since)
            .order_by(Session.finished_at)
        )
    )


def active_dates(db: Db, uid: int, start: date, end: date) -> dict[date, set[str]]:
    out: dict[date, set[str]] = defaultdict(set)
    for d, heavy in db.execute(
        select(Session.date, Session.heavy).where(
            Session.user_id == uid, Session.status == "done", Session.date.between(start, end)
        )
    ):
        out[d].add("heavy" if heavy else "lift")
    for d, minutes, zone in db.execute(
        select(Ride.date, Ride.minutes, Ride.zone).where(
            Ride.user_id == uid, Ride.date.between(start, end)
        )
    ):
        out[d].add("long_ride" if minutes > 60 or zone >= 3 else "ride")
    for d, kind in db.execute(
        select(DayLog.date, DayLog.kind).where(
            DayLog.user_id == uid, DayLog.date.between(start, end)
        )
    ):
        out[d].add(kind if kind in ("recovery", "floor") else "rest")
    return out


def morning(db: Db, uid: int, d: date) -> dict[str, float]:
    rows = db.execute(
        select(Metric.kind, Metric.value)
        .where(Metric.user_id == uid, Metric.date == d)
        .order_by(Metric.id)
    ).all()
    return {k: v for k, v in rows}


def day_context(db: Db, uid: int, d: date, now: datetime | None = None) -> E.DayContext:
    now = now or utcnow()
    st = ensure_user(db, uid)
    plan = plan_for(db, uid, position(st))
    week_ago = now - timedelta(days=7)
    recent = _finished_sessions(db, uid, now - timedelta(days=14))
    lifts = [s for s in recent if s.finished_at]
    heavy = [s for s in lifts if s.heavy]
    hours = lambda s: (now - s.finished_at).total_seconds() / 3600
    acts = active_dates(db, uid, d - timedelta(days=14), d)
    streak = 0
    probe = d - timedelta(days=1)
    while acts.get(probe):
        streak += 1
        probe -= timedelta(days=1)
    easy = any(
        acts.get(d - timedelta(days=i), set()) & {"recovery", "floor", "rest"}
        or (i > 0 and not acts.get(d - timedelta(days=i)))
        for i in range(7)
    )
    yesterday = acts.get(d - timedelta(days=1), set())
    cleared = db.scalar(
        select(func.max(Metric.created_at)).where(
            Metric.user_id == uid, Metric.kind == "pain_clear"
        )
    )
    pain = (
        db.scalar(
            select(func.count(SetLog.id))
            .join(Session)
            .where(
                Session.user_id == uid,
                SetLog.pain.is_not(None),
                Session.date >= d - timedelta(days=3),
                Session.started_at > cleared if cleared else true(),
            )
        )
        or 0
    )
    m = morning(db, uid, d)
    return E.DayContext(
        next_day_heavy=bool(plan and plan.heavy),
        hours_since_heavy=hours(heavy[-1]) if heavy else None,
        hours_since_lift=hours(lifts[-1]) if lifts else None,
        program_sessions_7d=sum(1 for s in lifts if s.finished_at >= week_ago),
        easy_day_in_last_7d=easy,
        active_streak=streak,
        yesterday_hard=bool(yesterday & {"heavy", "long_ride"}),
        open_pain=pain > 0,
        soreness=int(m["soreness"]) if "soreness" in m else None,
        bike_stage=st.bike_stage,
        already_lifted_today=any(s.date == d for s in lifts),
    )


# ---------- sessions ----------


def open_session(db: Db, uid: int) -> Session | None:
    return db.scalar(
        select(Session)
        .where(Session.user_id == uid, Session.status == "open")
        .order_by(Session.id.desc())
    )


def _week_sessions(db: Db, uid: int, st: PhaseState) -> list[Session]:
    return list(
        db.scalars(
            select(Session).where(
                Session.user_id == uid,
                Session.status == "done",
                Session.phase == st.phase,
                Session.week == st.week,
            )
        )
    )


def resolve_gate(db: Db, uid: int, soreness: int) -> str | None:
    """On-ramp gate (ONRAMP.md): evaluated at the first lift after a week's Day 3."""
    st = ensure_user(db, uid)
    if not st.gate_pending:
        return None
    sets = [s for sess in _week_sessions(db, uid, st) for s in sess.sets]
    pain = any(s.pain for s in sets)
    # D25: only the main lifts decide the gate; accessories are by feel.
    sets = [s for s in sets if s.category in HEAVY_CATEGORIES]
    ok = all(
        s.form_ok
        and (s.rpe_cap is None or s.rpe is None or s.rpe <= s.rpe_cap)
        and (s.prescribed_reps is None or s.reps is None or s.reps >= s.prescribed_reps)
        for s in sets
    )
    advance = E.can_advance_onramp(soreness, pain, ok)
    old = st.week
    nxt = E.next_phase_step(st.week, advance)
    if nxt == "program":
        st.phase, st.week = "program", "1"
    else:
        st.week = nxt
    st.day, st.gate_pending, st.updated_at = 1, False, utcnow()
    if advance:
        return f"On-ramp week {old} passed → now {st.phase} week {st.week}."
    add_xp(db, uid, "gated_repeat", X.GATED_ADJUSTMENT, f"onramp-{old}")
    reasons = []
    if soreness > 5:
        reasons.append(f"soreness {soreness}/10")
    if pain:
        reasons.append("pain was flagged")
    if not ok:
        reasons.append("some sets were over the cap, short on reps, or had form flags")
    award_badges(db, uid)
    return f"Repeating on-ramp week {old} ({', '.join(reasons)}). Smart call: +{X.GATED_ADJUSTMENT} XP."


def start_session(
    db: Db, uid: int, d: date, soreness: int, sleep: int, energy: int
) -> tuple[Session, str | None]:
    gate_msg = resolve_gate(db, uid, soreness)
    st = ensure_user(db, uid)
    prev = db.scalar(
        select(Session.soreness)
        .where(Session.user_id == uid, Session.status == "done")
        .order_by(Session.id.desc())
    )
    adj = E.readiness_adjust(soreness, sleep, energy, prev)
    plan = plan_for(db, uid, position(st), adj)
    if plan is None:
        raise RuntimeError("program file missing")
    sess = Session(
        user_id=uid,
        date=d,
        phase=st.phase,
        week=st.week,
        day=st.day,
        heavy=plan.heavy,
        soreness=soreness,
        sleep=sleep,
        energy=energy,
        status="open",
        started_at=utcnow(),
    )
    for ex in plan.exercises:
        if ex.kind == "off":
            continue
        for i in range(ex.sets):
            sess.sets.append(
                SetLog(
                    exercise=ex.key,
                    category=ex.category,
                    set_index=i + 1,
                    prescribed_weight_lb=ex.weight_lb,
                    prescribed_reps=None if ex.kind in ("hold", "test") else ex.reps,
                    rpe_cap=ex.rpe_cap,
                    rpe_min=ex.rpe_range[0] if ex.rpe_range else None,
                    rpe_max=ex.rpe_range[1] if ex.rpe_range else None,
                )
            )
    db.add(sess)
    db.flush()
    add_xp(db, uid, "readiness_checkin", X.READINESS_CHECKIN, f"session-{sess.id}")
    notes = [m for m in (gate_msg,) if m]
    if adj.load_factor < 1:
        notes.append("Soreness ≥ 7: loads are 10% lighter and the RPE cap is 1 lower today.")
    if adj.flag_repeat_week:
        notes.append("Soreness was high last session too. Consider repeating this week.")
    db.commit()
    return sess, " ".join(notes) or None


def log_set(
    db: Db,
    s: SetLog,
    weight: float | None,
    reps: int | None,
    seconds: int | None,
    rpe: float | None,
    form_ok: bool,
    pain: str | None,
) -> int:
    s.weight_lb, s.reps, s.seconds, s.rpe = weight, reps, seconds, rpe
    s.form_ok, s.pain = form_ok, (pain or None)
    s.xp = _set_xp(s)
    db.commit()
    return s.xp


def _set_xp(s: SetLog) -> int:
    if s.seconds is not None and s.rpe is None:
        return X.SET_LOGGED if s.form_ok else 0
    if s.category == "accessory" and s.rpe_cap is None and s.prescribed_reps is not None:
        return X.SET_LOGGED if s.form_ok else 0  # D25: by-feel accessory, no cap
    rng = (s.rpe_min, s.rpe_max) if s.rpe_min is not None and s.rpe_max is not None else None
    return X.set_xp(s.rpe, s.form_ok, s.rpe_cap, rng)


@dataclass
class ExerciseSummary:
    key: str
    sets: list[SetLog]
    decision: E.Decision | None = None


@dataclass
class SessionSummary:
    session: Session
    exercises: list[ExerciseSummary] = field(default_factory=list)
    xp: int = 0
    messages: list[str] = field(default_factory=list)


def summarize(sess: Session) -> list[ExerciseSummary]:
    groups: dict[str, list[SetLog]] = {}
    for s in sess.sets:
        groups.setdefault(s.exercise, []).append(s)
    out = []
    for key, sets in groups.items():
        done = [s for s in sets if s.reps is not None]
        decision = None
        if done and any(s.prescribed_reps for s in done):
            decision, _ = E.decide(
                [
                    E.SetResult(
                        s.prescribed_reps or s.reps or 0, s.reps or 0, s.rpe_cap, s.rpe, s.form_ok
                    )
                    for s in done
                ],
                0,
            )
        out.append(ExerciseSummary(key, sets, decision))
    return out


def _session_bonus(db: Db, uid: int, sess: Session) -> tuple[bool, int]:
    """The session bonus for the data as it now stands, plus whether the plan was covered."""
    logged = [s for s in sess.sets if s.reps is not None or s.seconds is not None]
    plan = plan_for(db, uid, E.Position(sess.phase, sess.week, sess.day))
    counts: dict[str, int] = defaultdict(int)
    for s in logged:
        counts[s.exercise] += 1
    # "As prescribed" = every planned exercise has its planned number of sets logged.
    all_logged = bool(logged) and (
        all(counts[e.key] >= e.sets for e in plan.exercises if e.kind != "off")
        if plan and plan.exercises
        else len(logged) == len(sess.sets)
    )
    within = all(s.rpe_cap is None or s.rpe is None or s.rpe <= s.rpe_cap for s in logged)
    return all_logged, X.session_xp(all_logged, within)


def finish_session(db: Db, uid: int, sess: Session) -> SessionSummary:
    st = ensure_user(db, uid)
    logged = [s for s in sess.sets if s.reps is not None or s.seconds is not None]
    xp = sum(s.xp for s in logged)
    for s in logged:
        add_xp(db, uid, "set", s.xp, f"set-{s.id}")
    all_logged, bonus = _session_bonus(db, uid, sess)
    xp += add_xp(db, uid, "session", bonus, f"session-{sess.id}")
    msgs = []
    # e1RM PRs on the main lifts
    for keys, label in ((SQUAT_KEYS, "squat"), (DEADLIFT_KEYS, "deadlift")):
        best_now = max(
            (
                v
                for s in logged
                if s.exercise in keys
                and s.weight_lb
                and s.reps
                and s.rpe
                and s.form_ok
                and (v := E.e1rm(s.weight_lb, s.reps, s.rpe))
            ),
            default=None,
        )
        if best_now:
            prev = best_e1rm(db, uid, keys, exclude_session=sess.id)
            if prev is not None and best_now > prev:
                xp += add_xp(db, uid, "e1rm_pr", X.E1RM_PR, f"session-{sess.id}")
                msgs.append(
                    f"New {label} e1RM: {best_now:.0f} lb (was {prev:.0f}). +{X.E1RM_PR} XP"
                )
    sess.status, sess.finished_at = "done", utcnow()
    if (sess.phase, sess.week, sess.day) == (st.phase, st.week, st.day):
        program = get_program()
        if program and sess.day >= program.days_per_week:
            if st.phase == "onramp":
                st.gate_pending, st.day = True, 1
                msgs.append(
                    "On-ramp week done. Your next lift checks the gate: soreness ≤ 5, "
                    "no pain, all sets clean → next week."
                )
            else:
                nxt = E.next_position(program, position(st))
                st.phase, st.week, st.day = nxt.phase, nxt.week, nxt.day
                msgs.append(f"Week complete → {st.phase} week {st.week}.")
        elif program:
            st.day += 1
        st.updated_at = utcnow()
    if not all_logged:
        msgs.append(
            "Some sets weren't logged, so no session bonus. That's fine if you cut it short on purpose."
        )
    badges = award_badges(db, uid)
    db.commit()
    msgs.extend(f"Badge earned: {B.BADGES[k][0]}" for k in badges)
    return SessionSummary(sess, summarize(sess), xp, msgs)


def best_e1rm(
    db: Db, uid: int, keys: tuple[str, ...], exclude_session: int | None = None
) -> float | None:
    q = (
        select(SetLog)
        .join(Session)
        .where(
            Session.user_id == uid,
            SetLog.exercise.in_(keys),
            SetLog.weight_lb.is_not(None),
            SetLog.reps.is_not(None),
            SetLog.rpe.is_not(None),
            SetLog.form_ok.is_(True),
        )
    )
    if exclude_session is not None:
        q = q.where(Session.id != exclude_session)
    vals = [v for s in db.scalars(q) if (v := E.e1rm(s.weight_lb, s.reps, s.rpe))]
    return max(vals) if vals else None


# ---------- rides, recovery, metrics ----------


def log_ride(
    db: Db,
    uid: int,
    d: date,
    miles: float,
    minutes: int,
    zone: int,
    commute: str | None,
    elevation_ft: int | None,
    note: str,
) -> int:
    r = Ride(
        user_id=uid,
        date=d,
        miles=miles,
        minutes=minutes,
        zone=zone,
        commute=commute,
        elevation_ft=elevation_ft,
        note=note,
        created_at=utcnow(),
    )
    db.add(r)
    db.flush()
    xp = add_xp(db, uid, "ride", E.ride_xp(miles, commute is not None, zone), f"ride-{r.id}")
    award_badges(db, uid)
    db.commit()
    return xp


def log_day(db: Db, uid: int, d: date, kind: str, minutes: int | None, note: str) -> int:
    x = DayLog(user_id=uid, date=d, kind=kind, minutes=minutes, note=note, created_at=utcnow())
    db.add(x)
    db.flush()
    amount = {"recovery": X.RECOVERY_DAY, "smart_rest": X.SMART_REST}.get(kind, 0)
    xp = add_xp(db, uid, kind, amount, f"day-{x.id}")
    award_badges(db, uid)
    db.commit()
    return xp


def log_metric(db: Db, uid: int, d: date, kind: str, value: float) -> int:
    first = (
        db.scalar(
            select(func.count(Metric.id)).where(
                Metric.user_id == uid, Metric.date == d, Metric.kind == kind
            )
        )
        == 0
    )
    m = Metric(user_id=uid, date=d, kind=kind, value=value, created_at=utcnow())
    db.add(m)
    db.flush()
    xp = add_xp(
        db,
        uid,
        "morning_checkin",
        X.MORNING_CHECKIN if first and kind == "soreness" else 0,
        f"metric-{m.id}",
    )
    db.commit()
    return xp


# ---------- edit and delete ----------


def _sync_xp_event(db: Db, uid: int, source: str, ref: str, amount: int) -> None:
    """Upsert an XP event so the total matches the data as it now stands (0 removes it)."""
    ev = db.scalar(
        select(XpEvent).where(XpEvent.user_id == uid, XpEvent.source == source, XpEvent.ref == ref)
    )
    if amount:
        if ev is None:
            db.add(XpEvent(user_id=uid, ts=utcnow(), source=source, amount=amount, ref=ref))
        else:
            ev.amount = amount
    elif ev is not None:
        db.delete(ev)


WEIGHT_INCREASE_SOURCE = "weight_increase"


def _remove_xp_events(db: Db, uid: int, refs: list[str]) -> int:
    evs = list(db.scalars(select(XpEvent).where(XpEvent.user_id == uid, XpEvent.ref.in_(refs))))
    for e in evs:
        db.delete(e)
    return sum(e.amount for e in evs)


def _drop_missions(db: Db, uid: int, ref: str) -> int:
    from .missions import drop_missions_for  # missions imports this module

    return drop_missions_for(db, uid, ref)


def delete_ride(db: Db, uid: int, ride_id: int) -> int | None:
    r = db.get(Ride, ride_id)
    if r is None or r.user_id != uid:
        return None
    xp = _remove_xp_events(db, uid, [f"ride-{ride_id}"])
    xp += _drop_missions(db, uid, f"ride-{ride_id}")
    db.delete(r)
    db.commit()
    return xp


def delete_day(db: Db, uid: int, day_id: int) -> int | None:
    x = db.get(DayLog, day_id)
    if x is None or x.user_id != uid:
        return None
    xp = _remove_xp_events(db, uid, [f"day-{day_id}"])
    xp += _drop_missions(db, uid, f"day-{day_id}")
    db.delete(x)
    db.commit()
    return xp


UNDELETABLE_METRICS = ("level_forgive", "pain")  # coach decisions; pain is cleared, not deleted


def delete_metric(db: Db, uid: int, metric_id: int) -> int | None:
    m = db.get(Metric, metric_id)
    if m is None or m.user_id != uid or m.kind in UNDELETABLE_METRICS:
        return None
    xp = _remove_xp_events(db, uid, [f"metric-{metric_id}"])
    db.delete(m)
    db.commit()
    return xp


def delete_session(db: Db, uid: int, session_id: int) -> int | None:
    """Remove a session, its sets, and all their XP events. Never touches phase_state."""
    sess = db.get(Session, session_id)
    if sess is None or sess.user_id != uid:
        return None
    refs = [f"session-{session_id}"] + [f"set-{s.id}" for s in sess.sets]
    refs += [f"inc-{session_id}-{e}" for e in {s.exercise for s in sess.sets}]
    xp = _remove_xp_events(db, uid, refs)
    xp += _drop_missions(db, uid, f"session-{session_id}")
    db.delete(sess)  # cascades to set_logs
    db.commit()
    return xp


def update_ride(
    db: Db,
    uid: int,
    ride_id: int,
    d: date,
    miles: float,
    minutes: int,
    zone: int,
    commute: str | None,
    elevation_ft: int | None,
    note: str,
) -> int | None:
    r = db.get(Ride, ride_id)
    if r is None or r.user_id != uid:
        return None
    r.date, r.miles, r.minutes, r.zone, r.commute, r.elevation_ft, r.note = (
        d,
        miles,
        minutes,
        zone,
        commute,
        elevation_ft,
        note,
    )
    from .missions import move_mission  # missions imports this module

    # A season run/ride earns mission XP only; v1 ride XP applies to non-mission rides.
    season_mission = move_mission(db, uid, f"ride-{ride_id}", d)
    xp = 0 if season_mission else E.ride_xp(miles, commute is not None, zone)
    _sync_xp_event(db, uid, "ride", f"ride-{ride_id}", xp)
    db.commit()
    return xp


def update_set(
    db: Db,
    uid: int,
    set_id: int,
    weight: float | None,
    reps: int | None,
    seconds: int | None,
    rpe: float | None,
    form_ok: bool,
    pain: str | None,
) -> tuple[int, int] | None:
    """Edit one set of a finished session and recompute its XP and the session bonus."""
    s = db.get(SetLog, set_id)
    if s is None or s.session.user_id != uid or s.session.status != "done":
        return None
    s.weight_lb, s.reps, s.seconds, s.rpe = weight, reps, seconds, rpe
    s.form_ok, s.pain = form_ok, pain or None
    sess = s.session
    if sess.phase == "season":
        from .missions import mission_for  # missions imports this module

        # v2: unplanned sessions earn no set XP, and there is no v1 session bonus.
        planned = mission_for(db, uid, f"session-{sess.id}") is not None
        s.xp, bonus = (X.set_xp(s.rpe, s.form_ok, s.rpe_cap) if planned else 0), 0
    else:
        s.xp = _set_xp(s)
        _, bonus = _session_bonus(db, uid, sess)
    _sync_xp_event(db, uid, "set", f"set-{s.id}", s.xp)
    _sync_xp_event(db, uid, "session", f"session-{sess.id}", bonus)
    if sess.phase == "season":
        from .missions import sync_weight_increases  # missions imports this module

        sync_weight_increases(db, uid, sess)
    db.commit()
    if sess.phase == "season":
        award_badges(db, uid)
    return s.xp, bonus


# ---------- quick log (shorthand) ----------


def save_parsed(db: Db, uid: int, parsed: ParseResult) -> list[str]:
    """Persist a parsed shorthand log. Lift blocks become finished sessions."""
    out: list[str] = []
    for m in parsed.metrics:
        xp = log_metric(db, uid, m.date, m.kind, m.value)
        out.append(f"{m.date:%a %b %-d}: {m.kind} {m.value:g}" + (f" (+{xp} XP)" if xp else ""))
    for r in parsed.rides:
        xp = log_ride(
            db, uid, r.date, r.miles, r.minutes, r.zone or 2, r.commute, r.elevation_ft, r.note
        )
        out.append(f"{r.date:%a %b %-d}: ride {r.miles:g} mi / {r.minutes} min (+{xp} XP)")
    for lift in parsed.lifts:
        st = ensure_user(db, uid)
        pos = E.Position(lift.phase or st.phase, lift.week or st.week, lift.day or st.day)
        sor, slp, eng = lift.readiness or (None, None, None)
        if st.gate_pending and sor is not None:
            msg = resolve_gate(db, uid, sor)
            if msg:
                out.append(msg)
            st = ensure_user(db, uid)
            if not lift.phase:
                pos = E.Position(st.phase, st.week, lift.day or st.day)
        plan = plan_for(db, uid, pos)
        presc = {e.key: e for e in plan.exercises} if plan else {}
        sess = Session(
            user_id=uid,
            date=lift.date,
            phase=pos.phase,
            week=pos.week,
            day=pos.day,
            heavy=any(
                s.exercise in SQUAT_KEYS + DEADLIFT_KEYS
                or (presc.get(s.exercise) and presc[s.exercise].category in HEAVY_CATEGORIES)
                for s in lift.sets
            ),
            soreness=sor,
            sleep=slp,
            energy=eng,
            status="open",
            note="\n".join(lift.notes),
            started_at=utcnow(),
        )
        counters: dict[str, int] = defaultdict(int)
        for ps in lift.sets:
            p = presc.get(ps.exercise)
            counters[ps.exercise] += 1
            s = SetLog(
                exercise=ps.exercise,
                category=p.category if p else "accessory",
                set_index=counters[ps.exercise],
                prescribed_weight_lb=p.weight_lb if p else None,
                prescribed_reps=p.reps if p and p.kind not in ("hold", "test") else None,
                rpe_cap=p.rpe_cap if p else None,
                rpe_min=p.rpe_range[0] if p and p.rpe_range else None,
                rpe_max=p.rpe_range[1] if p and p.rpe_range else None,
                weight_lb=ps.weight_lb,
                reps=ps.reps,
                seconds=ps.seconds,
                rpe=ps.rpe,
                form_ok=ps.form_ok,
                pain=ps.pain,
            )
            s.xp = _set_xp(s)
            sess.sets.append(s)
        db.add(sess)
        db.flush()
        if lift.readiness:
            add_xp(db, uid, "readiness_checkin", X.READINESS_CHECKIN, f"session-{sess.id}")
        summary = finish_session(db, uid, sess)
        out.append(
            f"{lift.date:%a %b %-d}: {pos.phase} {pos.week} day {pos.day}: "
            f"{len(lift.sets)} sets (+{summary.xp} XP)"
        )
        out.extend(summary.messages)
    db.commit()
    return out


# ---------- insights ----------


CALENDAR_KINDS = ("heavy", "lift", "long_ride", "ride", "floor", "recovery", "rest")


def _fmt_day(d: date) -> str:
    return f"{d:%b} {d.day}"


def _gym_targets_now(db: Db, uid: int, d: date) -> dict[str, dict]:
    """The engine's next target per exercise slug (missions.gym_targets), current options only."""
    from . import missions as M  # missions imports services; import lazily

    season = M.get_season()
    if season is None:
        return {}
    week = season.week_for(d)
    out: dict[str, dict] = {}
    for template in season.gym_templates:
        for t in M.gym_targets(db, uid, week, template):
            key = M.slug(t.option)
            if key in out:
                continue
            out[key] = {
                "name": t.option,
                "weight": t.target.weight,
                "note": t.target.note,
                "sets": t.target.sets,
                "reps": list(t.target.reps),
            }
    return out


def _exercise_names() -> dict[str, str]:
    from . import missions as M

    season = M.get_season()
    if season is None:
        return {}
    return {
        M.slug(o): o
        for tpl in season.gym_templates.values()
        for slot in tpl["slots"]
        for o in slot["options"]
    }


def _season_start() -> date:
    """Week 1's Monday: progress counts from the real plan, not the starter week."""
    from . import missions as M

    season = M.get_season()
    return season.week(1).start if season else date.min


def lift_progress(db: Db, uid: int, d: date) -> list[dict]:
    """Season gym lifts: working weight (heaviest set with reps) per session date,
    start -> current, and the engine's next target. Weights are as logged; no load math."""
    per_ex: dict[str, dict[date, float]] = defaultdict(dict)
    seen: dict[str, date] = {}
    for sdate, ex, w in db.execute(
        select(Session.date, SetLog.exercise, SetLog.weight_lb)
        .join(Session, SetLog.session_id == Session.id)
        .where(
            Session.user_id == uid,
            Session.phase == "season",
            Session.date >= _season_start(),
            Session.date <= d,
            SetLog.reps.is_not(None),
        )
        .order_by(Session.date)
    ):
        seen.setdefault(ex, sdate)
        if w:
            per_ex[ex][sdate] = max(per_ex[ex].get(sdate, 0.0), w)
    if not seen:
        return []
    names = _exercise_names()
    targets = _gym_targets_now(db, uid, d)
    out = []
    for ex in sorted(seen, key=lambda k: (seen[k], k)):
        pts = sorted(per_ex.get(ex, {}).items())
        row: dict = {
            "exercise": ex,
            "name": names.get(ex, ex.replace("_", " ").capitalize()),
            "points": [(k.isoformat(), v) for k, v in pts],
            "start": pts[0][1] if pts else None,
            "current": pts[-1][1] if pts else None,
            "change": None,
            "target": targets.get(ex),
        }
        if len(pts) > 1:
            delta = pts[-1][1] - pts[0][1]
            sign = "+" if delta > 0 else "−" if delta < 0 else "±"
            row["change"] = f"{sign}{abs(delta):g} lb since {_fmt_day(pts[0][0])}"
        out.append(row)
    return out


def weekly_cardio(db: Db, uid: int, d: date, weeks: int = 12) -> dict:
    """Runs and rides (both Ride rows, split by sport) per Mon-Sun week."""
    week0 = d - timedelta(days=d.weekday())
    starts = [week0 - timedelta(weeks=i) for i in range(weeks - 1, -1, -1)]
    acc = {
        k: {w.isoformat(): 0.0 for w in starts}
        for k in ("run_minutes", "run_miles", "ride_minutes", "ride_miles")
    }
    for rdate, sport, minutes, miles in db.execute(
        select(Ride.date, Ride.sport, Ride.minutes, Ride.miles).where(
            Ride.user_id == uid, Ride.date >= starts[0], Ride.date <= d
        )
    ):
        wk = (rdate - timedelta(days=rdate.weekday())).isoformat()
        kind = "run" if sport == "run" else "ride"
        acc[f"{kind}_minutes"][wk] += minutes or 0
        acc[f"{kind}_miles"][wk] += miles or 0
    out = {
        k: [(w, round(v, 1) if "miles" in k else int(v)) for w, v in sorted(series.items())]
        for k, series in acc.items()
    }
    totals = {}
    for sport in ("run", "ride"):
        mins, mi = db.execute(
            select(
                func.coalesce(func.sum(Ride.minutes), 0), func.coalesce(func.sum(Ride.miles), 0)
            ).where(
                Ride.user_id == uid,
                (Ride.sport == "run") if sport == "run" else (Ride.sport != "run"),
            )
        ).one()
        totals[sport] = {"minutes": int(mins or 0), "miles": round(mi or 0, 1)}
    out["totals"] = totals
    return out


def _daily_streak(db: Db, uid: int) -> dict | None:
    from . import missions as M

    if M.get_season() is None:
        return None
    st = M.streak(db, uid, today())
    return {"days": st.days, "freezes": st.freezes}


def insights(db: Db, uid: int, d: date) -> dict:
    start = d - timedelta(days=83)
    bw_by_day: dict[str, float] = {}
    for mdate, v in db.execute(
        select(Metric.date, Metric.value)
        .where(Metric.user_id == uid, Metric.kind == "bodyweight", Metric.date >= start)
        .order_by(Metric.id)
    ):
        bw_by_day[mdate.isoformat()] = v
    bw = sorted(bw_by_day.items())
    bw_avg = []
    for i, (k, _) in enumerate(bw):
        kd = date.fromisoformat(k)
        window = [v for kk, v in bw[: i + 1] if (kd - date.fromisoformat(kk)).days < 7]
        bw_avg.append((k, round(sum(window) / len(window), 1)))
    acts = active_dates(db, uid, d - timedelta(days=27), d)
    calendar = []
    for i in range(27, -1, -1):
        day = d - timedelta(days=i)
        kinds = acts.get(day, set())
        main = next((k for k in CALENDAR_KINDS if k in kinds), "none")
        calendar.append({"date": day.isoformat(), "kind": main, "dow": day.strftime("%a")[0]})
    return {
        "lifts": lift_progress(db, uid, d),
        "cardio": weekly_cardio(db, uid, d),
        "bodyweight": bw,
        "bodyweight_avg": bw_avg,
        "calendar": calendar,
        "totals": {
            "active_days_28": sum(1 for c in calendar if c["kind"] not in ("none", "rest")),
        },
        "streak": asdict(streak(db, uid)),
        "daily": _daily_streak(db, uid),
    }


def _metric_label(m: Metric) -> str:
    return {
        "soreness": f"Soreness {m.value:g}/10",
        "bodyweight": f"Bodyweight {m.value:g} lb",
        "pain": "Pain flagged",
        "pain_clear": "Pain cleared",
        "level_forgive": f"Week {m.value:g} counted as done for levels",
    }.get(m.kind, f"{m.kind.replace('_', ' ').capitalize()} {m.value:g}")


def history(db: Db, uid: int, days: int = 30) -> list[dict]:
    d0 = today() - timedelta(days=days)
    items: dict[date, list[dict]] = defaultdict(list)
    for s in db.scalars(
        select(Session).where(Session.user_id == uid, Session.status == "done", Session.date >= d0)
    ):
        tops = summarize(s)
        parts = []
        for ex in tops:
            done = [x for x in ex.sets if x.reps is not None or x.seconds is not None]
            if not done:
                continue
            x = done[-1]
            amt = (
                f"{x.weight_lb:g}×{x.reps}"
                if x.weight_lb
                else (f"{x.seconds}s" if x.seconds else f"×{x.reps}")
            )
            parts.append(
                f"{ex.key.replace('_', ' ')} {amt}"
                + (f" @{x.rpe:g}" if x.rpe else "")
                + (f" ({len(done)} sets)" if len(done) > 1 else "")
            )
        if s.phase == "season":
            from .missions import history_label

            label = history_label(db, uid, f"session-{s.id}") or "Gym"
        else:
            label = f"Lift ({s.phase} {s.week}, day {s.day})"
        items[s.date].append(
            {"kind": "session", "id": s.id, "label": label + ": " + "; ".join(parts)}
        )
    for r in db.scalars(select(Ride).where(Ride.user_id == uid, Ride.date >= d0)):
        c = {"in": " commute in", "out": " commute home", "round": " round-trip commute"}.get(
            r.commute or "", ""
        )
        items[r.date].append(
            {
                "kind": "ride",
                "id": r.id,
                "label": ("Run" if r.sport == "run" else "Ride")
                + f"{c}: "
                + (f"{r.miles:g} mi, " if r.miles else "")
                + f"{r.minutes} min, Z{r.zone}"
                + (f", {r.note}" if r.note else ""),
            }
        )
    for x in db.scalars(select(DayLog).where(DayLog.user_id == uid, DayLog.date >= d0)):
        items[x.date].append(
            {
                "kind": "day",
                "id": x.id,
                "label": x.kind.replace("_", " ").title()
                + (f" {x.minutes} min" if x.minutes else "")
                + (f": {x.note}" if x.note else ""),
            }
        )
    for m in db.scalars(select(Metric).where(Metric.user_id == uid, Metric.date >= d0)):
        items[m.date].append(
            {
                "kind": "metric",
                "id": m.id,
                "label": _metric_label(m),
                "deletable": m.kind not in UNDELETABLE_METRICS,
            }
        )
    return [{"date": k, "items": v} for k, v in sorted(items.items(), reverse=True)]


# ---------- path ----------


def total_ride_miles(db: Db, uid: int) -> float:
    return round(
        db.scalar(select(func.coalesce(func.sum(Ride.miles), 0)).where(Ride.user_id == uid)) or 0, 1
    )


def commute_checkpoints(db: Db, uid: int, st: PhaseState) -> list[tuple[str, bool, str]]:
    """The commute map from docs/GAMIFICATION.md."""
    rides = list(db.scalars(select(Ride).where(Ride.user_id == uid)))
    return [
        ("Leave the Ridge", bool(rides), "first ride logged"),
        ("Marina Laps", st.bike_stage >= 2, "bike stage 1 complete"),
        ("Sparks Blvd", any(r.miles >= 10 for r in rides), "first ride of 10+ mi"),
        ("Veterans Pkwy", any(r.commute in ("in", "out") for r in rides), "first one-way commute"),
        ("South Meadows", any(r.commute == "round" for r in rides), "first round-trip commute"),
        ("Commuter", st.bike_stage >= 5, "reach stage 5 and hold it"),
    ]


# ---------- streaks and badges ----------


def first_activity_date(db: Db, uid: int) -> date | None:
    dates = [
        d
        for d in (
            db.scalar(
                select(func.min(Session.date)).where(
                    Session.user_id == uid, Session.status == "done"
                )
            ),
            db.scalar(select(func.min(Ride.date)).where(Ride.user_id == uid)),
            db.scalar(select(func.min(DayLog.date)).where(DayLog.user_id == uid)),
        )
        if d
    ]
    return min(dates) if dates else None


def _local_date(ts: datetime) -> date:
    return ts.replace(tzinfo=UTC).astimezone(ZoneInfo(get_settings().timezone)).date()


def week_facts(db: Db, uid: int, start: date, end: date) -> list[ST.WeekFacts]:
    """One WeekFacts per local Mon–Sun week overlapping [start, end] (inclusive),
    counting only rows whose date falls inside [start, end]. Facts only; the engine
    decides what counts."""
    w0 = start - timedelta(days=start.weekday())
    out: list[ST.WeekFacts] = []
    while w0 <= end:
        w1 = w0 + timedelta(days=7)
        lo, hi = max(start, w0), min(end + timedelta(days=1), w1)
        lift_dates = set(
            db.scalars(
                select(Session.date).where(
                    Session.user_id == uid,
                    Session.status == "done",
                    Session.date >= lo,
                    Session.date < hi,
                )
            )
        )
        active_days = set(lift_dates)
        active_days.update(
            db.scalars(
                select(Ride.date).where(Ride.user_id == uid, Ride.date >= lo, Ride.date < hi)
            )
        )
        active_days.update(
            db.scalars(
                select(DayLog.date).where(
                    DayLog.user_id == uid,
                    DayLog.kind == "recovery",
                    DayLog.date >= lo,
                    DayLog.date < hi,
                )
            )
        )
        smart_rests = (
            db.scalar(
                select(func.count(DayLog.id)).where(
                    DayLog.user_id == uid,
                    DayLog.kind == "smart_rest",
                    DayLog.date >= lo,
                    DayLog.date < hi,
                )
            )
            or 0
        )
        gated_repeats = sum(
            lo <= _local_date(ts) < hi
            for ts in db.scalars(
                select(XpEvent.ts).where(XpEvent.user_id == uid, XpEvent.source == "gated_repeat")
            )
        )
        out.append(
            ST.WeekFacts(len(lift_dates), len(active_days), smart_rests > 0 or gated_repeats > 0)
        )
        w0 = w1
    return out


@dataclass(frozen=True)
class StreakInfo:
    weeks: int
    freezes_used: int
    freezes_left: int
    total_weeks: int


def streak(db: Db, uid: int) -> StreakInfo:
    """Streak over finished weeks; the current, unfinished week is excluded."""
    first = first_activity_date(db, uid)
    if first is None:
        return StreakInfo(0, 0, 0, 0)
    this_monday = today() - timedelta(days=today().weekday())
    weeks = week_facts(db, uid, first, this_monday - timedelta(days=1))
    total_weeks = (this_monday - (first - timedelta(days=first.weekday()))).days // 7 + 1
    available = ST.freezes_available(total_weeks, 0)
    n, used = ST.weekly_streak(weeks, available)
    return StreakInfo(n, used, ST.freezes_available(total_weeks, used), total_weeks)


def award_badges(db: Db, uid: int) -> list[str]:
    """Insert any newly earned badges and return their keys (catalog order)."""
    st = ensure_user(db, uid)
    facts = B.BadgeFacts(
        # Earned by passing the gate out of week C, not by skipping ahead on the Path page.
        finished_onramp=st.phase != "onramp"
        and (
            db.scalar(
                select(func.count(Session.id)).where(
                    Session.user_id == uid,
                    Session.status == "done",
                    Session.phase == "onramp",
                    Session.week == "C",
                )
            )
            or 0
        )
        >= 3,
        finished_sessions=(
            db.scalar(
                select(func.count(Session.id)).where(
                    Session.user_id == uid, Session.status == "done"
                )
            )
            or 0
        ),
        commute_miles=round(
            db.scalar(
                select(func.coalesce(func.sum(Ride.miles), 0)).where(
                    Ride.user_id == uid, Ride.commute.is_not(None)
                )
            )
            or 0,
            1,
        ),
        gated_repeats=(
            db.scalar(
                select(func.count(XpEvent.id)).where(
                    XpEvent.user_id == uid, XpEvent.source == "gated_repeat"
                )
            )
            or 0
        ),
        smart_rests=(
            db.scalar(
                select(func.count(DayLog.id)).where(
                    DayLog.user_id == uid, DayLog.kind == "smart_rest"
                )
            )
            or 0
        ),
        best_squat_e1rm=best_e1rm(db, uid, SQUAT_KEYS),
        bike_stage=st.bike_stage,
        weight_increases=(
            db.scalar(
                select(func.count(XpEvent.id)).where(
                    XpEvent.user_id == uid, XpEvent.source == WEIGHT_INCREASE_SOURCE
                )
            )
            or 0
        ),
    )
    have = set(db.scalars(select(Badge.key).where(Badge.user_id == uid)))
    new = [k for k in B.BADGES if k in B.earned(facts) and k not in have]
    for k in new:
        db.add(Badge(user_id=uid, key=k, earned_on=utcnow()))
    db.commit()
    return new


def badge_catalog(db: Db, uid: int) -> list[dict]:
    rows = {
        k: e for k, e in db.execute(select(Badge.key, Badge.earned_on).where(Badge.user_id == uid))
    }
    return [
        {
            "key": k,
            "name": name,
            "how": how,
            "earned": k in rows,
            "earned_on": _local_date(rows[k]) if k in rows else None,
        }
        for k, (name, how) in B.BADGES.items()
    ]


# ---------- export for the coach agent (data/logs/*.jsonl) ----------


def export_jsonl(db: Db, uid: int, out_dir: Path) -> dict[str, int]:
    out_dir.mkdir(parents=True, exist_ok=True)
    counts = {}

    def dump(name: str, rows: list[dict]):
        with open(out_dir / name, "w") as f:
            f.writelines(json.dumps(r, default=str) + "\n" for r in rows)
        counts[name] = len(rows)

    lifts = []
    for s in db.scalars(
        select(Session)
        .where(Session.user_id == uid, Session.status == "done")
        .order_by(Session.started_at)
    ):
        for x in s.sets:
            if x.reps is None and x.seconds is None:
                continue
            lifts.append(
                {
                    "id": f"s{s.id}-{x.id}",
                    "date": s.date,
                    "phase": s.phase,
                    "week": s.week,
                    "day": s.day,
                    "exercise": x.exercise,
                    "set": x.set_index,
                    "weight_lb": x.weight_lb,
                    "reps": x.reps,
                    "seconds": x.seconds,
                    "rpe": x.rpe,
                    "rpe_cap": x.rpe_cap,
                    "prescribed_weight_lb": x.prescribed_weight_lb,
                    "prescribed_reps": x.prescribed_reps,
                    "form_ok": x.form_ok,
                    "pain": bool(x.pain),
                    "pain_where": x.pain,
                    "note": s.note,
                }
            )
    dump("lifts.jsonl", lifts)
    dump(
        "readiness.jsonl",
        [
            {
                "date": s.date,
                "session": s.id,
                "soreness": s.soreness,
                "sleep": s.sleep,
                "energy": s.energy,
            }
            for s in db.scalars(
                select(Session).where(Session.user_id == uid, Session.soreness.is_not(None))
            )
        ],
    )
    dump(
        "rides.jsonl",
        [
            {
                "date": r.date,
                "miles": r.miles,
                "minutes": r.minutes,
                "elevation_ft": r.elevation_ft,
                "commute": r.commute,
                "zone": r.zone,
                "note": r.note,
            }
            for r in db.scalars(select(Ride).where(Ride.user_id == uid).order_by(Ride.date))
        ],
    )
    dump(
        "soreness.jsonl",
        [
            {"date": m.date, "soreness": m.value}
            for m in db.scalars(
                select(Metric).where(Metric.user_id == uid, Metric.kind == "soreness")
            )
        ],
    )
    dump(
        "bodyweight.jsonl",
        [
            {"date": m.date, "lb": m.value}
            for m in db.scalars(
                select(Metric).where(Metric.user_id == uid, Metric.kind == "bodyweight")
            )
        ],
    )
    dump(
        "days.jsonl",
        [
            {"date": x.date, "kind": x.kind, "minutes": x.minutes, "note": x.note}
            for x in db.scalars(select(DayLog).where(DayLog.user_id == uid))
        ],
    )
    return counts
