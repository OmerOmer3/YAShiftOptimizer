"""Command-line entry point (SCRUM-17). Runs without the chat client (spec section 4),
so the optimizer can be measured in isolation (spec section 9).

    shiftopt import samples/Input_Small_10.xlsx
    shiftopt solve --time-budget 60 [--workers 8] [--seed 0] [--input FILE]
    shiftopt runs
    shiftopt show-run RUN-0001
    shiftopt validate samples/Input_Small_10.xlsx samples/Output_Small_10.xlsx
    shiftopt export RUN-0001 out.xlsx        (or a schedule version, SV-0001)
    shiftopt approve SV-0001                 (make a draft the active schedule)
    shiftopt log [--limit 20]                (recorded approvals and changes, newest first)
    shiftopt lock E003 2026-11-04            (lock a future shift of the active schedule; also: Wednesday)
    shiftopt unlock E003 2026-11-04
    shiftopt absence E003 Wednesday          (report a full-day absence; the shift is removed in the repair)
    shiftopt absences                        (reported absences and whether a repair was approved)
    shiftopt repair --time-budget 30         (propose a repair draft for the open absences, or re-plan after a buffer)
    shiftopt buffer Tuesday 18 22 2 --reason "basketball game"
                                             (decision support: plan 2 more employees on Tuesday 18:00-22:00)
    shiftopt compare SV-0002                 (what a draft changes, and shortage and cost before and after)
    shiftopt greedy [--compare RUN-0001] [--local-search SECONDS --seed N]
                                             (greedy baseline, optionally improved by local search, next to an engine run)
    shiftopt experiment --out results        (experiments for the report: same data and budget for every method)
    shiftopt generate-input --seed 7 --out week.xlsx  (a valid input unlike the samples, for testing)
    shiftopt --now 2026-11-03T07:00 ...      (fixed current time for demos; default: the computer's clock)

Exit codes: 0 success, 1 a schedule failed validation, no schedule was produced or an
approval or a lock was refused,
2 the input file is invalid or missing, or the run to export does not exist.
"""
from __future__ import annotations

import argparse
import sys

from shiftopt import clock
from shiftopt.baseline import greedy_schedule, improve
from shiftopt.db import Store
from shiftopt.engine.solver import DEFAULT_SEED, DEFAULT_WORKERS
from shiftopt.export import ExportError, export_run
from shiftopt.ingest import import_workbook, read_input
from shiftopt.ingest.schedule_reader import read_schedule
from shiftopt.service import ApprovalRefused, NoActiveInput, approve_draft, run_initial
from shiftopt.service.absence import AbsenceRefused, report_absence
from shiftopt.service.buffer import BufferRefused, add_staffing_buffer
from shiftopt.service.locks import LockRefused, set_lock
from shiftopt.service.compare import compare
from shiftopt.service.repair import run_repair
from shiftopt.service.resolve import Unresolved, resolve_date, resolve_employee
from shiftopt.validator import validate


def _flag(v) -> str:
    return "" if v is None else ("TRUE" if v else "FALSE")


def _num(v, fmt="{:g}") -> str:
    """Unavailable metrics are printed empty, not as zero (spec section 9)."""
    return "" if v is None else fmt.format(v)


def _print_import_errors(errors) -> None:
    print("INVALID_INPUT")
    for e in errors:
        print(f"  {e}")


def _cmd_import(a) -> int:
    out = import_workbook(Store(a.db), a.file)
    if out.status != "OK":
        _print_import_errors(out.errors)
        return 2
    print(f"OK  input version {out.input_version} is now active")
    return 0


