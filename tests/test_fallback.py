"""SCRUM-135: a valid schedule found within the budget is always returned (spec section 9)."""
from __future__ import annotations

import time
from dataclasses import replace

import pytest

from shiftopt.baseline import greedy_schedule, improve
from shiftopt.db import Store
from shiftopt.ingest import import_workbook
from shiftopt.engine.solver import SolveResult, StageReport
from shiftopt.service.runs import run_initial, solve_initial
from shiftopt.validator import validate
from tests.test_greedy import load

GREEDY_SMALL = (1, 12605.0)    # the greedy's schedule on Input_Small_10 (docs/model.md section 9)


def fake(status, schedule=None, shortage=None, cost=None, coverage=None, cost_proven=None, stages=(), reason="X"):
    def _solve(data, budget, **kw):
        return SolveResult(status=status, schedule=schedule, time_budget_seconds=budget,
                           first_feasible_seconds=0.2 if schedule else None, optimization_seconds=budget,
                           total_shortage_slots=shortage, total_cost=cost, coverage_proven=coverage,
                           cost_proven=cost_proven, termination_reason=reason, stages=list(stages))
    return _solve


@pytest.fixture
def store(tmp_path, small_input):
    s = Store(str(tmp_path / "db.sqlite"))
    import_workbook(s, small_input)
    return s


def test_greedy_schedule_is_returned_when_cp_sat_finds_none(small_input, monkeypatch):
    data = load(small_input)
    monkeypatch.setattr("shiftopt.service.runs.solve", fake("NO_SOLUTION_FOUND", reason="TIME_LIMIT_NO_SOLUTION"))
    r = solve_initial(data, 5)
    assert r.status == "FEASIBLE"                                    # never NO_SOLUTION_FOUND with a valid schedule
    assert (r.total_shortage_slots, r.total_cost) == GREEDY_SMALL
    assert validate(data, r.schedule).passed
    assert r.termination_reason.startswith("GREEDY_SCHEDULE_RETURNED")
    assert "TIME_LIMIT_NO_SOLUTION" in r.termination_reason        # CP-SAT's own reason is kept
    assert r.coverage_proven is False and r.cost_proven is False   # 1 is above the lower bound 0
    assert 0 < r.first_feasible_seconds < 5


def test_better_cp_sat_schedule_wins_and_keeps_its_proofs(small_input, monkeypatch):
    data = load(small_input)
    cp = solve_initial(data, 10, fallback=False)                   # the real optimum, 0 / 11,510
    monkeypatch.setattr("shiftopt.service.runs.solve",
                        fake("OPTIMAL", cp.schedule, cp.total_shortage_slots, cp.total_cost, True, True,
                             reason="ALL_OBJECTIVES_PROVEN"))
    r = solve_initial(data, 10)
    assert r.schedule is cp.schedule and r.status == "OPTIMAL" and r.termination_reason == "ALL_OBJECTIVES_PROVEN"
    assert r.first_feasible_seconds < 0.2 + 1                       # the greedy's earlier schedule counts


def test_worse_cp_sat_schedule_loses_to_the_greedy(small_input, monkeypatch):
    """CP-SAT returns the greedy's real schedule (1 / 12,605); the greedy is made to return the
    optimum. The better one, by the independent checker's totals, is returned."""
    data = load(small_input)
    g = greedy_schedule(data)
    best = solve_initial(data, 10, fallback=False)
    monkeypatch.setattr("shiftopt.service.runs.solve",
                        fake("FEASIBLE", g.schedule, *GREEDY_SMALL, False, False, reason="TIME_LIMIT_COVERAGE_NOT_PROVEN"))
    better = replace(g, schedule=best.schedule, total_shortage_slots=0, total_cost=best.total_cost)
    monkeypatch.setattr("shiftopt.service.runs.greedy_schedule", lambda *a, **k: better)
    r = solve_initial(data, 5)
    assert (r.total_shortage_slots, r.total_cost) == (0, best.total_cost) and r.status == "FEASIBLE"
    assert r.coverage_proven is True                                # 0 equals the flow bound
    assert any("better than CP-SAT's" in d for d in r.diagnostics)


