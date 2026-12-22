"""Why is a half-hour short? Decision support for the manager (review of 22.12.2026).

For every understaffed half-hour of a schedule, say what keeps each employee who is not
working then from covering it. The answer is computed here, on the server, from the input
data, the schedule and the recorded absences, never by the language model (spec section 4:
"numerical answers are derived from the tools"). It changes nothing.

Every employee who is not active in the half-hour falls in exactly one group, checked in
this order:

  UNAVAILABLE       a declared unavailable day (spec section 1);
  ABSENT            a reported absence that day (spec section 3);
  ON_BREAK          works a shift that covers the half-hour but is on a break then;
  OTHER_SHIFT       works another shift that day (one shift a day, spec section 1);
  WEEKLY_LIMIT      has no shift that day, but already has 5 shifts, or every template that
                    would cover the half-hour takes the week over 40 paid hours (spec section 1);
  FREE              has no shift that day and could take a template that covers the half-hour,
                    with its breaks elsewhere: an opportunity left in the schedule.

A half-hour that no template of the day covers is short whatever the employees do: the
templates come from the input and new start times or durations may not be created (spec
section 1). FREE is empty when coverage is proven optimal: adding such a shift would reduce
the shortage, which the proof rules out. It can be non-empty for a schedule that was not
proven, such as the greedy fallback within a short budget.
"""
from __future__ import annotations

import datetime as dt
from dataclasses import dataclass, field

from shiftopt.domain import (
    MAX_PAID_MINUTES_PER_WEEK,
    MAX_SHIFTS_PER_WEEK,
    SLOT_MINUTES,
    InputData,
    Schedule,
    ShiftTemplate,
    day_of_week,
)
from shiftopt.service.queries import hhmm, requirement_for, target_version
from shiftopt.service.resolve import resolve_date
from shiftopt.validator.metrics import compute_metrics

REASONS = ("UNAVAILABLE", "ABSENT", "ON_BREAK", "OTHER_SHIFT", "WEEKLY_LIMIT", "FREE")
MAX_NAMED = 8          # employees named per group; the count is always complete


@dataclass
class ReasonGroup:
    reason: str
    count: int
    employees: list[str] = field(default_factory=list)     # "E003 (Name)", at most MAX_NAMED
    templates: list[str] = field(default_factory=list)     # FREE only: templates that could be added


@dataclass
class SlotExplanation:
    date: dt.date
    slot_start: str
    slot_end: str
    required: int
    assigned: int
    shortage: int
    templates_covering: int        # templates of that day that cover this half-hour
    groups: list[ReasonGroup]


@dataclass
class ShortageExplanation:
    total_shortage_slots: int
    explained: list[SlotExplanation]
    day: dt.date | None = None
    free_employees_total: int = 0  # FREE over all explained half-hours (0 when coverage is optimal)


def _break_can_avoid(t: ShiftTemplate, rule, slot: int) -> bool:
    """Can the breaks of template t be placed so that none covers `slot` (spec section 2 rules)?"""
    first = t.start + rule.min_start_gap
    last = t.end - rule.min_end_gap - rule.break_minutes
    starts = [s for s in range(first, last + 1, SLOT_MINUTES) if not (s <= slot < s + rule.break_minutes)]
    if rule.break_count <= 0:
        return True
    if rule.break_count == 1:
        return bool(starts)
    gap = rule.break_minutes + rule.min_between_breaks
    return any(b - a >= gap for i, a in enumerate(starts) for b in starts[i + 1:])


def _label(data: InputData, eid: str) -> str:
    return f"{eid} ({data.employees[eid].name})"


def explain(data: InputData, schedule: Schedule, absences: set[tuple[str, dt.date]], *, group_size: int = 2,
            day: dt.date | None = None) -> ShortageExplanation:
    m = compute_metrics(data, schedule, group_size=group_size)
    by_emp_day = {(a.employee_id, a.date): a for a in schedule.assignments}
    shifts = {e: 0 for e in data.employees}
    paid = {e: 0 for e in data.employees}
    for a in schedule.assignments:
        shifts[a.employee_id] = shifts.get(a.employee_id, 0) + 1
        paid[a.employee_id] = paid.get(a.employee_id, 0) + round(a.paid_hours * 60)

    out = []
    free_total = 0
    for r in m.coverage:
        if r.shortage == 0 or (day is not None and r.date != day):
            continue
        s, d, dow = r.slot_start, r.date, day_of_week(r.date)
        covering = [t for t in data.templates_on(dow) if t.start <= s < t.end]
        groups = {k: ReasonGroup(k, 0) for k in REASONS}
        free_templates: set[str] = set()
        for eid, e in data.employees.items():
            a = by_emp_day.get((eid, d))
            if a is not None and s in a.working_slots():
                continue                                       # active: counted in AssignedEmployees
            if dow in e.unavailable_days:
                reason = "UNAVAILABLE"
            elif (eid, d) in absences:
                reason = "ABSENT"
            elif a is not None and a.start <= s < a.end:
                reason = "ON_BREAK"
            elif a is not None:
                reason = "OTHER_SHIFT"
            else:
                fits = [t for t in covering
                        if paid[eid] + t.paid_minutes <= MAX_PAID_MINUTES_PER_WEEK
                        and _break_can_avoid(t, data.break_rules[t.duration_hours], s)]
                if shifts[eid] >= MAX_SHIFTS_PER_WEEK or not fits:
                    reason = "WEEKLY_LIMIT"
                else:
                    reason = "FREE"
                    free_templates.update(t.shift_id for t in fits)
            g = groups[reason]
            g.count += 1
            if len(g.employees) < MAX_NAMED:
                g.employees.append(_label(data, eid))
        groups["FREE"].templates = sorted(free_templates)
        free_total += groups["FREE"].count
        out.append(SlotExplanation(d, hhmm(s), hhmm(r.slot_end), r.required, r.assigned, r.shortage, len(covering),
                                   [g for g in groups.values() if g.count]))
    return ShortageExplanation(total_shortage_slots=m.total_shortage_slots, explained=out, day=day,
                               free_employees_total=free_total)


def explain_shortage(store, ref: str | None = None, day_text: str | None = None) -> tuple[dict, ShortageExplanation]:
    """The named schedule version, else the active one, else the only draft (as get_coverage),
    measured against the current requirement after a staffing buffer (queries.requirement_for)."""
    version = target_version(store, ref)
    info = store.schedule_version_info(version)
    req_version, note = requirement_for(store, info)          # the current requirement after a buffer
    info = {**info, "requirement_version": req_version, "requirement_note": note}
    data = store.load_input(req_version)
    day = resolve_date(data, day_text) if day_text else None
    run = store.get_run(info["run_id"])
    absences = {(a["employee_id"], a["date"]) for a in store.list_absences(week_start=data.week_start)}
    return info, explain(data, store.load_schedule(version), absences, group_size=run.group_size, day=day)
