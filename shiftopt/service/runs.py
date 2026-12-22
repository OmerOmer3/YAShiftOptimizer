"""Run service: solve, check independently, store the run and its draft (SCRUM-23).

This is the one place where the optimizer and the independent validator meet. The
engine's answer is never trusted on its own: every schedule is re-checked, and a schedule
that fails the check is not saved as a draft (spec section 4, "do not rely on ... that a
schedule is valid"; ValidationPassed in RunSummary).

Timing follows spec section 9: measurement starts when optimization is entered on data
that was already imported and validated, and includes model building, solving and the
independent check. Import, export and the language model are excluded.
"""
from __future__ import annotations

import datetime as dt
import time
from dataclasses import dataclass, replace

from shiftopt.baseline import greedy_schedule
from shiftopt.bounds import shortage_lower_bound
from shiftopt.db.store import RunRecord, Store
from shiftopt.engine import solve
from shiftopt.engine.solver import (
    COST_STAGE_INFEASIBLE,
    DEFAULT_SEED,
    DEFAULT_WORKERS,
    MIN_STAGE_SECONDS,
    SolveResult,
    solver_info,
)
from shiftopt.validator import validate

GROUP_SIZE = 2  # pair team: no preference objective (spec, "scope" table)


def solve_initial(data, time_budget_s: float, *, workers: int = DEFAULT_WORKERS, seed: int = DEFAULT_SEED,
                  fallback: bool = True) -> SolveResult:
    """The first schedule of a week within one time budget (SCRUM-135; spec section 9).

    The greedy runs first, inside the budget, then CP-SAT uses the rest. The run returns the
    better valid schedule, by shortage and then cost; on a tie CP-SAT's, which carries its
    proofs. So a valid schedule found within the budget is never reported as
    NO_SOLUTION_FOUND, since spec section 9 defines the statuses by the result, not by the
    algorithm. Only CP-SAT can report INFEASIBLE, and only with a proof.

    The flags describe the returned schedule. Coverage is proven when its shortage equals a
    proven lower bound: CP-SAT's proven optimum, or the flow bound (docs/model.md section 10).
    Cost is proven only when CP-SAT proved it for that schedule.

    When the greedy's shortage already equals the flow bound, its coverage is proven optimal,
    so CP-SAT skips the coverage stage and spends the rest of the budget on cost, starting from
    the greedy's schedule (docs/model.md section 5.2). Shortage still comes first (spec
    section 2): the cost stage keeps shortage at that proven minimum.

    fallback=False gives CP-SAT alone, for the experiment report."""
    t0 = time.perf_counter()
    g = greedy_schedule(data, deadline=t0 + time_budget_s) if fallback else None
    has_greedy = g is not None and g.status == "FEASIBLE"
    # The bound is computed inside the budget (spec section 9: the measurement includes all of
    # the computation); it takes about a millisecond (docs/model.md section 10.2).
    lb = shortage_lower_bound(data).total if has_greedy else None
    skip_coverage = has_greedy and g.total_shortage_slots == lb
    greedy_done = time.perf_counter() - t0
    left = time_budget_s - greedy_done
    if fallback and left < MIN_STAGE_SECONDS:
        # Too little time to even build CP-SAT's model: starting it would overrun the budget.
        r = SolveResult(status="NO_SOLUTION_FOUND", schedule=None, time_budget_seconds=time_budget_s,
                        first_feasible_seconds=None, optimization_seconds=0.0, total_shortage_slots=None,
                        total_cost=None, coverage_proven=None, cost_proven=None,
                        termination_reason="TIME_LIMIT_NO_TIME_LEFT_FOR_CP_SAT",
                        solver_info=solver_info(workers, seed))
    elif skip_coverage:
        r = solve(data, max(left, 0.0), workers=workers, seed=seed, proven_shortage=lb, start=g.schedule)
    else:
        r = solve(data, max(left, 0.0), workers=workers, seed=seed)
    total = time.perf_counter() - t0
    # CP-SAT's times are measured from its own start; shift them to the start of this run.
    r = replace(r, time_budget_seconds=time_budget_s, optimization_seconds=total,
                first_feasible_seconds=None if r.first_feasible_seconds is None else r.first_feasible_seconds + greedy_done)
    if skip_coverage and r.stages:
        r.diagnostics.append(f"Coverage proven by the flow lower bound: the greedy's shortage ({lb}) equals it, so "
                             "CP-SAT skipped the coverage stage and spent the budget on cost, starting from the "
                             "greedy's schedule (docs/model.md section 5.2).")
    if not has_greedy:
        if g is not None and g.status == "ERROR":
            r.diagnostics.append("The greedy's schedule failed the independent checker and was not used.")
        return _with_flow_bound(data, r)
    if r.status == "INFEASIBLE":
        # A valid schedule exists, so a proof of infeasibility is a bug: never report it.
        return replace(r, status="ERROR", termination_reason="INFEASIBLE_BUT_GREEDY_FOUND_A_SCHEDULE",
                       diagnostics=r.diagnostics + ["CP-SAT reported INFEASIBLE although the greedy found a "
                                                    "valid schedule."])
    if r.termination_reason == COST_STAGE_INFEASIBLE:
        # The same contradiction: the greedy's checked schedule has the bound's shortage. Report
        # the bug as it is (ERROR, no draft) rather than hide it behind the greedy's schedule.
        return r
    if r.schedule is not None:
        # Compare by what the independent checker confirms, never by the engine's own totals.
        # A schedule or totals the checker does not confirm is an engine bug: return CP-SAT's
        # result as it is, so that run_initial reports it as ERROR (SCRUM-106).
        rep = validate(data, r.schedule, group_size=GROUP_SIZE)
        checked = (rep.metrics.total_shortage_slots, round(rep.metrics.total_cost, 2))
        if not rep.passed or checked != (r.total_shortage_slots, round(r.total_cost or 0, 2)):
            return r
    first = g.first_feasible_seconds if r.first_feasible_seconds is None else min(g.first_feasible_seconds,
                                                                                   r.first_feasible_seconds)
    if r.schedule is not None and (r.total_shortage_slots, r.total_cost) <= (g.total_shortage_slots, g.total_cost):
        return _with_flow_bound(data, replace(r, first_feasible_seconds=first))
    # The greedy's schedule is better, or CP-SAT has none (time ran out, or a technical fault).
    proven_short = r.total_shortage_slots if r.coverage_proven else None
    coverage_proven = g.total_shortage_slots in (proven_short, lb)
    why = ("CP-SAT found no schedule in the remaining time" if r.schedule is None
           else f"its schedule is better than CP-SAT's ({r.total_shortage_slots} / {r.total_cost:,.2f})")
    return replace(r, status="FEASIBLE", schedule=g.schedule, first_feasible_seconds=first,
                   total_shortage_slots=g.total_shortage_slots, total_cost=g.total_cost,
                   coverage_proven=coverage_proven, cost_proven=False,
                   termination_reason=f"GREEDY_SCHEDULE_RETURNED (CP-SAT: {r.termination_reason})",
                   diagnostics=r.diagnostics + [f"The greedy schedule is returned: {why}."])


