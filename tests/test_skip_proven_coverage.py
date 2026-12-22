"""Skipping the coverage stage when the flow bound already proves the greedy's coverage
(docs/model.md section 5.2; spec sections 2 and 9).

When the greedy's shortage equals the flow lower bound, no valid schedule can have less, so
CP-SAT's coverage stage has nothing to find or prove. The run then spends the whole budget on
cost, keeping shortage at that minimum, starting from the greedy's schedule."""
from __future__ import annotations

import random
import time

import pytest
from ortools.sat.python import cp_model

from shiftopt.baseline import greedy_schedule
from shiftopt.bounds import shortage_lower_bound
from shiftopt.engine import solve
from shiftopt.engine.model import ScheduleModel
from shiftopt.engine.solver import COVERAGE_SKIPPED, SolveResult
from shiftopt.service.runs import solve_initial
from shiftopt.validator import validate
from tests.builders import h, make_input
from tests.test_greedy import load


def dense_week(seed: int, uncovered_hour: int | None = None):
    """6 employees, templates every 2 hours, enough staff for full coverage (the greedy reaches
    the bound). uncovered_hour adds demand on Sunday at an hour no template covers, which makes
    the least shortage, and the bound, 2 x 2 = 4 instead of 0."""
    rng = random.Random(seed)
    emps = [(f"E{i:02d}", {rng.choice([1, 2, 3, 4, 5, 6])}) for i in range(1, 7)]
    dem = {d: {hr: rng.randint(1, 2) for hr in range(8, 16)} for d in range(1, 7)}
    if uncovered_hour is not None:
        dem[1][uncovered_hour] = 2
    tm = [(f"D{d}_{s:02d}_{hrs}", d, h(s), hrs, round(hrs * rng.uniform(40, 60), 2))
          for d in range(1, 7) for hrs in (4, 8) for s in range(8, 16 - hrs + 1, 2)]
    return make_input(emps, dem, tm)


def spy(monkeypatch):
    calls = []
    real = solve

    def _solve(data, budget, **kw):
        calls.append(kw)
        return real(data, budget, **kw)
    monkeypatch.setattr("shiftopt.service.runs.solve", _solve)
    return calls


@pytest.mark.parametrize("seed", [3, 5, 9])
def test_same_optimum_as_both_stages_with_coverage_proven_by_the_bound(seed):
    data = dense_week(seed)
    g = greedy_schedule(data)
    assert g.total_shortage_slots == shortage_lower_bound(data).total == 0
    r = solve_initial(data, 20)
    assert r.stages[0].name == "coverage" and r.stages[0].cp_status == COVERAGE_SKIPPED
    assert r.status == "OPTIMAL" and r.coverage_proven and r.cost_proven
    assert r.termination_reason == "ALL_OBJECTIVES_PROVEN (coverage by the flow lower bound)"
    assert any("skipped the coverage stage" in d for d in r.diagnostics)
    rep = validate(data, r.schedule)
    assert rep.passed and (rep.metrics.total_shortage_slots, round(rep.metrics.total_cost, 2)) == \
        (r.total_shortage_slots, r.total_cost)
    both = solve_initial(data, 20, fallback=False)                   # stage 1 then stage 2, CP-SAT alone
    assert both.status == "OPTIMAL"
    assert (r.total_shortage_slots, r.total_cost) == (both.total_shortage_slots, both.total_cost)
    assert r.total_cost < g.total_cost                                # the budget went to cost


def test_positive_bound_is_kept_as_the_shortage():
    """An uncovered hour makes the least shortage 4; cost is optimized at shortage 4, never
    traded for more shortage (spec section 2)."""
    data = dense_week(3, uncovered_hour=18)
    lb = shortage_lower_bound(data).total
    assert lb == 4 and greedy_schedule(data).total_shortage_slots == 4
    r = solve_initial(data, 20)
    assert r.stages[0].cp_status == COVERAGE_SKIPPED
    assert r.status == "OPTIMAL" and r.total_shortage_slots == 4
    assert validate(data, r.schedule).metrics.total_shortage_slots == 4


def test_a_wrong_proven_value_is_an_error_never_infeasible():
    """The skipped stage's constraint comes from outside the model. If CP-SAT proves that no
    schedule meets it, that is a bug, not a proof about the week (spec section 9)."""
    data = dense_week(3, uncovered_hour=18)
    g = greedy_schedule(data)
    r = solve(data, 10, proven_shortage=3, start=g.schedule)          # below the true minimum, 4
    assert r.status == "ERROR" and r.termination_reason == "COST_STAGE_INFEASIBLE_UNDER_PROVEN_SHORTAGE"
    assert r.schedule is None


