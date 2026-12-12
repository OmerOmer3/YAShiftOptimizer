"""Local search on the greedy schedule (SCRUM-45, extra; spec section 9).

A second baseline for the experiment report: start from the greedy schedule and improve it
with small changes, first by hill climbing, then by simulated annealing. Every state it
visits keeps all hard rules of spec section 1, and the final schedule is checked again by
the independent checker, like the engine's and the greedy's.

Moves, each kept only if every rule still holds:
* another template for a shift on the same day, with its breaks placed again;
* other break times for a shift;
* a shift moved to a free available day of the same employee;
* a shift given to another employee who is free that day;
* a shift added (an employee below five shifts) or removed (an employee above four).

Order of objectives (spec section 2): shortage first, then cost, with no trade between them.
Simulated annealing needs one number per schedule, so a schedule is scored as
shortage x M + cost, with M larger than any possible difference in weekly cost. One
half-hour of shortage then always outweighs every possible saving, so the score orders
schedules exactly as "shortage, then cost" does: it is not a weighting that can buy
shortage with cost.

Like the greedy, it proves nothing: FEASIBLE with both proof flags false, never OPTIMAL. It
stops at its time budget, so it can be compared with the engine under the same budget.
"""
from __future__ import annotations

import math
import random
import time
from collections import defaultdict

from shiftopt.baseline.greedy import NO_PROOF_NOTE, GreedyResult, break_options, greedy_schedule
from shiftopt.domain import (
    MAX_PAID_MINUTES_PER_WEEK,
    MAX_SHIFTS_PER_WEEK,
    MIN_SHIFTS_PER_WEEK,
    SLOT_MINUTES,
    Assignment,
    Break,
    InputData,
    Schedule,
    ShiftTemplate,
    day_of_week,
    slots_in,
)
from shiftopt.validator import validate

DEFAULT_SEED = 0
HILL_CLIMB_SHARE = 0.3        # share of the time budget for hill climbing; the rest is annealing
HILL_CLIMB_PATIENCE = 3000    # tries without improvement before hill climbing stops early


class _State:
    """A valid schedule with its coverage, kept up to date move by move."""

    def __init__(self, data: InputData, schedule: Schedule):
        self.data = data
        self.req: dict = {}
        for d in data.week_dates:
            for hour in data.allowed_hours(d):
                for s in (hour, hour + SLOT_MINUTES):
                    self.req[(d, s)] = data.demand[(d, hour)].required
        self.cov = defaultdict(int)
        self.shift: dict = {}                       # (eid, date) -> (template, break starts)
        self.days = defaultdict(set)                # eid -> dates worked
        self.minutes = defaultdict(int)
        self.shortage = sum(self.req.values())
        self.cost_cents = 0
        self.options = {t.shift_id: break_options(t, data) for t in data.templates.values()}
        self.fits = {}
        for t in data.templates.values():
            for d in data.week_dates:
                if t.day_of_week == day_of_week(d):
                    allowed = data.allowed_hours(d)
                    self.fits[(t.shift_id, d)] = all(s - s % 60 in allowed for s in slots_in(t.start, t.end))
        for a in schedule.assignments:
            t = data.templates[a.shift_id]
            self._add(a.employee_id, a.date, t, tuple(b.start for b in a.breaks))
        max_cost = max((t.cost for t in data.templates.values()), default=0)
        self.M = round(max_cost * 100) * MAX_SHIFTS_PER_WEEK * max(1, len(data.employees)) + 1

    # ---- score
    def score(self) -> int:
        return self.shortage * self.M + self.cost_cents

    # ---- low-level changes (keep shortage and cost exact)
    def _working(self, t: ShiftTemplate, combo) -> list[int]:
        rule = self.data.break_rules[t.duration_hours]
        off = {s for b in combo for s in slots_in(b, b + rule.break_minutes)}
        return [s for s in slots_in(t.start, t.end) if s not in off]

    def _bump(self, d, slots, sign):
        for s in slots:
            key = (d, s)
            before = max(0, self.req[key] - self.cov[key])
            self.cov[key] += sign
            self.shortage += max(0, self.req[key] - self.cov[key]) - before

    def _add(self, eid, d, t, combo):
        self.shift[(eid, d)] = (t, combo)
        self.days[eid].add(d)
        self.minutes[eid] += t.paid_minutes
        self.cost_cents += round(t.cost * 100)
        self._bump(d, self._working(t, combo), +1)

    def _remove(self, eid, d):
        t, combo = self.shift.pop((eid, d))
        self.days[eid].discard(d)
        self.minutes[eid] -= t.paid_minutes
        self.cost_cents -= round(t.cost * 100)
        self._bump(d, self._working(t, combo), -1)
        return t, combo

    # ---- rules
    def can_take(self, eid, d, t, extra_minutes=0) -> bool:
        emp = self.data.employees[eid]
        return (day_of_week(d) not in emp.unavailable_days
                and (eid, d) not in self.shift
                and self.fits.get((t.shift_id, d), False)
                and bool(self.options[t.shift_id])
                and self.minutes[eid] + extra_minutes + t.paid_minutes <= MAX_PAID_MINUTES_PER_WEEK)

    def best_combo(self, d, t):
        """Break starts on the slots with the least shortage left without them."""
        rule = self.data.break_rules[t.duration_hours]
        best, best_key = None, None
        for combo in self.options[t.shift_id]:
            slots = [s for b in combo for s in slots_in(b, b + rule.break_minutes)]
            key = (sum(1 for s in slots if self.req[(d, s)] - self.cov[(d, s)] > 0), combo)
            if best_key is None or key < best_key:
                best, best_key = combo, key
        return best

    def to_schedule(self) -> Schedule:
        out = []
        for (eid, d), (t, combo) in self.shift.items():
            rule = self.data.break_rules[t.duration_hours]
            out.append(Assignment(d, eid, t.shift_id, t.start, t.end,
                                  tuple(Break(b, b + rule.break_minutes) for b in combo),
                                  float(t.duration_hours), t.cost))
        return Schedule(sorted(out, key=lambda a: (a.date, a.employee_id)))


