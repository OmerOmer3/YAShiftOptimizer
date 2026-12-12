"""SCRUM-139: the system on generated inputs unlike the course samples (spec sections 5, 6, 9).

The files in tests/generated were written by `shiftopt generate-input --seed N` and are kept in
the repo, so the test does not depend on the generator staying the same. One generator check
confirms that the same seed still writes the same file.
"""
from __future__ import annotations

from pathlib import Path

import openpyxl
import pytest

from shiftopt.bounds import shortage_lower_bound
from shiftopt.cli import main
from shiftopt.db import Store
from shiftopt.export.service import export_run
from shiftopt.generate import generate
from shiftopt.ingest import import_workbook, read_input
from shiftopt.service.runs import run_initial
from shiftopt.validator import validate

GENERATED = Path(__file__).parent / "generated"
# seed: (employees, activity days, expected status). Three activity days make four shifts impossible:
# a valid file with no solution, INFEASIBLE and not INVALID_INPUT (spec section 6).
CASES = {1: (13, 6, "solved"), 5: (44, 5, "solved"), 7: (25, 4, "solved"), 10: (41, 3, "INFEASIBLE"),
         13: (21, 5, "solved"), 20: (48, 6, "solved")}


@pytest.mark.parametrize("seed", sorted(CASES))
def test_generated_week_end_to_end(seed, tmp_path):
    employees, days, expected = CASES[seed]
    store = Store(str(tmp_path / "db.sqlite"))
    out = import_workbook(store, GENERATED / f"gen_{seed:02d}.xlsx")
    assert out.status == "OK", out.errors[:3]                     # every rule of spec sections 5-6 holds
    data = store.load_input(out.input_version)
    assert len(data.employees) == employees and len({d for d, _ in data.demand}) == days

    run = run_initial(store, 5, workers=2, seed=0).run
    assert run.run_type == "INITIAL" and run.optimization_seconds < 5 + 0.5
    if expected == "INFEASIBLE":
        assert run.status == "INFEASIBLE" and run.schedule_version is None
        assert run.total_shortage_slots is None and run.total_cost is None     # empty, not 0
        return
    assert run.status in ("OPTIMAL", "FEASIBLE")                  # a valid schedule within the budget
    schedule = store.load_schedule(run.schedule_version)
    report = validate(data, schedule)
    assert report.passed and run.validation_passed is True
    assert run.total_shortage_slots == report.metrics.total_shortage_slots
    assert run.total_shortage_slots >= shortage_lower_bound(data).total
    path = export_run(store, run.run_id, tmp_path / "out.xlsx")
    wb = openpyxl.load_workbook(path)
    assert {"Schedule", "Coverage", "EmployeeSummary", "RunSummary"} <= set(wb.sheetnames)


def test_same_seed_writes_the_same_file(tmp_path):
    path = tmp_path / "again.xlsx"
    generate(13).save(path)
    fresh, kept = openpyxl.load_workbook(path), openpyxl.load_workbook(GENERATED / "gen_13.xlsx")
    for name in kept.sheetnames:
        assert list(fresh[name].values) == list(kept[name].values), name


@pytest.mark.parametrize("seed", range(100, 130))
def test_every_generated_file_is_valid_input(seed, tmp_path):
    """Fuzz the generator over many seeds: every file must import as OK (spec sections 5-6)."""
    path = tmp_path / "g.xlsx"
    generate(seed).save(path)
    res = read_input(path)
    assert res.ok, res.errors[:3]
    data = res.data
    assert 1 <= len(data.employees) <= 50
    assert all(t.start % 30 == 0 and t.duration_hours in (4, 6, 8) for t in data.templates.values())


def test_cli_generate_input(tmp_path, capsys):
    out = tmp_path / "w.xlsx"
    assert main(["generate-input", "--seed", "3", "--employees", "12", "--days", "5", "--out", str(out)]) == 0
    data = read_input(out).data
    assert len(data.employees) == 12 and len({d for d, _ in data.demand}) == 5
    assert main(["generate-input", "--seed", "3", "--employees", "51", "--out", str(out)]) == 2
