"""Experiment runner for the report (SCRUM-46; spec sections 9 and 10, deliverable 5).

    shiftopt experiment --out results/ [--budget 20 --large-budgets 20,60 --seeds 0,1,2]

Runs every method on the same data with the same time budget and writes results.csv and
results.md. Methods:

* Engine: the system's run, through the same service as `shiftopt solve` (run_initial): the
  greedy first, then CP-SAT, returning the better schedule (SCRUM-135). The time is
  exactly the time the system reports: from entering the optimization on input that is already
  imported and validated, including model building, solving and the independent check. Import,
  the language model, approval and export are outside the measurement (spec section 9).
* Greedy: the greedy baseline. It has no time budget; it ends when its single pass ends.
* Greedy+LS: greedy plus local search, which uses the whole budget.

Every run also writes bounds.csv: the flow lower bound on shortage for each input file
(docs/model.md section 10). No valid schedule has less shortage, so it shows how far a result
can be from the least possible shortage even without a proof. `--cases bounds` writes it alone.

Cases: Input_Small_10, Input_Large_50 at each budget in --large-budgets, Input_Infeasible, a
time-out case (Input_Large_50 with --timeout-budget seconds, too short to prove anything) and a
repair (an absence on the approved Small_10 schedule; the number of changes comes before cost).

Rows follow the evaluation order of spec section 9: validity first (an invalid schedule is not
compared), then shortage, changes (repair only), cost, time to the first valid schedule, run time
and proof status. Unavailable metrics are empty, never 0. A method that finds no schedule is
reported as such; that never means that no schedule exists.
"""
from __future__ import annotations

import argparse
import csv
import datetime as dt
import os
import platform
import statistics
import tempfile
from dataclasses import dataclass, field
from pathlib import Path

from shiftopt.baseline import greedy_schedule, improve
from shiftopt.bounds import shortage_lower_bound
from shiftopt.db import Store
from shiftopt.engine.solver import solver_info
from shiftopt.ingest import import_workbook

SAMPLES = Path(__file__).resolve().parent.parent / "samples"
ENGINE_WORKERS = 8
REPAIR_NOW = dt.datetime(2026, 10, 31, 12, 0)   # before the sample week, so no shift has started
REPAIR_ABSENCE = ("E001", dt.date(2026, 11, 4))

FIELDS = ["case", "method", "budget_s", "seed", "valid", "status", "shortage", "changes", "cost",
          "first_valid_s", "run_s", "coverage_proven", "cost_proven", "termination", "settings"]


@dataclass
class Row:
    case: str
    method: str
    budget_s: float
    seed: int | None
    valid: bool | None
    status: str
    shortage: int | None
    cost: float | None
    first_valid_s: float | None
    run_s: float
    coverage_proven: bool | None
    cost_proven: bool | None
    termination: str = ""
    settings: str = ""
    changes: int | None = None
    extra: dict = field(default_factory=dict)

    def as_csv(self) -> dict:
        def f(v, fmt="{}"):
            if v is None:
                return ""          # unavailable is empty, not 0 (spec section 9)
            if isinstance(v, bool):
                return "TRUE" if v else "FALSE"
            return fmt.format(v)
        return {"case": self.case, "method": self.method, "budget_s": f(self.budget_s, "{:g}"),
                "seed": f(self.seed), "valid": f(self.valid), "status": self.status,
                "shortage": f(self.shortage), "changes": f(self.changes), "cost": f(self.cost, "{:.2f}"),
                "first_valid_s": f(self.first_valid_s, "{:.3f}"), "run_s": f(self.run_s, "{:.3f}"),
                "coverage_proven": f(self.coverage_proven), "cost_proven": f(self.cost_proven),
                "termination": self.termination, "settings": self.settings}


def hardware() -> dict:
    cpu = platform.processor() or ""
    try:
        with open("/proc/cpuinfo", encoding="utf-8") as fh:
            cpu = next((line.split(":", 1)[1].strip() for line in fh if line.startswith("model name")), cpu)
    except OSError:
        pass
    info = solver_info(ENGINE_WORKERS, 0)
    return {"machine": platform.platform(), "cpu": cpu or "unknown", "logical_cpus": os.cpu_count(),
            "python": platform.python_version(), "solver": f"{info.get('solver')} {info.get('solver_version')}",
            "engine_workers": ENGINE_WORKERS, "date": dt.datetime.now().strftime("%Y-%m-%d %H:%M")}