def _try_move(st: _State, rng: random.Random):
    """Apply one random valid move. Returns an undo list, or None if the move was not valid."""
    data = st.data
    keys = list(st.shift)
    kind = rng.random()
    if kind < 0.25 and keys:                                   # another template, same day
        eid, d = rng.choice(keys)
        t_old, c_old = st._remove(eid, d)
        choices = [t for t in data.templates_on(day_of_week(d)) if t.shift_id != t_old.shift_id
                   and st.can_take(eid, d, t)]
        if not choices:
            st._add(eid, d, t_old, c_old)
            return None
        t = rng.choice(choices)
        st._add(eid, d, t, st.best_combo(d, t))
        return [("remove", eid, d), ("add", eid, d, t_old, c_old)]
    if kind < 0.45 and keys:                                   # other break times
        eid, d = rng.choice(keys)
        t, c_old = st.shift[(eid, d)]
        opts = [c for c in st.options[t.shift_id] if c != c_old]
        if not opts:
            return None
        st._remove(eid, d)
        st._add(eid, d, t, rng.choice(opts))
        return [("remove", eid, d), ("add", eid, d, t, c_old)]
    if kind < 0.65 and keys:                                   # move to a free day
        eid, d = rng.choice(keys)
        t_old, c_old = st._remove(eid, d)
        days = [d2 for d2 in data.week_dates if d2 != d]
        d2 = rng.choice(days)
        choices = [t for t in data.templates_on(day_of_week(d2)) if st.can_take(eid, d2, t)]
        if not choices:
            st._add(eid, d, t_old, c_old)
            return None
        t = rng.choice(choices)
        st._add(eid, d2, t, st.best_combo(d2, t))
        return [("remove", eid, d2), ("add", eid, d, t_old, c_old)]
    if kind < 0.8 and keys:                                    # give the shift to another employee
        eid, d = rng.choice(keys)
        if len(st.days[eid]) <= MIN_SHIFTS_PER_WEEK:
            return None
        e2 = rng.choice(list(data.employees))
        t, c = st.shift[(eid, d)]
        if e2 == eid or len(st.days[e2]) >= MAX_SHIFTS_PER_WEEK or not st.can_take(e2, d, t):
            return None
        st._remove(eid, d)
        st._add(e2, d, t, c)
        return [("remove", e2, d), ("add", eid, d, t, c)]
    if kind < 0.9:                                             # add a shift
        eid = rng.choice(list(data.employees))
        if len(st.days[eid]) >= MAX_SHIFTS_PER_WEEK:
            return None
        d = rng.choice(data.week_dates)
        choices = [t for t in data.templates_on(day_of_week(d)) if st.can_take(eid, d, t)]
        if not choices:
            return None
        t = rng.choice(choices)
        st._add(eid, d, t, st.best_combo(d, t))
        return [("remove", eid, d)]
    if keys:                                                   # remove a shift
        eid, d = rng.choice(keys)
        if len(st.days[eid]) <= MIN_SHIFTS_PER_WEEK:
            return None
        t, c = st._remove(eid, d)
        return [("add", eid, d, t, c)]
    return None


