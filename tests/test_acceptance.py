"""Spec section 10 acceptance cases not already covered elsewhere (SCRUM-47).

The README maps every acceptance case of spec section 10 to its tests. Most cases already
had tests from earlier sprints; this file adds only the angles that were missing:

* Shift and break boundaries, end to end: a shift covers its last half-hour but not its end,
  and a break removes exactly its own half-hour.
* Four and five shifts: exactly 4 and exactly 5 are accepted; 3 and 6 are rejected.
* The 40-hour count includes breaks: five 8-hour shifts count as 40 paid hours, not 37.5,
  and a shift reported without its breaks is rejected.
"""
from __future__ import annotations

import datetime as dt

from shiftopt.domain import Assignment, Break, Schedule
from shiftopt.engine.solver import solve
from shiftopt.validator import validate
from tests.builders import WEEK, flat_demand, h, make_input

DAYS = range(1, 7)


def week_8h(employees=(("A", ()),), demand_to=16, required=1):
    templates = [(f"T{d}", d, h(8), 8, 200.0) for d in DAYS]
    return make_input(list(employees), flat_demand(DAYS, 8, demand_to, required), templates)


def shift(data, eid, day, breaks=(h(9), h(10, 30)), paid=8.0):
    t = data.templates[f"T{day}"]
    return Assignment(WEEK + dt.timedelta(days=day - 1), eid, t.shift_id, t.start, t.end,
                      tuple(Break(b, b + 30) for b in breaks), paid, t.cost)


def schedule(data, days, **kw):
    return Schedule([shift(data, "A", d, **kw) for d in days])


# ------------------------------------------------------------ shift and break boundaries
def test_shift_covers_its_last_half_hour_but_not_its_end():
    data = week_8h(demand_to=17)            # demand 8:00-17:00, the shift is 8:00-16:00
    rep = validate(data, schedule(data, [1, 2, 3, 4]))
    assert rep.passed, rep.violations
    covered = {(r.date, r.slot_start): r for r in rep.metrics.coverage}
    day1 = WEEK
    assert covered[(day1, h(15, 30))].assigned == 1     # last half-hour of the shift
    assert covered[(day1, h(16))].assigned == 0         # 16:00 is the end, not covered
    assert covered[(day1, h(9))].assigned == 0          # the break 9:00-9:30 removes its own slot
    assert covered[(day1, h(9, 30))].assigned == 1      # ...and nothing after it


# ------------------------------------------------------------ four and five shifts
def test_exactly_four_and_exactly_five_shifts_are_accepted():
    data = week_8h()
    assert validate(data, schedule(data, [1, 2, 3, 4])).passed
    assert validate(data, schedule(data, [1, 2, 3, 4, 5])).passed


def test_three_and_six_shifts_are_rejected():
    data = week_8h()
    assert "TOO_FEW_SHIFTS" in validate(data, schedule(data, [1, 2, 3])).rules_broken()
    assert "TOO_MANY_SHIFTS" in validate(data, schedule(data, list(DAYS))).rules_broken()


def test_engine_gives_four_to_five_shifts_even_when_demand_wants_six():
    data = week_8h()                         # one employee, demand on all six days
    res = solve(data, 10, workers=2)
    assert res.status == "OPTIMAL"
    assert len(res.schedule.assignments) == 5
    assert validate(data, res.schedule).passed


# ------------------------------------------------------------ 40 hours including breaks
def test_five_8h_shifts_count_as_40_paid_hours_including_breaks():
    data = week_8h()
    rep = validate(data, schedule(data, [1, 2, 3, 4, 5]))
    assert rep.passed                        # exactly 40 is allowed
    row = next(r for r in rep.metrics.employees if r.employee_id == "A")
    assert row.paid_hours == 40              # not 37.5: the two half-hour breaks per shift are paid


def test_shift_reported_without_its_breaks_is_rejected():
    data = week_8h()
    rep = validate(data, schedule(data, [1, 2, 3, 4], paid=7.0))
    assert "PAID_HOURS_MISMATCH" in rep.rules_broken()
