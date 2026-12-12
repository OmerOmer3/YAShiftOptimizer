"""Experiment runner for the report (SCRUM-46; spec sections 9 and 10)."""
from __future__ import annotations

import csv

from shiftopt.cli import main


def test_runner_writes_every_method_with_empty_unavailable_metrics(tmp_path, capsys):
    out = tmp_path / "res"
    assert main(["experiment", "--out", str(out), "--cases", "small,infeasible,repair", "--budget", "2",
                 "--seeds", "0"]) == 0
    rows = list(csv.DictReader(open(out / "results.csv", encoding="utf-8")))
    small = [r for r in rows if r["case"] == "Input_Small_10"]
    assert {r["method"] for r in small} == {"Engine", "CP-SAT alone", "Greedy", "Greedy+LS"}
    assert all(r["valid"] == "TRUE" and r["budget_s"] == "2" for r in small)   # same budget, checked
    inf = {r["method"]: r for r in rows if r["case"] == "Input_Infeasible"}
    assert inf["Engine"]["status"] == "INFEASIBLE" and inf["CP-SAT alone"]["status"] == "INFEASIBLE"
    assert inf["Greedy"]["status"] == "NO_SOLUTION_FOUND"       # never INFEASIBLE for the greedy
    assert inf["Greedy"]["shortage"] == "" and inf["Greedy"]["cost"] == "" and inf["Greedy"]["first_valid_s"] == ""
    rep = [r for r in rows if r["case"].startswith("Repair")]
    assert len(rep) == 1 and rep[0]["changes"] != "" and rep[0]["valid"] == "TRUE"
    bounds = {r["input"]: r for r in csv.DictReader(open(out / "bounds.csv", encoding="utf-8"))}
    assert bounds["Input_Small_10"]["shortage_lower_bound"] == "0"
    assert bounds["Input_Large_50"]["shortage_lower_bound"] == "24"
    md = (out / "results.md").read_text(encoding="utf-8")
    for k in ("machine", "cpu", "solver", "engine_workers", "seeds"):
        assert f"| {k} |" in md                              # hardware, solver, threads, seed (spec 9)
    assert "does not show that no valid schedule exists" in md