def _store(tmp: Path, name: str, workbook: Path) -> Store:
    store = Store(tmp / f"{name}.db")
    out = import_workbook(store, workbook)
    if out.status != "OK":
        raise RuntimeError(f"{workbook.name} did not import: {out.errors[:3]}")
    return store


def engine_row(case: str, store: Store, budget: float, seed: int, *, fallback: bool = True) -> Row:
    from shiftopt.service.runs import run_initial
    r = run_initial(store, budget, workers=ENGINE_WORKERS, seed=seed, fallback=fallback).run
    si = r.solver_info
    return Row(case, "Engine" if fallback else "CP-SAT alone", budget, seed, r.validation_passed, r.status, r.total_shortage_slots,
               r.total_cost, r.first_feasible_seconds, r.optimization_seconds, r.coverage_proven, r.cost_proven,
               r.termination_reason, f"{si.get('solver')} {si.get('solver_version')}, workers={si.get('num_workers')}, "
                                     f"seed={si.get('random_seed')}", extra={"run": r})


def baseline_row(case: str, method: str, g, budget: float, seed: int | None) -> Row:
    return Row(case, method, budget, seed, g.validation_passed if g.status != "NO_SOLUTION_FOUND" else None,
               g.status, g.total_shortage_slots, g.total_cost, g.first_feasible_seconds, g.total_seconds,
               g.coverage_proven, g.cost_proven, "", g.run_settings)


def run_case(case: str, workbook: Path, budget: float, seeds: list[int], tmp: Path, log) -> list[Row]:
    store = _store(tmp, f"{case}-{budget:g}".replace(" ", "_").replace(",", ""), workbook)
    data = store.load_input(store.active_input_version())
    rows = []
    for seed in seeds:
        rows.append(engine_row(case, store, budget, seed))
        log(rows[-1])
    for seed in seeds:
        rows.append(engine_row(case, store, budget, seed, fallback=False))
        log(rows[-1])
    rows.append(baseline_row(case, "Greedy", greedy_schedule(data), budget, None))
    log(rows[-1])
    for seed in seeds:
        rows.append(baseline_row(case, "Greedy+LS", improve(data, budget, seed=seed), budget, seed))
        log(rows[-1])
    return rows


def run_repair_case(budget: float, seed: int, tmp: Path, log) -> list[Row]:
    """An absence on the approved Small_10 schedule. No baseline repairs, so the engine only."""
    from shiftopt.service.absence import report_absence
    from shiftopt.service.approve import approve_draft
    from shiftopt.service.repair import run_repair
    store = _store(tmp, "repair", SAMPLES / "Input_Small_10.xlsx")
    first = engine_row("Repair setup", store, budget, seed).extra["run"]
    approve_draft(store, first.schedule_version)
    eid, day = REPAIR_ABSENCE
    report_absence(store, eid, day, now=REPAIR_NOW)
    out = run_repair(store, budget, workers=ENGINE_WORKERS, seed=seed, now=REPAIR_NOW)
    r = out.run
    si = r.solver_info
    row = Row(f"Repair: {eid} absent {day.isoformat()} (Small_10)", "Engine", budget, seed,
              r.validation_passed, r.status, r.total_shortage_slots, r.total_cost, r.first_feasible_seconds,
              r.optimization_seconds, r.coverage_proven, r.cost_proven, r.termination_reason if out.mode in r.termination_reason else f"{r.termination_reason}; {out.mode}",
              f"{si.get('solver')} {si.get('solver_version')}, workers={si.get('num_workers')}, "
              f"seed={si.get('random_seed')}", changes=out.changed_assignments)
    log(row)
    return [row]


