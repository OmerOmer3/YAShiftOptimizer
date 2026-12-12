"""SCRUM-45: the greedy baseline (spec section 9, decision SCRUM-133).

Spec section 9: compare the engine with a simple greedy algorithm on the same data and the
same metrics; if the greedy finds no valid schedule, report it and do not conclude that the
problem has no solution. Spec section 8: RunSummary allows only INITIAL or REPAIR, so the
greedy stores nothing and adds no run type.
"""
from __future__ import annotations

from shiftopt.baseline import greedy_schedule
from shiftopt.baseline.greedy import break_options
from shiftopt.cli import main
from shiftopt.db import Store
from shiftopt.domain import slots_in
from shiftopt.ingest import read_input
from shiftopt.validator import validate
from tests.builders import flat_demand, h, make_input

# Proven optima of the engine on the course files (tests/test_engine.py, docs/model.md).
SMALL_OPTIMUM = (0, 11510.0)
LARGE_OPTIMAL_SHORTAGE = 24


def load(path):
    r = read_input(str(path))
    return r.data if hasattr(r, "data") else r


def test_break_options_follow_the_break_rules():
    data = make_input([("A", ())], flat_demand([1], 8, 18), [("T8", 1, h(8), 8, 200.0), ("T4", 1, h(8), 4, 100.0)])
    for t in data.templates.values():
        rule = data.break_rules[t.duration_hours]
        options = break_options(t, data)
        assert options, t.shift_id
        for combo in options:
            assert len(combo) == rule.break_count
            assert all(s % 30 == 0 for s in combo)
            assert combo[0] >= t.start + rule.min_start_gap
            assert combo[-1] + rule.break_minutes <= t.end - rule.min_end_gap
            assert all(b - (a + rule.break_minutes) >= rule.min_between_breaks for a, b in zip(combo, combo[1:]))


def test_small_sample_gives_a_valid_schedule_that_is_never_better_than_the_optimum(small_input):
    data = load(small_input)
    g = greedy_schedule(data)
    assert g.status == "FEASIBLE" and g.validation_passed
    report = validate(data, g.schedule)  # checked again here, independently of the result object
    assert report.passed
    assert (report.metrics.total_shortage_slots, report.metrics.total_cost) == (g.total_shortage_slots, g.total_cost)
    assert (g.total_shortage_slots, g.total_cost) >= SMALL_OPTIMUM  # lexicographic: shortage, then cost
    assert g.coverage_proven is False and g.cost_proven is False   # proves nothing (spec section 9)
    assert g.first_feasible_seconds == g.total_seconds > 0
    assert "single thread" in g.run_settings and "deterministic" in g.run_settings


def test_large_sample_is_valid_and_not_below_the_proven_shortage(large_input):
    g = greedy_schedule(load(large_input))
    assert g.status == "FEASIBLE" and g.validation_passed
    assert g.total_shortage_slots >= LARGE_OPTIMAL_SHORTAGE


def test_the_greedy_is_deterministic(small_input):
    data = load(small_input)
    a, b = greedy_schedule(data), greedy_schedule(data)
    key = lambda s: sorted((x.date, x.employee_id, x.shift_id, x.breaks) for x in s.assignments)  # noqa: E731
    assert key(a.schedule) == key(b.schedule)


def test_no_schedule_is_reported_without_concluding_infeasible(infeasible_input):
    g = greedy_schedule(load(infeasible_input))
    assert g.status == "NO_SOLUTION_FOUND"       # never INFEASIBLE: the greedy proves nothing
    assert g.schedule is None
    # Unavailable metrics are empty, not zero (spec section 9).
    assert (g.total_shortage_slots, g.total_cost, g.first_feasible_seconds) == (None, None, None)
    assert (g.coverage_proven, g.cost_proven, g.validation_passed) == (None, None, None)
    assert "does not show that no valid schedule exists" in g.message


def test_shortage_comes_before_cost():
    """One employee, demand 08:00-16:00 on four days, a cheap 4-hour and a dearer 8-hour
    template each day. The 8-hour shift covers more, so it is chosen although it costs
    more (spec section 2: no trading shortage for cost; SCRUM-133)."""
    templates = [(f"S{d}", d, h(8), 4, 100.0) for d in range(1, 5)] + [(f"L{d}", d, h(8), 8, 150.0) for d in range(1, 5)]
    data = make_input([("A", ())], flat_demand(range(1, 5), 8, 16), templates)
    g = greedy_schedule(data)
    assert g.status == "FEASIBLE"
    assert {a.shift_id for a in g.schedule.assignments} == {"L1", "L2", "L3", "L4"}


def test_breaks_go_where_another_employee_covers():
    """Two employees, demand 1 from 08:00 to 16:00 on four days, one 8-hour template a day.
    The second shift's breaks are placed where the first employee works, and the other way
    round, so no half-hour is left uncovered."""
    data = make_input([("A", ()), ("B", ())], flat_demand(range(1, 5), 8, 16),
                      [(f"L{d}", d, h(8), 8, 150.0) for d in range(1, 5)])
    g = greedy_schedule(data)
    assert g.status == "FEASIBLE" and g.total_shortage_slots == 0
    for day in {a.date for a in g.schedule.assignments}:
        shifts = [a for a in g.schedule.assignments if a.date == day]
        off = [{s for b in a.breaks for s in slots_in(b.start, b.end)} for a in shifts]
        assert not off[0] & off[1]


def test_every_employee_gets_the_minimum_of_four_shifts():
    """Demand needs only one employee, but every employee must work four to five shifts
    (spec section 1), so the second pass gives B four shifts too."""
    data = make_input([("A", ()), ("B", ())], flat_demand(range(1, 6), 8, 12),
                      [(f"M{d}", d, h(8), 4, 100.0) for d in range(1, 6)])
    g = greedy_schedule(data)
    assert g.status == "FEASIBLE"
    per = {e: sum(1 for a in g.schedule.assignments if a.employee_id == e) for e in ("A", "B")}
    assert all(4 <= n <= 5 for n in per.values())


def test_cli_compares_with_the_engine_and_stores_nothing(tmp_path, small_input, capsys):
    db = str(tmp_path / "g.db")
    assert main(["--db", db, "import", str(small_input)]) == 0
    assert main(["--db", db, "greedy"]) == 0
    out = capsys.readouterr().out
    assert "Engine (no run yet)" in out and "FEASIBLE" in out
    assert main(["--db", db, "solve", "--time-budget", "10", "--workers", "2"]) == 0
    capsys.readouterr()
    runs_before = len(Store(db).list_runs())
    assert main(["--db", db, "greedy"]) == 0
    out = capsys.readouterr().out
    assert "Engine RUN-0001" in out and "CoverageOptimalityProven" in out and "single thread" in out
    assert len(Store(db).list_runs()) == runs_before  # no run stored, no run type added (spec section 8)


def test_cli_reports_no_schedule_with_exit_code_1(tmp_path, infeasible_input, capsys):
    db = str(tmp_path / "g.db")
    assert main(["--db", db, "greedy", "--input", str(infeasible_input)]) == 1
    out = capsys.readouterr().out
    assert "NO_SOLUTION_FOUND" in out and "INFEASIBLE" not in out.replace("NO_SOLUTION_FOUND", "")