def _print_run(r) -> None:
    rows = [
        ("RunID", r.run_id), ("InputVersion", r.input_version), ("RunType", r.run_type),
        ("GroupSize", r.group_size), ("SolutionStatus", r.status), ("ApprovalStatus", r.approval_status or ""),
        ("ScheduleVersion", r.schedule_version or ""), ("BaseScheduleVersion", r.base_schedule_version or ""),
        ("TimeBudgetSeconds", _num(r.time_budget_seconds)),
        ("FirstFeasibleSeconds", _num(r.first_feasible_seconds, "{:.2f}")),
        ("OptimizationSeconds", _num(r.optimization_seconds, "{:.2f}")),
        ("TotalShortageSlots", _num(r.total_shortage_slots)),
        ("TotalCost", _num(r.total_cost, "{:,.2f}")),
        ("CoverageOptimalityProven", _flag(r.coverage_proven)),
        ("CostOptimalityProven", _flag(r.cost_proven)),
    ]
    if r.run_type == "REPAIR":
        rows.append(("StabilityOptimalityProven", _flag(r.stability_proven)))
    rows += [
        ("TerminationReason", r.termination_reason),
        ("ValidationPassed", _flag(r.validation_passed)),
    ]
    for k, v in rows:
        print(f"{k:<26}{v}")
    si = r.solver_info
    print(f"{'Solver':<26}{si.get('solver')} {si.get('solver_version')}, workers={si.get('num_workers')}, "
          f"seed={si.get('random_seed')}")
    print(f"{'Machine':<26}{si.get('platform')}, {si.get('cpu_count')} CPUs")
    for d in r.diagnostics:
        print(f"  ! {d}")


def _cmd_solve(a) -> int:
    store = Store(a.db)
    if a.input:
        out = import_workbook(store, a.input)
        if out.status != "OK":
            _print_import_errors(out.errors)
            return 2
    try:
        outcome = run_initial(store, a.time_budget, workers=a.workers, seed=a.seed)
    except NoActiveInput as e:
        print(f"ERROR  {e}. Run 'shiftopt import FILE' first.")
        return 2
    _print_run(outcome.run)
    for v in outcome.violations:
        print(f"  {v}")
    return 0 if outcome.run.schedule_version else 1


def _cmd_greedy(a) -> int:
    """Greedy baseline next to an engine run on the same input (SCRUM-45, spec section 9).

    Rows follow the evaluation order of spec section 9: validity, shortage, cost, time to the
    first valid schedule, run time and proof status. Nothing is stored: the greedy adds no run
    type (RunSummary allows INITIAL or REPAIR only, spec section 8)."""
    store = Store(a.db)
    if a.input:
        out = import_workbook(store, a.input)
        if out.status != "OK":
            _print_import_errors(out.errors)
            return 2
    version = store.active_input_version()
    data = store.load_input(version)
    if data is None:
        print("ERROR  no active input. Run 'shiftopt import FILE' first.")
        return 2
    run = None
    if a.compare:
        run = store.get_run(a.compare)
        if run is None or run.input_version != version:
            print(f"ERROR  {a.compare} is not a run on the active input {version}.")
            return 2
    else:
        same = [r for r in store.list_runs() if r.input_version == version and r.run_type == "INITIAL"]
        run = same[-1] if same else None

    if a.local_search is not None and a.local_search <= 0:
        print("ERROR  --local-search needs a positive number of seconds.")
        return 2
    g = improve(data, a.local_search, seed=a.seed) if a.local_search else greedy_schedule(data)
    label = "Greedy+LS" if a.local_search else "Greedy"
    rows = [
        ("ValidationPassed", _flag(g.validation_passed), _flag(run.validation_passed) if run else ""),
        ("SolutionStatus", g.status, run.status if run else ""),
        ("TotalShortageSlots", _num(g.total_shortage_slots), _num(run.total_shortage_slots) if run else ""),
        ("TotalCost", _num(g.total_cost, "{:,.2f}"), _num(run.total_cost, "{:,.2f}") if run else ""),
        ("FirstFeasibleSeconds", _num(g.first_feasible_seconds, "{:.3f}"),
         _num(run.first_feasible_seconds, "{:.3f}") if run else ""),
        ("RunSeconds", _num(g.total_seconds, "{:.3f}"), _num(run.optimization_seconds, "{:.3f}") if run else ""),
        ("CoverageOptimalityProven", _flag(g.coverage_proven), _flag(run.coverage_proven) if run else ""),
        ("CostOptimalityProven", _flag(g.cost_proven), _flag(run.cost_proven) if run else ""),
    ]
    engine = f"Engine {run.run_id}" if run else "Engine (no run yet)"
    print(f"Input {version}")
    print(f"{'Metric':<26}{label:<20}{engine}")
    for k, gv, ev in rows:
        print(f"{k:<26}{gv:<20}{ev}")
    print(f"{'Settings':<26}{g.run_settings}")
    if run:
        si = run.solver_info
        print(f"{'':<26}engine: {si.get('solver')} {si.get('solver_version')}, workers={si.get('num_workers')}, "
              f"seed={si.get('random_seed')}, budget {_num(run.time_budget_seconds)} s")
    else:
        print(f"{'':<26}run 'shiftopt solve --time-budget N' on this input to compare with the engine")
    print(g.message)
    for v in g.violations:
        print(f"  {v}")
    return 0 if g.status == "FEASIBLE" else 1