def run_generated(args, out_dir: Path) -> None:
    """The engine on generated inputs unlike the samples (SCRUM-139): import, solve within the
    budget, the independent check, and the flow lower bound. Writes generated.csv."""
    from shiftopt.bounds import shortage_lower_bound as lb
    from shiftopt.generate import generate
    from shiftopt.service.runs import run_initial
    a, _, b = str(args.generated_seeds).partition("-")
    seeds = range(int(a), int(b or a) + 1)
    with tempfile.TemporaryDirectory() as t, open(out_dir / "generated.csv", "w", newline="", encoding="utf-8") as fh:
        w = csv.writer(fh)
        w.writerow(["seed", "employees", "activity_days", "templates", "import", "status", "valid", "shortage",
                    "shortage_lower_bound", "cost", "first_valid_s", "run_s", "termination"])
        for seed in seeds:
            path = Path(t) / f"gen_{seed}.xlsx"
            generate(seed).save(path)
            store = Store(Path(t) / f"gen_{seed}.db")
            out = import_workbook(store, path)
            if out.status != "OK":
                w.writerow([seed, "", "", "", out.status] + [""] * 8)
                continue
            data = store.load_input(out.input_version)
            r = run_initial(store, args.budget, workers=ENGINE_WORKERS, seed=args.seeds[0]).run
            row = [seed, len(data.employees), len({d for d, _ in data.demand}), len(data.templates), "OK",
                   r.status, _md_value(r.validation_passed), _md_value(r.total_shortage_slots), lb(data).total,
                   _md_value(r.total_cost, "{:.2f}"), _md_value(r.first_feasible_seconds, "{:.3f}"),
                   f"{r.optimization_seconds:.3f}", r.termination_reason]
            w.writerow(row)
            print("generated", *row, flush=True)
    print(f"Wrote {out_dir / 'generated.csv'}")


def _md_value(v, fmt="{}"):
    if v is None:
        return ""
    if isinstance(v, bool):
        return "yes" if v else "no"
    return fmt.format(v)


def to_markdown(rows: list[Row], hw: dict, args) -> str:
    out = ["# Experiment results", "",
           f"Generated by `shiftopt experiment` on {hw['date']}.", "",
           "| Setting | Value |", "| --- | --- |"]
    for k in ("machine", "cpu", "logical_cpus", "python", "solver", "engine_workers"):
        out.append(f"| {k} | {hw[k]} |")
    out += ["| seeds | " + ", ".join(map(str, args.seeds)) + " |", "",
            "Columns in the evaluation order of spec section 9. Empty means not available (never 0).", "",
            "| Case | Method | Budget s | Seed | Valid | Status | Shortage | Changes | Cost | First valid s "
            "| Run s | Coverage proven | Cost proven |",
            "| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |"]
    for r in rows:
        out.append(f"| {r.case} | {r.method} | {r.budget_s:g} | {_md_value(r.seed)} | {_md_value(r.valid)} | "
                   f"{r.status} | {_md_value(r.shortage)} | {_md_value(r.changes)} | {_md_value(r.cost, '{:,.2f}')} | "
                   f"{_md_value(r.first_valid_s, '{:.3f}')} | {r.run_s:.3f} | {_md_value(r.coverage_proven)} | "
                   f"{_md_value(r.cost_proven)} |")
    out += ["", "## Summary over seeds (valid results only)", "",
            "| Case | Method | Budget s | Shortage | Cost: median (min-max) | First valid s: median | Run s: median |",
            "| --- | --- | --- | --- | --- | --- | --- |"]
    groups: dict = {}
    for r in rows:
        groups.setdefault((r.case, r.method, r.budget_s), []).append(r)
    for (case, method, budget), rs in groups.items():
        ok = [r for r in rs if r.valid and r.cost is not None]
        if not ok:
            out.append(f"| {case} | {method} | {budget:g} | no valid schedule ({rs[0].status}) |  |  |  |")
            continue
        costs = [r.cost for r in ok]
        short = sorted({r.shortage for r in ok})
        out.append(f"| {case} | {method} | {budget:g} | {'-'.join(map(str, short))} | "
                   f"{statistics.median(costs):,.2f} ({min(costs):,.2f}-{max(costs):,.2f}) | "
                   f"{statistics.median(r.first_valid_s for r in ok):.3f} | "
                   f"{statistics.median(r.run_s for r in ok):.3f} |")
    out += ["", "A greedy or local-search result without a schedule (NO_SOLUTION_FOUND) does not show that "
            "no valid schedule exists; only the engine's INFEASIBLE is a proof (spec section 9).", ""]
    return "\n".join(out)


