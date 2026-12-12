"""Local search on the greedy schedule (SCRUM-45, extra; spec sections 2 and 9)."""
from __future__ import annotations

import random

from shiftopt.baseline import greedy_schedule, improve
from shiftopt.baseline.local_search import _State, _try_move
from shiftopt.cli import main
from shiftopt.db import Store
from shiftopt.domain import MAX_SHIFTS_PER_WEEK
from shiftopt.validator import validate
from tests.test_greedy import LARGE_OPTIMAL_SHORTAGE, SMALL_OPTIMUM, load


def test_every_move_keeps_all_hard_rules_and_exact_totals(small_input):
    """Random moves, each checked by the independent checker; shortage and cost kept exact."""
    data = load(small_input)
    st = _State(data, greedy_schedule(data).schedule)
    rng = random.Random(7)
    done = 0
    while done < 150:
        if _try_move(st, rng) is None:
            continue
        done += 1
        report = validate(data, st.to_schedule())
        assert report.passed, report.violations
        assert st.shortage == report.metrics.total_shortage_slots
        assert st.cost_cents == round(report.metrics.total_cost * 100)


def test_score_orders_shortage_before_cost(small_input):
    """One half-hour of shortage outweighs any possible cost difference (spec section 2)."""
    data = load(small_input)
    st = _State(data, greedy_schedule(data).schedule)
    max_week_cost = max(t.cost for t in data.templates.values()) * MAX_SHIFTS_PER_WEEK * len(data.employees)
    assert st.M > round(max_week_cost * 100)


def test_small_improves_on_greedy_and_proves_nothing(small_input):
    data = load(small_input)
    g = greedy_schedule(data)
    r = improve(data, 3.0, seed=0)
    assert r.status == "FEASIBLE" and r.validation_passed
    assert validate(data, r.schedule).passed
    assert (r.total_shortage_slots, r.total_cost) <= (g.total_shortage_slots, g.total_cost)
    assert (r.total_shortage_slots, r.total_cost) >= SMALL_OPTIMUM
    assert r.coverage_proven is False and r.cost_proven is False
    assert 0 < r.first_feasible_seconds <= r.total_seconds
    assert "seed=0" in r.run_settings and "budget 3 s" in r.run_settings
    assert "does not show that no valid schedule exists" in r.message


def test_large_never_beats_the_proven_shortage(large_input):
    data = load(large_input)
    r = improve(data, 3.0, seed=1)
    assert r.status == "FEASIBLE"
    assert r.total_shortage_slots >= LARGE_OPTIMAL_SHORTAGE
    assert "seed=1" in r.run_settings


def test_infeasible_reports_no_solution_found_not_infeasible(infeasible_input):
    r = improve(load(infeasible_input), 1.0)
    assert r.status == "NO_SOLUTION_FOUND"
    assert r.total_shortage_slots is None and r.total_cost is None


def test_cli_local_search(tmp_path, small_input, capsys):
    db = str(tmp_path / "ls.db")
    assert main(["--db", db, "import", str(small_input)]) == 0
    assert main(["--db", db, "greedy", "--local-search", "1", "--seed", "3"]) == 0
    out = capsys.readouterr().out
    assert "Greedy+LS" in out and "seed=3" in out and "FEASIBLE" in out
    assert Store(db).list_runs() == []  # nothing stored, no run type added (spec section 8)
    assert main(["--db", db, "greedy", "--local-search", "0"]) == 2