def _cmd_runs(a) -> int:
    runs = Store(a.db).list_runs()
    if not runs:
        print("No runs yet.")
        return 0
    print(f"{'RunID':<10}{'Input':<9}{'Status':<19}{'Shortage':>9}{'Cost':>12}{'Seconds':>9}  Version")
    for r in runs:
        print(f"{r.run_id:<10}{r.input_version:<9}{r.status:<19}{_num(r.total_shortage_slots):>9}"
              f"{_num(r.total_cost, '{:,.2f}'):>12}{r.optimization_seconds:>9.2f}  "
              f"{r.schedule_version or '-'} {r.approval_status or ''}")
    return 0


def _cmd_show_run(a) -> int:
    r = Store(a.db).get_run(a.run_id)
    if r is None:
        print(f"ERROR  run {a.run_id} not found")
        return 2
    _print_run(r)
    return 0


def _cmd_validate(a) -> int:
    res = read_input(a.input)
    if not res.ok:
        _print_import_errors(res.errors)
        return 2
    rep = validate(res.data, read_schedule(a.schedule), group_size=a.group_size)
    m = rep.metrics
    print(f"ValidationPassed    {rep.passed}")
    print(f"Shifts              {m.shift_count}")
    print(f"PaidHours           {m.total_paid_hours:g}")
    print(f"TotalCost           {m.total_cost:,.2f}")
    print(f"TotalShortageSlots  {m.total_shortage_slots}  ({m.shortage_employee_hours:g} employee-hours)")
    if m.min_preference_rate is not None:
        print(f"MinPreferenceRate   {m.min_preference_rate:.0%}")
    for v in rep.violations:
        print(f"  {v}")
    return 0 if rep.passed else 1


def _cmd_export(a) -> int:
    try:
        out = export_run(Store(a.db), a.ref, a.file)
    except ExportError as e:
        print(f"ERROR  {e}")
        return 2
    print(f"OK  exported {a.ref} to {out}")
    return 0


def _cmd_approve(a) -> int:
    try:
        out = approve_draft(Store(a.db), a.version)
    except ApprovalRefused as e:
        print(f"REFUSED  {e.code}: {e.message}")
        for d in e.details:
            print(f"  {d}")
        return 1
    replaced = f", replaces {out.replaced_version}" if out.replaced_version else ""
    print(f"OK  {out.schedule_version} APPROVED and active at {out.approved_at:%Y-%m-%d %H:%M:%S}{replaced}")
    return 0