def test_that_contradiction_is_reported_as_an_error_not_hidden_by_the_greedy(monkeypatch):
    """Like INFEASIBLE_BUT_GREEDY_FOUND_A_SCHEDULE: the run is ERROR with no draft."""
    def _solve(data, budget, **kw):
        return SolveResult(status="ERROR", schedule=None, time_budget_seconds=budget, first_feasible_seconds=None,
                           optimization_seconds=budget, total_shortage_slots=None, total_cost=None,
                           coverage_proven=None, cost_proven=None,
                           termination_reason="COST_STAGE_INFEASIBLE_UNDER_PROVEN_SHORTAGE")
    monkeypatch.setattr("shiftopt.service.runs.solve", _solve)
    r = solve_initial(dense_week(9), 5)
    assert r.status == "ERROR" and r.schedule is None
    assert r.termination_reason == "COST_STAGE_INFEASIBLE_UNDER_PROVEN_SHORTAGE"


def test_the_hint_is_the_greedy_schedule_itself():
    """hint_schedule hints every shift and break variable: fixed to the hint, CP-SAT returns
    exactly the greedy's schedule, so the cost stage starts from a complete valid solution."""
    data = dense_week(5)
    g = greedy_schedule(data)
    sm = ScheduleModel(data)
    sm.hint_schedule(g.schedule)
    sm.model.Minimize(sm.total_cost_units)
    s = cp_model.CpSolver()
    s.parameters.fix_variables_to_their_hinted_value = True
    s.parameters.max_time_in_seconds = 10
    assert s.Solve(sm.model) == cp_model.OPTIMAL
    got = sm.extract(s)
    assert {(a.employee_id, a.date, a.shift_id, a.breaks) for a in got.assignments} == \
        {(a.employee_id, a.date, a.shift_id, a.breaks) for a in g.schedule.assignments}


def test_greedy_kept_with_proven_coverage_when_cp_sat_finds_nothing(monkeypatch):
    data = dense_week(9)
    g = greedy_schedule(data)

    def _solve(data, budget, **kw):
        assert kw["proven_shortage"] == 0 and kw["start"] is not None
        return SolveResult(status="NO_SOLUTION_FOUND", schedule=None, time_budget_seconds=budget,
                           first_feasible_seconds=None, optimization_seconds=budget, total_shortage_slots=None,
                           total_cost=None, coverage_proven=None, cost_proven=None,
                           termination_reason="TIME_LIMIT_NO_SOLUTION")
    monkeypatch.setattr("shiftopt.service.runs.solve", _solve)
    r = solve_initial(data, 5)
    assert r.status == "FEASIBLE" and (r.total_shortage_slots, r.total_cost) == (0, g.total_cost)
    assert r.coverage_proven is True and r.cost_proven is False
    assert r.termination_reason == "GREEDY_SCHEDULE_RETURNED (CP-SAT: TIME_LIMIT_NO_SOLUTION)"


def test_not_skipped_when_the_greedy_is_above_the_bound(small_input, monkeypatch):
    """Input_Small_10: the greedy leaves 1 half-hour, the bound is 0, so stage 1 runs."""
    calls = spy(monkeypatch)
    r = solve_initial(load(small_input), 20)
    assert "proven_shortage" not in calls[0]
    assert r.stages[0].cp_status != COVERAGE_SKIPPED
    assert (r.status, r.total_shortage_slots, r.total_cost) == ("OPTIMAL", 0, 11510.0)


def test_cp_sat_alone_never_skips(monkeypatch):
    """fallback=False is the experiment report's CP-SAT alone; it has no greedy to start from."""
    calls = spy(monkeypatch)
    solve_initial(dense_week(3), 10, fallback=False)
    assert "proven_shortage" not in calls[0]


def test_short_budget_is_kept():
    data = dense_week(0)
    t = time.perf_counter()
    r = solve_initial(data, 1.0)
    assert time.perf_counter() - t < 1.0 + 0.3
    assert r.coverage_proven is True and r.total_shortage_slots == 0
    assert r.total_cost <= greedy_schedule(data).total_cost
    assert validate(data, r.schedule).passed


def test_solve_rejects_half_of_the_pair():
    with pytest.raises(ValueError):
        solve(dense_week(3), 1, proven_shortage=0)
