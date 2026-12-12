"""Greedy baseline (SCRUM-45, spec section 9).

Spec section 9 asks to compare the engine with "a simple greedy algorithm" on the same data
and the same metrics. This module is that algorithm. It builds one schedule without search
and without a solver, and the result is checked by the same independent checker as the
engine's, so both are measured the same way.

The method, in two phases:

1. Cover demand. Repeatedly take the half-hour with the largest remaining shortage (earliest
   date and slot on a tie). Among every employee and template that can legally work that
   half-hour, take the shift that covers the most open half-hours; on a tie, the cheapest
   template, then the employee with the fewest shifts so far. This follows the spec's order
   of objectives, shortage before cost (section 2); taking the cheapest template first would
   trade shortage for cost (decision SCRUM-133). Breaks go where they cost the least
   coverage: on slots with no remaining shortage, then on the lowest demand. A half-hour
   that no one can cover is skipped.
2. Reach the minimum of four shifts. Each employee below four gets shifts on free available
   days, choosing the shift that covers the most remaining shortage, then the cheapest.

Hard rules kept while building: one shift a day, no work on an unavailable day, only the
day's templates and only inside hours listed in Demand, at most five shifts and 40 paid
hours a week (breaks included), breaks by the BreakRules sheet.

What the result may claim (spec section 9):
* FEASIBLE when the schedule passes the independent checker. Never OPTIMAL: the greedy
  proves nothing.
* NO_SOLUTION_FOUND when it cannot complete a valid schedule. Never INFEASIBLE: failing to
  find a schedule does not show that none exists.
* ERROR if the checker rejects what it built, which would be a bug in this module.

It writes nothing to the database and adds no run type: RunSummary allows only INITIAL or
REPAIR (spec section 8). Its results are for the experiment report (SCRUM-46).
"""
from __future__ import annotations

import datetime as dt
import itertools
import time
from collections import defaultdict
from dataclasses import dataclass, field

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

NO_PROOF_NOTE = ("A greedy method proves nothing: failing to find a schedule does not show "
                 "that no valid schedule exists (spec section 9).")


@dataclass
class GreedyResult:
    status: str                       # FEASIBLE, NO_SOLUTION_FOUND or ERROR
    schedule: Schedule | None
    total_shortage_slots: int | None  # from the independent checker; None without a schedule
    total_cost: float | None
    validation_passed: bool | None
    first_feasible_seconds: float | None
    total_seconds: float
    message: str
    violations: list = field(default_factory=list)
    # Proof status, one of the comparison metrics of spec section 9. The greedy proves no
    # objective: False when it returns a schedule, empty (None) when it returns none.
    coverage_proven: bool | None = None
    cost_proven: bool | None = None
    # Spec section 9: record parallelism and seed. The greedy is single-threaded and deterministic.
    run_settings: str = "greedy, single thread, deterministic (no random seed)"


def break_options(t: ShiftTemplate, data: InputData) -> list[tuple[int, ...]]:
    """Every legal set of break starts for template t under its BreakRules row."""
    rule = data.break_rules.get(t.duration_hours)
    if rule is None:
        return []
    if rule.break_count == 0:
        return [()]
    length = rule.break_minutes
    starts = range(t.start + rule.min_start_gap, t.end - rule.min_end_gap - length + 1, SLOT_MINUTES)
    combos = []
    for combo in itertools.combinations(starts, rule.break_count):
        if all(b - (a + length) >= rule.min_between_breaks for a, b in zip(combo, combo[1:])):
            combos.append(combo)
    return combos


class _OutOfTime(Exception):
    """The time budget ended before the greedy finished."""