def test_engine_totals_the_checker_does_not_confirm_are_never_compared(small_input, monkeypatch):
    """An engine bug (wrong totals) is not hidden by the greedy: CP-SAT's result is kept, and the
    run service reports it as ERROR (SCRUM-106)."""
    data = load(small_input)
    g = greedy_schedule(data)
    monkeypatch.setattr("shiftopt.service.runs.solve", fake("FEASIBLE", g.schedule, 55, 1.0, False, False, reason="BUG"))
    assert solve_initial(data, 5).termination_reason == "BUG"


def test_tie_goes_to_cp_sat(small_input, monkeypatch):
    data = load(small_input)
    g = greedy_schedule(data)
    monkeypatch.setattr("shiftopt.service.runs.solve",
                        fake("FEASIBLE", g.schedule, *GREEDY_SMALL, False, False, reason="CP"))
    assert solve_initial(data, 5).termination_reason == "CP"


def test_infeasibility_claim_against_a_valid_schedule_is_an_error(small_input, monkeypatch):
    monkeypatch.setattr("shiftopt.service.runs.solve", fake("INFEASIBLE", reason="INFEASIBILITY_PROVEN"))
    r = solve_initial(load(small_input), 5)
    assert r.status == "ERROR" and r.schedule is None


def test_infeasible_file_is_still_infeasible(infeasible_input):
    r = solve_initial(load(infeasible_input), 5)
    assert r.status == "INFEASIBLE" and r.termination_reason == "INFEASIBILITY_PROVEN"


@pytest.mark.parametrize("budget", [0.01, 0.2])
def test_tiny_budget_is_kept_and_never_infeasible(large_input, budget):
    data = load(large_input)
    t = time.perf_counter()
    r = solve_initial(data, budget)
    assert time.perf_counter() - t < budget + 0.1                   # the greedy stops at the deadline
    assert r.status in ("NO_SOLUTION_FOUND", "FEASIBLE")
    assert r.total_shortage_slots is None or validate(data, r.schedule).passed


def test_greedy_stops_at_its_deadline(large_input):
    g = greedy_schedule(load(large_input), deadline=time.perf_counter() + 0.01)
    assert g.status == "NO_SOLUTION_FOUND" and "time budget ended" in g.message


def test_flow_bound_proves_coverage_and_a_proven_cost_stage(large_input, monkeypatch):
    """Shortage 24 equals the flow bound on Large_50, so coverage is proven; with the cost
    stage proven on that shortage, the whole run is OPTIMAL (docs/model.md section 10)."""
    data = load(large_input)
    ls = improve(data, 3.0, seed=0)                                 # a valid schedule with shortage 24
    assert ls.total_shortage_slots == 24
    stages = [StageReport("coverage", "FEASIBLE", 24, 20, False, 1.0), StageReport("cost", "OPTIMAL", 1, 1, True, 1.0)]
    monkeypatch.setattr("shiftopt.service.runs.solve",
                        fake("FEASIBLE", ls.schedule, 24, ls.total_cost, False, False, stages,
                             reason="TIME_LIMIT_COVERAGE_NOT_PROVEN"))
    r = solve_initial(data, 5)
    assert r.coverage_proven is True and r.cost_proven is True and r.status == "OPTIMAL"
    assert "flow lower bound" in r.termination_reason


def test_cp_sat_alone_for_the_experiment_report(small_input, monkeypatch):
    calls = []
    monkeypatch.setattr("shiftopt.service.runs.greedy_schedule", lambda *a, **k: calls.append(1))
    solve_initial(load(small_input), 5, fallback=False)
    assert calls == []


def test_run_stores_the_greedy_schedule_as_a_checked_draft(store, monkeypatch):
    monkeypatch.setattr("shiftopt.service.runs.solve", fake("NO_SOLUTION_FOUND", reason="TIME_LIMIT_NO_SOLUTION"))
    run = run_initial(store, 5).run
    assert run.status == "FEASIBLE" and run.validation_passed is True and run.schedule_version
    assert run.termination_reason.startswith("GREEDY_SCHEDULE_RETURNED")
    assert run.coverage_proven is False and run.cost_proven is False