def _cmd_log(a) -> int:
    entries = Store(a.db).list_audit(limit=a.limit)
    if not entries:
        print("No changes recorded yet.")
        return 0
    for e in entries:
        replaced = f" (replaced {e['replaced_version']})" if e["replaced_version"] else ""
        d = e["details"]
        cost = d.get("total_cost")
        extra = "" if cost is None else f"  cost {cost:,.2f}, shortage {d.get('total_shortage_slots')}"
        if d.get("employee_id"):
            extra = f"  {d['employee_id']} {d['date']} {d.get('shift_id', '')} {d.get('absence_id', '')}".rstrip()
        print(f"{e['entry_id']}  {e['at']:%Y-%m-%d %H:%M:%S}  {e['action']:<9} {e['schedule_version']}{replaced}"
              f"  {e['run_id'] or ''}{extra}")
    return 0


def _cmd_lock(a) -> int:
    store = Store(a.db)
    active = store.active_schedule_version()
    if active is None:
        print("REFUSED  NOT_FOUND: there is no active schedule yet; approve a draft first.")
        return 1
    data = store.load_input(store.schedule_version_info(active)["input_version"])
    locked = a.cmd == "lock"
    try:
        out = set_lock(store, resolve_employee(data, a.employee), resolve_date(data, a.date), locked)
    except Unresolved as e:
        print(f"REFUSED  {e.code}: {e.message}")
        if e.candidates:
            print("  choices: " + ", ".join(e.candidates))
        return 1
    except LockRefused as e:
        print(f"REFUSED  {e.code}: {e.message}")
        return 1
    state = "locked" if out.is_locked else "unlocked"
    note = "" if out.changed else f" (already {state}; nothing recorded)"
    print(f"OK  {out.employee_id} {out.date.isoformat()} {out.shift_id} {out.start}-{out.end} in "
          f"{out.schedule_version} is {state}{note}")
    return 0


def _cmd_absence(a) -> int:
    store = Store(a.db)
    active = store.active_schedule_version()
    if active is None:
        print("REFUSED  NOT_FOUND: there is no active schedule yet; approve a draft first.")
        return 1
    data = store.load_input(store.schedule_version_info(active)["input_version"])
    try:
        out = report_absence(store, resolve_employee(data, a.employee), resolve_date(data, a.date))
    except Unresolved as e:
        print(f"REFUSED  {e.code}: {e.message}")
        if e.candidates:
            print("  choices: " + ", ".join(e.candidates))
        return 1
    except AbsenceRefused as e:
        print(f"REFUSED  {e.code}: {e.message}")
        return 1
    print(("OK  " if out.absence_id else "NO CHANGE  ") + out.message)
    return 0


def _cmd_buffer(a) -> int:
    store = Store(a.db)
    data = store.load_input()
    if data is None:
        print("REFUSED  NO_ACTIVE_INPUT: no input has been imported yet.")
        return 1
    try:
        out = add_staffing_buffer(store, resolve_date(data, a.date), a.from_hour, a.to_hour, a.extra, a.reason)
    except Unresolved as e:
        print(f"REFUSED  {e.code}: {e.message}")
        if e.candidates:
            print("  choices: " + ", ".join(e.candidates))
        return 1
    except BufferRefused as e:
        print(f"REFUSED  {e.code}: {e.message}")
        for d in e.details:
            print(f"  {d}")
        return 1
    print(f"OK  input version {out.input_version} (from {out.derived_from}) is now active: {out.note}")
    for c in out.changes:
        print(f"  {c.date.isoformat()} {c.hour_start // 60:02d}:00  RequiredEmployees {c.before} -> {c.after}")
    print(out.next_step)
    return 0


def _cmd_repair(a) -> int:
    try:
        out = run_repair(Store(a.db), a.time_budget, workers=a.workers, seed=a.seed)
    except AbsenceRefused as e:
        print(f"REFUSED  {e.code}: {e.message}")
        return 1
    if out.run is None:
        print("NO REPAIR  " + out.message)
        return 1
    _print_run(out.run)
    if out.changed_assignments is not None:
        print(f"{'ChangedAssignments':<26}{out.changed_assignments}")
    print(out.message)
    return 0 if out.run.schedule_version else 1


