"""SCRUM-83: the flow lower bound on shortage (docs/model.md section 10)."""
from __future__ import annotations

import random

from shiftopt.bounds import shortage_lower_bound
from shiftopt.engine.solver import solve
from tests.builders import flat_demand, h, make_input
from tests.test_greedy import LARGE_OPTIMAL_SHORTAGE, SMALL_OPTIMUM, load


def test_bound_on_the_course_files_is_below_the_proven_optimum(small_input, large_input):
    assert shortage_lower_bound(load(small_input)).total == SMALL_OPTIMUM[0] == 0
    b = shortage_lower_bound(load(large_input))
    assert b.total <= LARGE_OPTIMAL_SHORTAGE
    assert b.total == 24                     # tight on Large_50: equals the engine's proven optimum
    assert b.seconds < 1


def test_one_employee_cannot_cover_two_required():
    # Demand 2 per hour 8-16 on day 1; one employee: at most 1 at a time, so at least 16 half-hours short.
    data = make_input([("A", ())], flat_demand([1], 8, 16, required=2), [("T", 1, h(8), 8, 100.0)])
    assert shortage_lower_bound(data).per_day[data.week_dates[0]] == 16


def test_nobody_available_means_all_demand_is_short():
    data = make_input([("A", (1,))], flat_demand([1], 8, 12), [("T", 1, h(8), 4, 100.0)])
    assert shortage_lower_bound(data).per_day[data.week_dates[0]] == 8


def test_hours_no_template_reaches_are_short():
    # Demand 8-18, only an 8-16 template: the two hours after 16:00 cannot be covered.
    data = make_input([("A", ()), ("B", ())], flat_demand([1], 8, 18), [("T", 1, h(8), 8, 100.0)])
    assert shortage_lower_bound(data).per_day[data.week_dates[0]] == 4


def test_bound_never_exceeds_the_optimum_on_random_weeks():
    rng = random.Random(83)
    checked = 0
    for _ in range(6):
        n = rng.randint(2, 4)
        emps = [(f"E{i}", tuple(rng.sample(range(1, 7), rng.randint(0, 2)))) for i in range(n)]
        demand = {d: {hr: rng.randint(0, 3) for hr in range(8, 18)} for d in range(1, 7)}
        templates = []
        for d in range(1, 7):
            for start in (8, 10, 12):
                hours = rng.choice((4, 6, 8))
                if start + hours <= 18:
                    templates.append((f"T{d}_{start}_{hours}", d, h(start), hours, 10.0 * hours))
        data = make_input(emps, demand, templates)
        res = solve(data, 10, workers=2)
        if res.status in ("OPTIMAL", "FEASIBLE") and res.coverage_proven:
            assert shortage_lower_bound(data).total <= res.total_shortage_slots
            checked += 1
    assert checked >= 4