def _with_flow_bound(data, r: SolveResult) -> SolveResult:
    """Coverage is also proven when the shortage equals the flow lower bound."""
    if r.schedule is None or r.coverage_proven:
        return r
    if r.total_shortage_slots != shortage_lower_bound(data).total:
        return r
    note = "Coverage proven by the flow lower bound (docs/model.md section 10)."
    # The cost stage minimized cost over schedules no worse than the shortage it was given. If
    # that shortage is the least possible and the stage was proven optimal, so is the cost.
    cost_stage = next((st for st in r.stages if st.name == "cost"), None)
    if cost_stage is not None and cost_stage.proven:
        return replace(r, status="OPTIMAL", coverage_proven=True, cost_proven=True,
                       termination_reason="ALL_OBJECTIVES_PROVEN (coverage by the flow lower bound)",
                       diagnostics=r.diagnostics + [note])
    return replace(r, coverage_proven=True, diagnostics=r.diagnostics + [note])


class NoActiveInput(Exception):
    """There is no imported input to plan on."""


@dataclass
class RunOutcome:
    run: RunRecord
    violations: list[str]


def run_initial(store: Store, time_budget_s: float, *, input_version: str | None = None,
                workers: int = DEFAULT_WORKERS, seed: int = DEFAULT_SEED, fallback: bool = True) -> RunOutcome:
    version = input_version or store.active_input_version()
    data = store.load_input(version) if version else None
    if data is None:
        raise NoActiveInput("No input has been imported yet" if version is None else f"Input version {version} not found")

    started_at = dt.datetime.now()
    t0 = time.perf_counter()
    result = solve_initial(data, time_budget_s, workers=workers, seed=seed, fallback=fallback)
    status, reason, diagnostics = result.status, result.termination_reason, list(result.diagnostics)
    passed, violations, schedule = None, [], None
    if result.schedule is not None:
        report = validate(data, result.schedule, group_size=GROUP_SIZE)
        passed = report.passed
        engine = (result.total_shortage_slots, round(result.total_cost or 0, 2))
        checker = (report.metrics.total_shortage_slots, round(report.metrics.total_cost, 2))
        if passed and engine != checker:
            # Valid schedule, wrong totals: a bug in our engine. Never store numbers the
            # independent checker does not confirm (SCRUM-106).
            status, reason = "ERROR", "METRICS_MISMATCH"
            diagnostics.append(f"Engine totals (shortage {engine[0]}, cost {engine[1]:,.2f}) differ from the "
                               f"independent checker (shortage {checker[0]}, cost {checker[1]:,.2f}).")
        elif passed:
            schedule = result.schedule
        else:
            # A schedule the checker rejects is a bug in our code, not a property of the week.
            violations = [str(v) for v in report.violations]
            status, reason = "ERROR", "VALIDATION_FAILED"
            diagnostics.append(f"The independent checker rejected the solver's schedule ({len(violations)} violations).")
    optimization_seconds = time.perf_counter() - t0

    run_id, _ = store.save_run(input_version=version, run_type="INITIAL", group_size=GROUP_SIZE, result=result,
                               validation_passed=passed, optimization_seconds=optimization_seconds,
                               started_at=started_at, status=status, termination_reason=reason,
                               diagnostics=diagnostics, schedule=schedule)
    return RunOutcome(store.get_run(run_id), violations)