class _Builder:
    def __init__(self, data: InputData, deadline: float | None = None):
        self.data = data
        self.deadline = deadline
        self.need: dict[tuple[dt.date, int], int] = {}
        self.required: dict[tuple[dt.date, int], int] = {}
        for d in data.week_dates:
            for hour in data.allowed_hours(d):
                req = data.demand[(d, hour)].required
                for s in (hour, hour + SLOT_MINUTES):
                    self.need[(d, s)] = req
                    self.required[(d, s)] = req
        self.assignments: list[Assignment] = []
        self.days_worked: dict[str, set[dt.date]] = defaultdict(set)
        self.minutes: dict[str, int] = defaultdict(int)
        self.breaks = {t.shift_id: break_options(t, data) for t in data.templates.values()}
        self.fits_day = {(t.shift_id, d): self._inside_demand(t, d)
                         for t in data.templates.values() for d in data.week_dates
                         if t.day_of_week == day_of_week(d)}

    def _inside_demand(self, t: ShiftTemplate, d: dt.date) -> bool:
        allowed = self.data.allowed_hours(d)
        return all(s - s % 60 in allowed for s in slots_in(t.start, t.end))

    def can_work(self, eid: str, d: dt.date, t: ShiftTemplate) -> bool:
        emp = self.data.employees[eid]
        return (day_of_week(d) not in emp.unavailable_days
                and d not in self.days_worked[eid]
                and len(self.days_worked[eid]) < MAX_SHIFTS_PER_WEEK
                and self.minutes[eid] + t.paid_minutes <= MAX_PAID_MINUTES_PER_WEEK
                and self.fits_day.get((t.shift_id, d), False)
                and bool(self.breaks[t.shift_id]))

    def best_breaks(self, t: ShiftTemplate, d: dt.date, keep_working: int | None = None):
        """Break starts that lose the least coverage: fewest break slots that still have
        shortage, then the lowest demand, then the earliest. None if every option puts a
        break on keep_working (the half-hour this shift is chosen to cover)."""
        rule = self.data.break_rules[t.duration_hours]
        best, best_key = None, None
        for combo in self.breaks[t.shift_id]:
            slots = [s for b in combo for s in slots_in(b, b + rule.break_minutes)]
            if keep_working is not None and keep_working in slots:
                continue
            key = (sum(1 for s in slots if self.need[(d, s)] > 0),
                   sum(self.required[(d, s)] for s in slots), combo)
            if best_key is None or key < best_key:
                best, best_key = combo, key
        return best

    def gain(self, t: ShiftTemplate, d: dt.date, combo) -> int:
        """Open half-hours this shift would cover, breaks excluded."""
        rule = self.data.break_rules[t.duration_hours]
        off = {s for b in combo for s in slots_in(b, b + rule.break_minutes)}
        return sum(1 for s in slots_in(t.start, t.end) if s not in off and self.need[(d, s)] > 0)

    def assign(self, eid: str, d: dt.date, t: ShiftTemplate, combo) -> None:
        rule = self.data.break_rules[t.duration_hours]
        breaks = tuple(Break(b, b + rule.break_minutes) for b in combo)
        a = Assignment(d, eid, t.shift_id, t.start, t.end, breaks, float(t.duration_hours), t.cost)
        self.assignments.append(a)
        self.days_worked[eid].add(d)
        self.minutes[eid] += t.paid_minutes
        for s in a.working_slots():
            self.need[(d, s)] -= 1

    def check_time(self) -> None:
        if self.deadline is not None and time.perf_counter() >= self.deadline:
            raise _OutOfTime()

    def cover_demand(self) -> None:
        skipped: set[tuple[dt.date, int]] = set()
        while True:
            self.check_time()
            open_slots = [(-n, d, s) for (d, s), n in self.need.items() if n > 0 and (d, s) not in skipped]
            if not open_slots:
                return
            _, d, s = min(open_slots)
            best, best_key = None, None
            for t in self.data.templates_on(day_of_week(d)):
                if not (t.start <= s < t.end):
                    continue
                for eid in self.data.employees:
                    if not self.can_work(eid, d, t):
                        continue
                    combo = self.best_breaks(t, d, keep_working=s)
                    if combo is None:
                        continue
                    key = (-self.gain(t, d, combo), t.cost, len(self.days_worked[eid]), eid, t.shift_id)
                    if best_key is None or key < best_key:
                        best, best_key = (eid, t, combo), key
            if best is None:
                skipped.add((d, s))
            else:
                self.assign(d=d, eid=best[0], t=best[1], combo=best[2])

    def reach_minimum(self) -> str | None:
        """Give every employee at least four shifts. Returns a reason when it cannot."""
        for eid in sorted(self.data.employees):
            while len(self.days_worked[eid]) < MIN_SHIFTS_PER_WEEK:
                self.check_time()
                best, best_key = None, None
                for d in self.data.week_dates:
                    for t in self.data.templates_on(day_of_week(d)):
                        if not self.can_work(eid, d, t):
                            continue
                        combo = self.best_breaks(t, d)
                        key = (-self.gain(t, d, combo), t.cost, d, t.shift_id)
                        if best_key is None or key < best_key:
                            best, best_key = (d, t, combo), key
                if best is None:
                    return (f"{eid} has {len(self.days_worked[eid])} shifts and no free available day "
                            f"with a template that fits the rules, so the minimum of {MIN_SHIFTS_PER_WEEK} "
                            f"shifts cannot be reached")
                self.assign(eid=eid, d=best[0], t=best[1], combo=best[2])
        return None


def greedy_schedule(data: InputData, *, deadline: float | None = None) -> GreedyResult:
    """Build one schedule greedily and check it with the independent checker.

    Time is measured as in spec section 9: from the start of the computation on input that
    is already imported and validated, including building the schedule and checking it.

    deadline: a time.perf_counter() value. When it passes, the greedy stops and reports
    NO_SOLUTION_FOUND, so a run that includes it never goes over its time budget (SCRUM-135)."""
    t0 = time.perf_counter()
    b = _Builder(data, deadline)
    try:
        b.cover_demand()
        reason = b.reach_minimum()
    except _OutOfTime:
        return GreedyResult("NO_SOLUTION_FOUND", None, None, None, None, None, time.perf_counter() - t0,
                            f"The time budget ended before the greedy finished. {NO_PROOF_NOTE}")
    if reason is not None:
        return GreedyResult("NO_SOLUTION_FOUND", None, None, None, None, None,
                            time.perf_counter() - t0, f"No valid schedule found: {reason}. {NO_PROOF_NOTE}")
    schedule = Schedule(sorted(b.assignments, key=lambda a: (a.date, a.employee_id)))
    report = validate(data, schedule)
    seconds = time.perf_counter() - t0
    if not report.passed:
        return GreedyResult("ERROR", None, None, None, False, None, seconds,
                            "The independent checker rejected the greedy schedule.", report.violations)
    m = report.metrics
    return GreedyResult("FEASIBLE", schedule, m.total_shortage_slots, m.total_cost, True, seconds, seconds,
                        f"Valid schedule: shortage {m.total_shortage_slots} half-hours, cost {m.total_cost:,.2f}. "
                        f"Not proven optimal. {NO_PROOF_NOTE}", coverage_proven=False, cost_proven=False)