def _undo(st: _State, undo) -> None:
    for step in undo:
        if step[0] == "remove":
            st._remove(step[1], step[2])
        else:
            st._add(step[1], step[2], step[3], step[4])


def improve(data: InputData, time_budget_s: float, *, seed: int = DEFAULT_SEED) -> GreedyResult:
    """Greedy schedule, then hill climbing, then simulated annealing, within the budget.

    Time is measured as in spec section 9, from the start on input that is already imported
    and validated, including the greedy, the search and the final independent check. The time
    to the first valid schedule is the greedy's."""
    t0 = time.perf_counter()
    g = greedy_schedule(data)
    if g.status != "FEASIBLE":
        g.total_seconds = time.perf_counter() - t0
        g.run_settings = f"greedy + local search, single thread, seed={seed}"
        return g
    first = time.perf_counter() - t0
    rng = random.Random(seed)
    st = _State(data, g.schedule)
    best_score, best = st.score(), dict(st.shift)
    stop_at = t0 + time_budget_s
    tries = accepted = 0

    # ---- hill climbing: keep a move only if it lowers the score
    hc_end = t0 + time_budget_s * HILL_CLIMB_SHARE
    idle = 0
    while time.perf_counter() < hc_end and idle < HILL_CLIMB_PATIENCE:
        before = st.score()
        undo = _try_move(st, rng)
        tries += 1
        if undo is None:
            idle += 1
            continue
        if st.score() < before:
            accepted += 1
            idle = 0
        else:
            _undo(st, undo)
            idle += 1
    if st.score() < best_score:
        best_score, best = st.score(), dict(st.shift)

    # ---- simulated annealing: accept a worse move with probability exp(-delta / T)
    t_start = 0.83 * st.M          # one extra half-hour of shortage is accepted ~30% of the time at first
    t_end = 20.0                   # a 1.00 cost increase (100 cents) is accepted ~1% of the time at the end
    sa_start = time.perf_counter()
    span = max(1e-9, stop_at - sa_start)
    while (now := time.perf_counter()) < stop_at:
        temp = t_start * (t_end / t_start) ** min(1.0, (now - sa_start) / span)
        before = st.score()
        undo = _try_move(st, rng)
        tries += 1
        if undo is None:
            continue
        delta = st.score() - before
        if delta <= 0 or rng.random() < math.exp(-delta / temp):
            accepted += 1
            if st.score() < best_score:
                best_score, best = st.score(), dict(st.shift)
        else:
            _undo(st, undo)

    st.shift = best
    schedule = st.to_schedule()
    report = validate(data, schedule)
    seconds = time.perf_counter() - t0
    settings = (f"greedy + local search, single thread, seed={seed}, {tries} tries, "
                f"{accepted} accepted, budget {time_budget_s:g} s")
    if not report.passed:
        return GreedyResult("ERROR", None, None, None, False, first, seconds,
                            "The independent checker rejected the local-search schedule.", report.violations,
                            run_settings=settings)
    m = report.metrics
    return GreedyResult("FEASIBLE", schedule, m.total_shortage_slots, m.total_cost, True, first, seconds,
                        f"Valid schedule: shortage {m.total_shortage_slots} half-hours, cost {m.total_cost:,.2f}. "
                        f"Not proven optimal. {NO_PROOF_NOTE}", coverage_proven=False, cost_proven=False,
                        run_settings=settings)