def _cmd_compare(a) -> int:
    try:
        c = compare(Store(a.db), a.ref)
    except Unresolved as e:
        print(f"REFUSED  {e.code}: {e.message}")
        if e.candidates:
            print("  choices: " + ", ".join(e.candidates))
        return 1
    print(f"{c.draft} ({c.run_type}, {c.draft_status}) compared with {c.compared_with or 'nothing'}")
    if c.note:
        print(c.note)
    if c.before:
        print(f"{'':<16}{'before':>12}{'after':>12}")
        print(f"{'Shortage slots':<16}{c.before.shortage_slots:>12}{c.after.shortage_slots:>12}")
        print(f"{'Cost':<16}{c.before.cost:>12,.2f}{c.after.cost:>12,.2f}")
        print(f"{'Shifts':<16}{c.before.shifts:>12}{c.after.shifts:>12}")
        print(f"ChangedAssignments {c.diff.changed_assignments}")
        for x in c.diff.changes:
            print(f"  {x.kind:<17}{x.employee_id:<8}{x.date.isoformat()}  {x.before or '-':<18} -> {x.after or '-'}")
        for x in c.diff.break_moves:
            print(f"  {'BREAK_MOVED':<17}{x.employee_id:<8}{x.date.isoformat()}  {', '.join(x.before)} -> "
                  f"{', '.join(x.after)} (not counted)")
    return 0


def _cmd_absences(a) -> int:
    rows = Store(a.db).list_absences()
    if not rows:
        print("No absences reported.")
        return 0
    print(f"{'Absence':<9}{'Employee':<10}{'Date':<12}{'Shift':<12}{'Status':<10}Resolved by")
    for r in rows:
        print(f"{r['absence_id']:<9}{r['employee_id']:<10}{r['date'].isoformat():<12}{r['shift_id']:<12}"
              f"{r['status']:<10}{r['resolved_by_version'] or ''}")
    return 0