def build_parser(p: argparse.ArgumentParser | None = None) -> argparse.ArgumentParser:
    p = p or argparse.ArgumentParser(prog="shiftopt experiment", description=__doc__.splitlines()[0])
    p.add_argument("--out", default="experiment-results", help="folder for results.csv and results.md")
    p.add_argument("--budget", type=float, default=20, help="budget for Small_10, Infeasible and the repair")
    p.add_argument("--large-budgets", default="20,60", help="comma-separated budgets for Large_50")
    p.add_argument("--timeout-budget", type=float, default=1.0,
                   help="a budget too short to prove anything on Large_50 (the time-out case)")
    p.add_argument("--seeds", default="0,1,2", help="comma-separated seeds for the engine and the local search")
    p.add_argument("--generated-seeds", default="1-20", help="seeds for the 'generated' case, e.g. 1-20")
    p.add_argument("--cases", default="small,large,infeasible,timeout,repair",
                   help="comma-separated subset of: small,large,infeasible,timeout,repair,generated,bounds "
                        "(the bounds are always written; 'bounds' alone writes only them)")
    return p


def run(args) -> list[Row]:
    if isinstance(args.seeds, str):
        args.seeds = [int(s) for s in args.seeds.split(",") if s.strip()]
    large = [float(b) for b in str(args.large_budgets).split(",") if b.strip()]
    cases = {c.strip() for c in args.cases.split(",")}
    out_dir = Path(args.out)
    out_dir.mkdir(parents=True, exist_ok=True)
    hw = hardware()

    def log(r: Row) -> None:
        print(f"{r.case[:40]:<42}{r.method:<17}{r.budget_s:>6g}s seed={_md_value(r.seed):<3} {r.status:<18}"
              f"shortage={_md_value(r.shortage):<4} changes={_md_value(r.changes):<3} cost={_md_value(r.cost, '{:,.2f}'):<11}"
              f"first={_md_value(r.first_valid_s, '{:.3f}'):<7} run={r.run_s:.2f}", flush=True)

    rows: list[Row] = []
    with tempfile.TemporaryDirectory() as t:
        tmp = Path(t)
        if "small" in cases:
            rows += run_case("Input_Small_10", SAMPLES / "Input_Small_10.xlsx", args.budget, args.seeds, tmp, log)
        if "large" in cases:
            for b in large:
                rows += run_case("Input_Large_50", SAMPLES / "Input_Large_50.xlsx", b, args.seeds, tmp, log)
        if "infeasible" in cases:
            rows += run_case("Input_Infeasible", SAMPLES / "Input_Infeasible.xlsx", args.budget, args.seeds[:1],
                             tmp, log)
        if "timeout" in cases:
            rows += run_case("Time-out: Input_Large_50", SAMPLES / "Input_Large_50.xlsx", args.timeout_budget,
                             args.seeds[:1], tmp, log)
        if "repair" in cases:
            rows += run_repair_case(args.budget, args.seeds[0], tmp, log)

    with open(out_dir / "bounds.csv", "w", newline="", encoding="utf-8") as fh:
        w = csv.writer(fh)
        w.writerow(["input", "shortage_lower_bound", "per_day", "seconds"])
        for name in ("Input_Small_10", "Input_Large_50", "Input_Infeasible"):
            store = _store(Path(tempfile.mkdtemp()), "bound", SAMPLES / f"{name}.xlsx")
            b = shortage_lower_bound(store.load_input(store.active_input_version()))
            w.writerow([name, b.total, " ".join(f"{d.isoformat()}:{v}" for d, v in b.per_day.items()),
                        f"{b.seconds:.4f}"])
            print(f"{name:<42}shortage lower bound {b.total} ({b.seconds:.4f} s)", flush=True)
    print(f"Wrote {out_dir / 'bounds.csv'}")
    if "generated" in cases:
        run_generated(args, out_dir)
    if not rows:
        return rows
    with open(out_dir / "results.csv", "w", newline="", encoding="utf-8") as fh:
        w = csv.DictWriter(fh, fieldnames=FIELDS)
        w.writeheader()
        for r in rows:
            w.writerow(r.as_csv())
    (out_dir / "results.md").write_text(to_markdown(rows, hw, args), encoding="utf-8")
    print(f"Wrote {out_dir / 'results.csv'} and {out_dir / 'results.md'}")
    return rows


def main_from_args(args) -> int:
    rows = run(args)
    return 0 if all(r.status != "ERROR" for r in rows) else 1


def main(argv: list[str] | None = None) -> int:
    return main_from_args(build_parser().parse_args(argv))


if __name__ == "__main__":
    raise SystemExit(main())