def main(argv=None) -> int:
    p = argparse.ArgumentParser(prog="shiftopt")
    p.add_argument("--db", default="shiftopt.db", help="SQLite file or SQLAlchemy URL (default shiftopt.db)")
    p.add_argument("--now", default=None, help="fixed current time, e.g. 2026-11-03T07:00 (env SHIFTOPT_NOW; "
                                               "default: the computer's clock)")
    sub = p.add_subparsers(dest="cmd", required=True)

    pi = sub.add_parser("import", help="validate an input workbook and store it as the active input version")
    pi.add_argument("file")
    pi.set_defaults(fn=_cmd_import)

    ps = sub.add_parser("solve", help="create a draft schedule for the active input within a time budget")
    ps.add_argument("--time-budget", type=float, required=True, help="seconds shared by all stages")
    ps.add_argument("--workers", type=int, default=DEFAULT_WORKERS, help=f"CP-SAT threads (default {DEFAULT_WORKERS})")
    ps.add_argument("--seed", type=int, default=DEFAULT_SEED, help=f"random seed (default {DEFAULT_SEED})")
    ps.add_argument("--input", help="import this workbook first (import time is not measured)")
    ps.set_defaults(fn=_cmd_solve)

    pg = sub.add_parser("greedy", help="run the greedy baseline on the active input and compare it with an engine run")
    pg.add_argument("--compare", help="engine run to compare with (default: the latest initial run on this input)")
    pg.add_argument("--input", help="import this workbook first (import time is not measured)")
    pg.add_argument("--local-search", type=float, metavar="SECONDS",
                    help="improve the greedy schedule by local search within this time budget")
    pg.add_argument("--seed", type=int, default=0, help="random seed for the local search (default 0)")
    pg.set_defaults(fn=_cmd_greedy)

    from shiftopt import experiments
    px = sub.add_parser("experiment", help="run the experiments for the report (same data and budget for every method)")
    experiments.build_parser(px)
    px.set_defaults(fn=lambda a: experiments.main_from_args(a))

    from shiftopt import generate as gen
    pgi = sub.add_parser("generate-input", help="write a valid input workbook unlike the course samples, for testing")
    gen.build_parser(pgi)
    pgi.set_defaults(fn=lambda a: gen.main_from_args(a))

    pr = sub.add_parser("runs", help="list stored runs")
    pr.set_defaults(fn=_cmd_runs)

    psr = sub.add_parser("show-run", help="show one run in RunSummary form")
    psr.add_argument("run_id")
    psr.set_defaults(fn=_cmd_show_run)

    pv = sub.add_parser("validate", help="check a schedule workbook against an input workbook")
    pv.add_argument("input")
    pv.add_argument("schedule")
    pv.add_argument("--group-size", type=int, default=2, choices=[2, 3])
    pv.set_defaults(fn=_cmd_validate)

    pe = sub.add_parser("export", help="write a run or schedule version as an Excel file in the output schema")
    pe.add_argument("ref", help="run ID (RUN-0001) or schedule version (SV-0001)")
    pe.add_argument("file", help="output .xlsx path")
    pe.set_defaults(fn=_cmd_export)

    pa = sub.add_parser("approve", help="approve a draft so that it becomes the active schedule")
    pa.add_argument("version", help="schedule version, e.g. SV-0001")
    pa.set_defaults(fn=_cmd_approve)

    pl = sub.add_parser("log", help="list recorded approvals and changes, newest first")
    pl.add_argument("--limit", type=int, default=20)
    pl.set_defaults(fn=_cmd_log)

    for name in ("lock", "unlock"):
        pk = sub.add_parser(name, help=f"{name} a future shift of the active schedule")
        pk.add_argument("employee", help="employee ID or name")
        pk.add_argument("date", help="date (2026-11-04) or day name in the planning week")
        pk.set_defaults(fn=_cmd_lock)

    pab = sub.add_parser("absence", help="report a full-day absence (before the shift starts)")
    pab.add_argument("employee", help="employee ID or name")
    pab.add_argument("date", help="date (2026-11-04) or day name in the planning week")
    pab.set_defaults(fn=_cmd_absence)

    pbf = sub.add_parser("buffer", help="decision support: plan more (or fewer) employees in some hours of one day")
    pbf.add_argument("date", help="date (2026-11-03) or day name in the planning week")
    pbf.add_argument("from_hour", type=int, help="first hour, e.g. 18")
    pbf.add_argument("to_hour", type=int, help="end hour, not included, e.g. 22")
    pbf.add_argument("extra", type=int, help="employees to add per hour (negative: fewer)")
    pbf.add_argument("--reason", default=None, help="why, recorded with the new input version")
    pbf.set_defaults(fn=_cmd_buffer)

    prp = sub.add_parser("repair", help="propose a repair draft for the open absences, or re-plan after a buffer")
    prp.add_argument("--time-budget", type=float, default=30, help="seconds shared by all stages (default 30)")
    prp.add_argument("--workers", type=int, default=DEFAULT_WORKERS)
    prp.add_argument("--seed", type=int, default=DEFAULT_SEED)
    prp.set_defaults(fn=_cmd_repair)

    pcm = sub.add_parser("compare", help="compare a draft with the schedule it would replace")
    pcm.add_argument("ref", nargs="?", default=None, help="SV-0002, RUN-0002, 'latest' (default: the draft)")
    pcm.set_defaults(fn=_cmd_compare)

    pal = sub.add_parser("absences", help="list reported absences")
    pal.set_defaults(fn=_cmd_absences)

    a = p.parse_args(argv)
    if a.cmd == "solve" and a.time_budget <= 0:
        p.error("--time-budget must be positive")
    if a.now:
        try:
            clock.set_now(a.now)
        except ValueError as e:
            p.error(str(e))
    try:
        return a.fn(a)
    finally:
        if a.now:
            clock.set_now(None)   # a fixed time applies to this command only


if __name__ == "__main__":
    sys.exit(main())
