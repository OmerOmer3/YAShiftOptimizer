# Optimization model

Draft of deliverable 2 in spec section 10: decision variables, constraints, objective
order, solution method, time-budget handling and implementation decisions.
Code: `shiftopt/engine/model.py` (model) and `shiftopt/engine/solver.py` (staged solve).

## 1. Data

| Symbol | Meaning | Source |
| --- | --- | --- |
| E | employees | Employees sheet |
| T | shift templates; each has a day d(t), start, end, paid minutes p(t), cost c(t) | Shifts sheet |
| U(e) | days employee e declared unavailable (at most two) | UnavailableDay1/2 |
| S(d) | 30-minute slots of day d that appear in Demand (two per demand hour) | Demand sheet |
| r(d, s) | required employees in slot s of day d (the hourly value applies to both halves) | RequiredEmployees |
| B(t) | legal break starts of template t: start + 60 <= b and b + 30 <= end - 60, on 30-minute steps | BreakRules |
| k(t) | number of breaks: 1 for 4 h, 2 for 6 h and 8 h | BreakRules |

The import already guarantees that every template lies fully inside the active hours of
its day (spec section 6), so the model never has to forbid a missing hour separately.

## 2. Decision variables

* `x[e, t]` in {0, 1}: employee e works template t. Created only when d(t) is not in U(e),
  so unavailable days cannot be violated.
* `b[e, t, s]` in {0, 1}: a break of that shift starts at minute s, for s in B(t).
* `short[d, s]` integer in [0, r(d, s)]: missing employees in slot s, equal to
  max(0, required - active) (see the Coverage row below).
* `gap[d, s]` integer: required minus active employees in slot s (may be negative);
  an auxiliary variable for the exact shortage.

Sizes: Input_Small_10 has 233 shift and 1,836 break variables; Input_Large_50 has
1,166 and 9,192; both have 116 coverage slots.

## 3. Constraints (spec sections 1-2)

| Rule | Constraint |
| --- | --- |
| One shift a day | for each e and day d: sum of x[e, t] over templates of d <= 1 |
| 4 to 5 shifts | 4 <= sum over t of x[e, t] <= 5 (the lower bound is dropped only for employees exempt after an absence, spec section 3) |
| 40 paid hours | sum over t of p(t) x[e, t] <= 2400 minutes (breaks are paid, so p(t) is the full duration) |
| Break count | sum over s of b[e, t, s] = k(t) x[e, t] (no breaks without the shift) |
| Break spacing | for two starts s < s' of the same shift with s' - s < 30 + 60: b[e, t, s] + b[e, t, s'] <= 1 (at least one hour of work between breaks; also prevents overlap) |
| Break position | only starts in B(t) exist, so the first-break and last-break rules hold by construction |
| Coverage | gap[d, s] = r(d, s) - (sum of x[e, t] over shifts covering s - sum of b[e, t', s'] over breaks covering s); short[d, s] = max(0, gap[d, s]) with AddMaxEquality |

Surplus is not modelled: it never offsets a shortage in another slot (spec section 2).

The shortage is exact, not only a lower bound (Jira SCRUM-112). With `short >= gap` alone, a
stage-1 run stopped by the time budget could leave slack in some `short` variables, so the
objective value was higher than the real shortage of the returned schedule (found in
SCRUM-106: engine 440, independent checker 385 on a slower computer).

## 4. Objective order and solution method

Google OR-Tools CP-SAT, solved lexicographically in two stages on the same model:

1. **Coverage.** Minimize `sum short[d, s]` (total missing half-hours).
2. **Cost.** Add `sum short[d, s] <= best value of stage 1`, hint the stage-1 solution, and
   minimize `sum c(t) x[e, t]`. Costs are multiplied by 100 so the objective is an exact
   integer (costs have at most two decimals).

When the greedy's shortage already equals a proven lower bound, stage 1 is skipped and the
budget goes to stage 2 (section 5.2).

No weighted sum is used, so a cost saving can never buy shortage (spec section 2). The
alternative `M * shortage + cost` was rejected (Jira SCRUM-74): it is only correct if M is
large enough for every input, and it yields one proof flag instead of two.

Break times are decision variables, so the solver places breaks where they cost the least
coverage, and two employees on the same template can break at different times (Jira SCRUM-75).

## 5. Time budget, statuses and proof flags (spec sections 2 and 9)

* One wall-clock budget starts when `solve()` is entered, so model building counts.
  Stage 1 receives all of it; stage 2 receives whatever is left (skipped below 0.05 s).
* If stage 1 stops on the time limit with a solution, stage 2 still runs, bounded by the
  best shortage found; the run is FEASIBLE and `CoverageOptimalityProven = FALSE`.
* `CostOptimalityProven` is TRUE only if stage 2 proved its optimum **and** stage 1 had
  proved its own: a cost optimum under an unproven shortage bound is not the true
  lexicographic optimum.

| CP-SAT outcome | Status |
| --- | --- |
| both stages OPTIMAL | OPTIMAL |
| a schedule, not every stage proven | FEASIBLE |
| stage 1 INFEASIBLE | INFEASIBLE, with reasons such as "E001 can work on only 1 day(s)" |
| stage 1 UNKNOWN (time ran out, no schedule) | NO_SOLUTION_FOUND, never INFEASIBLE |
| MODEL_INVALID or an exception while building | ERROR |
| a schedule rejected by the independent checker | ERROR, VALIDATION_FAILED, no draft saved |
| engine totals differ from the independent checker | ERROR, METRICS_MISMATCH, no draft saved |

**Reported totals.** The run reports the shortage and cost of the schedule the engine
returns, computed from that schedule, not the objective value of a stage. As a safety net,
the run service compares these totals with the independent checker's: if they differ, the
run is ERROR with reason `METRICS_MISMATCH` and no draft is saved (Jira SCRUM-106, SCRUM-112).

`FirstFeasibleSeconds` is taken from a solution callback in stage 1 and is empty when no
schedule is found. `OptimizationSeconds` (in the run service) covers model building,
solving and the independent check, and excludes import, export and the chat client.

Every run records the solver version, number of workers, random seed, Python version,
platform and CPU count (spec section 9).

### 5.1 The greedy schedule as a fallback (Jira SCRUM-135)

A run of the first schedule (`run_initial`, `shiftopt/service/runs.py: solve_initial`) uses
one time budget for two methods:

1. **The greedy** (section 9) runs first, inside the budget. It checks the clock and stops when
   the budget ends. On Input_Large_50 it takes about 0.6 s.
2. **CP-SAT** gets the rest of the budget. If less than 0.05 s is left, it does not start,
   because building its model alone would overrun the budget.
3. **The run returns the better valid schedule**, by shortage and then cost. On a tie it
   returns CP-SAT's, which carries its proofs. The comparison uses the totals the independent
   checker confirms, never the engine's own. If the checker does not confirm CP-SAT's schedule
   or totals, that is an engine bug: CP-SAT's result is kept as it is, and the run is reported as
   ERROR (SCRUM-106), so the greedy never hides it.

**Why.** Spec section 9 defines the statuses by the result, not by the algorithm: FEASIBLE is
"a valid schedule was found", and NO_SOLUTION_FOUND is "no solution within the time". Before
this change, CP-SAT on Input_Large_50 with 1 s returned NO_SOLUTION_FOUND, although the greedy
finds a valid schedule in 0.6 s. At the evaluation the examiner brings an input with a solution
and judges the returned schedule (lecturer feedback, 12.12.2026).

**Statuses and flags describe the returned schedule:**

| Situation | Status | Flags |
| --- | --- | --- |
| CP-SAT's schedule is at least as good | CP-SAT's | CP-SAT's, plus the flow bound below |
| the greedy's is better, or CP-SAT has none | FEASIBLE, reason `GREEDY_SCHEDULE_RETURNED (CP-SAT: ...)` | coverage proven only if its shortage equals a proven bound; cost never proven |
| CP-SAT proves INFEASIBLE | INFEASIBLE | (the greedy cannot have a schedule then) |
| CP-SAT proves INFEASIBLE but the greedy has a valid schedule | ERROR, `INFEASIBLE_BUT_GREEDY_FOUND_A_SCHEDULE` | a bug, never reported as a proof |
| neither has a schedule | NO_SOLUTION_FOUND, never INFEASIBLE | empty |

**The flow bound as a proof.** Coverage is proven when the shortage of the returned schedule
equals the flow lower bound (section 10.2), whoever found it, because no valid schedule can
have less. If CP-SAT's cost stage was proven optimal under that shortage, the cost is proven
too, and the run is OPTIMAL.

`FirstFeasibleSeconds` is the earlier of the two first valid schedules, measured from the
start of the run. Only CP-SAT can prove infeasibility. The repair runs are unchanged.
`fallback=False` gives CP-SAT alone; the experiment report shows both, so the comparison with
the greedy that spec section 9 asks for stays clear.

### 5.2 Skipping the coverage stage when coverage is already proven

After the greedy, the run computes the flow lower bound (section 10.2, about 1 ms, inside the
budget). If the greedy's shortage **equals the bound**, no valid schedule can have less, so the
greedy's coverage is already optimal and proven. CP-SAT's coverage stage would only find and
re-prove that value. The run then skips it:

1. CP-SAT gets the cost stage alone: the constraint `sum short[d, s] <= bound` (the proven
   minimum) and the objective "minimize cost";
2. it starts from the greedy's schedule: every shift and break variable is hinted
   (`ScheduleModel.hint_schedule`), a complete valid solution;
3. the rest is as in section 5.1: the better of the two valid schedules is returned, checked by
   the independent checker.

**Why.** On dense inputs (many templates, enough staff) the coverage stage could take the whole
budget, so cost was never optimized. A test input with 50 employees and a template every half
hour (378 templates), 60 s: before, the greedy's schedule was returned (shortage 0, cost
58,797.61), because CP-SAT was still proving that shortage 0 is the least; after, shortage 0 and
cost 53,952.40 in the same 60 s. The optimum, computed separately with another MILP solver
(HiGHS), is 46,274.48, so the cost is still not proven there, and the run says so.

**The objective order is unchanged** (spec section 2): shortage is fixed at its proven minimum
before cost is touched, and cost can never buy shortage. The same cases from both sides:

| Situation | Status | Flags |
| --- | --- | --- |
| cost stage proven | OPTIMAL, `ALL_OBJECTIVES_PROVEN (coverage by the flow lower bound)` | both proven |
| cost stage stopped by the time budget | FEASIBLE, `TIME_LIMIT_COST_NOT_PROVEN (cost stage: FEASIBLE)` | coverage proven, cost not |
| CP-SAT found nothing better in the time left | FEASIBLE, `GREEDY_SCHEDULE_RETURNED (CP-SAT: ...)` | coverage proven, cost not |
| CP-SAT proves that no schedule meets the bound | ERROR, `COST_STAGE_INFEASIBLE_UNDER_PROVEN_SHORTAGE`, no draft | the greedy's checked schedule meets it, so this is a bug, never reported as INFEASIBLE (as `INFEASIBLE_BUT_GREEDY_FOUND_A_SCHEDULE` in section 5.1) |

The stage list in the result keeps the coverage stage with status
`SKIPPED_PROVEN_BY_LOWER_BOUND`, and the diagnostics say that it was skipped.

**Where it applies.** Not on the course files: on Input_Small_10 the greedy leaves 1 half-hour
against a bound of 0, and on Input_Large_50 31 against 24, so the coverage stage runs as before
and their results are unchanged. On all 15 feasible generated inputs of the experiment report
(finding 9) the greedy reaches the bound: the totals are the same proven optima, and the runs
take 0.8-5.3 s instead of 1.4-7.8 s. `fallback=False` (CP-SAT alone, for the experiment report)
never skips, since it has no greedy to start from. The repair runs are unchanged.

This is not the rejected idea of section 9.2. There the hint was meant to reach the first valid
schedule sooner, with the coverage stage still running; here the coverage stage is not needed
at all, because its result is already proven.

## 6. First measurements

These are the first measurements, kept as they were taken. The current ones are in
`docs/experiments.md` section 3 (12.12.2026): with a 60 s budget the engine proves the optimum
of Input_Large_50 (shortage 24, cost 57,900, OPTIMAL in 3 of 3 runs), and the review of
22.12.2026 reproduced it in 37 s.

Machine: 2 x Intel Xeon @ 2.10 GHz (container), OR-Tools 9.15.6755, 2 workers, seed 0.

| Input | Budget | Status | Shortage (half-hours) | Cost | First feasible | Proven |
| --- | --- | --- | --- | --- | --- | --- |
| Input_Small_10 | 30 s | OPTIMAL | 0 | 11,510 | 0.45 s | coverage and cost, in 0.9 s |
| Input_Large_50 | 60 s | FEASIBLE | 24 | 57,900 (bound 57,730) | 1.24 s | coverage in 3.8 s; cost not proven |
| Input_Infeasible | 10 s | INFEASIBLE | - | - | - | infeasibility in 0.01 s |

The course sample for Input_Small_10 costs 11,540 and is not claimed optimal; the engine
proves 11,510 optimal.

### Input_Large_50 on our own computers (14.11.2026)

Both machines: Windows 11, 12 logical CPUs, OR-Tools 9.15.6755, seed 0.

| Machine | Workers | Budget | Status | Cost | Cost proven | First feasible | Total |
| --- | --- | --- | --- | --- | --- | --- | --- |
| Omer | 2 | 60 s | FEASIBLE | 57,900 | no | 2.43 s | 60.08 s |
| Omer | 4 | 60 s | FEASIBLE | 57,925 | no | 2.33 s | 60.16 s |
| Omer | 8 | 60 s | FEASIBLE | 57,975 | no | 2.49 s | 60.42 s |
| Omer | 8 | 120 s | OPTIMAL | 57,900 | yes | 3.14 s | 75.80 s |
| Ofri | 2 | 60 s | FEASIBLE | 57,900 | no | 4.64 s | 60.05 s |
| Ofri | 4 | 60 s | FEASIBLE | 57,900 | no | 3.56 s | 60.10 s |
| Ofri | 8 | 60 s | OPTIMAL | 57,900 | yes | 2.06 s | 42.32 s |
| Ofri | 8 | 120 s | OPTIMAL | 57,900 | yes | 2.89 s | 39.60 s |

The shortage was 24 half-hours and proven optimal in every run. **57,900 is the optimal
cost of Input_Large_50**, proven three times on two machines, always with 8 workers. The
proof took about 40 s on one machine and about 76 s on the other under the same settings,
so parallel search time varies between machines and runs. With 2 or 4 workers the optimal
cost is usually found within 60 s but not proven. "Total" includes the independent check
after the solver stops, so it can exceed the budget by a fraction of a second.

The full experiment report with the greedy baseline and several seeds per setting is
sprint 5 (Jira SCRUM-46).

## 7. Open points

* Proving the cost optimum on Input_Large_50 takes about 40-76 s with 8 workers on our
  machines, so a 60 s budget may end FEASIBLE. Keep 8 workers as the default. Symmetry
  breaking between employees with the same unavailable days was tried and did not help
  (Jira SCRUM-82).

## 8. Repair after an absence (spec section 3)

The repair reuses the weekly model of sections 2-3 and the same independent check. It
starts from the active schedule (`service/absence.py: repair_start`): the absent shifts are
removed (even if locked), the absent employees are passed in `min_shifts_exempt` (that
week only; 5 shifts and 40 hours still hold), and the current time decides which shifts
have started (`shiftopt/clock.py`, settable for demos because the sample week is past).

**Fixed parts.** Started, completed and locked shifts keep their template and breaks:
`x[e, t] = 1` and their `b[e, t, s] = 1`. The absent employee gets no shift on the absent
day: every `x[e, t]` of that day is 0. Past shifts stay in the model, so every weekly quota
counts them.

**Step 2, single replacement** (`engine/repair.py: single_replacement`, Jira SCRUM-127).
Every other kept shift also stays on its template; for each removed shift exactly one
employee who is free that day takes the same template; no other `x` may change. Stage 1
minimizes shortage; stage 2 keeps it and minimizes moved breaks, `sum (1 - b[e, t, s0])`
over the original breaks of future unlocked shifts. Every candidate changes two pairs per
absence and costs the same, so changes and cost are optimal by construction; the proof
covers the single-replacement scope only (spec section 9).

**Step 3, re-optimization** (`engine/repair.py: reoptimize`), only if step 2 is infeasible,
with the rest of the same time budget. Future unlocked shifts may change; no shift may be
added on a template that has already started. A change is an (employee, date) pair whose
template differs from the active schedule:

| Active schedule has, for (e, d) | changed[e, d] |
| --- | --- |
| template t0 | 1 - x[e, t0] (removed, or swapped to another template of d: counted once) |
| no shift | sum of x[e, t] over the templates of d (added) |

Break-only moves do not change `x`, so they are not counted (they are listed in the diff).
Three lexicographic stages share the budget: minimize shortage; then minimize
`sum changed` with shortage bounded; then minimize cost with both bounded.
`StabilityOptimalityProven` is true only if the changes stage and the shortage stage were
proven; `CostOptimalityProven` only if all three were.

**Tie-break: fewest moved breaks** (Jira SCRUM-128). After the three spec objectives, a
fourth stage keeps shortage, changes and cost at their values and minimizes moved breaks of
the future unlocked shifts that keep their template: `sum (x[e, t0] - b[e, t0, s0])` over
their original breaks (1 exactly when the shift stays and the break does not), the same
measure as stage 2 of the single replacement. Break moves are allowed and are not changes
(spec section 3), so this changes no reported objective and claims no proof flag; it only
keeps the break-move list in the comparison short. Measured on Input_Small_10 (absence on
Wednesday, the same active schedule): shortage 2, 3 changes and cost 11,370 with and without
the stage; moved breaks 21 without it, 0 with it. If no repair is found (INFEASIBLE,
or NO_SOLUTION_FOUND when time runs out), no draft is saved, the active schedule stays and
the absence stays open.

**After solving.** The repair draft is re-checked by the independent checker, its totals
must match the checker's, and every locked shift must be kept; only then is it saved as a
REPAIR draft whose base is the active schedule. It becomes active only on explicit
approval, which also refuses any draft that gives an absent employee a shift that day.

First measurement (Input_Small_10, absence on Wednesday, now Monday 07:00, 2 workers):
no single replacement exists (the employees free on any day are exactly those unavailable
on it); the re-optimization found 3 changes and shortage 2, all three stages proven, in
about 0.5 s.

## 9. Greedy baseline (spec section 9, Jira SCRUM-45 and SCRUM-133)

Spec section 9 asks for a simple greedy algorithm, compared with the engine on the same data
and the same metrics. `shiftopt/baseline/greedy.py` builds one schedule without search:

1. **Cover demand.** Take the half-hour with the largest remaining shortage. Among every
   employee and template that can legally work it, take the shift that covers the most open
   half-hours; on a tie the cheapest template, then the employee with the fewest shifts. The
   shift's breaks go where they lose the least coverage. A half-hour no one can cover is skipped.
2. **Reach the minimum.** Every employee below four shifts gets shifts on free available
   days: the one that covers the most remaining shortage, then the cheapest.

Every rule of section 1 is kept while building, and the result is checked by the same
independent checker as the engine's; shortage and cost are taken from the checker. Coverage
comes before cost, as in the spec's objective order. Picking the cheapest template first
was rejected because it trades shortage for cost (SCRUM-133).

What it may report: FEASIBLE with both proof flags false (a greedy proves nothing), or
NO_SOLUTION_FOUND, never INFEASIBLE, because not finding a schedule does not show that none
exists. It stores nothing and adds no run type (RunSummary allows INITIAL or REPAIR only).

First measurement (12.12.2026, one thread, deterministic):

| Input | Greedy: shortage / cost / seconds | Engine |
| --- | --- | --- |
| Input_Small_10 | 1 / 12,605 / 0.03 | 0 / 11,510, both proven |
| Input_Large_50 | 31 / 67,015 / 0.6 | shortage 24 proven |
| Input_Infeasible | NO_SOLUTION_FOUND | INFEASIBLE with a reason |

### 9.1 Local search on the greedy schedule

`shiftopt/baseline/local_search.py` (`shiftopt greedy --local-search SECONDS --seed N`) starts
from the greedy schedule and improves it, first by hill climbing (a move is kept only if it
helps) and then by simulated annealing (a worse move is sometimes kept, less often as time
runs out). Moves: another template on the same day, other break times, a shift moved to a free
day, a shift given to another employee, a shift added or removed. Every move keeps all the
rules of section 1, and the final schedule is checked again by the independent checker.

Annealing needs a single number per schedule. A schedule is scored as shortage x M + cost,
where M is larger than any possible weekly cost. One half-hour of shortage then outweighs any
saving, so the score orders schedules exactly as "shortage, then cost" does (section 2). It is
not a weighting that can buy shortage with savings. Like the greedy, it proves nothing: it
reports FEASIBLE with both proof flags false, or NO_SOLUTION_FOUND, never INFEASIBLE. The seed
and the time budget are written in its settings line. The time to the first valid schedule is
the greedy's.

| Input | Greedy + local search, seed 0 | Engine |
| --- | --- | --- |
| Input_Small_10, 5 s | 0 / 11,510 | 0 / 11,510, both proven, about 1.5 s |
| Input_Large_50, 20 s | 24 / 58,295 | 24 / 58,315 after 30 s, cost not proven |

### 9.2 Rejected: the baseline as a starting hint for CP-SAT (SCRUM-134)

Idea: give the greedy (or greedy + local search) schedule to CP-SAT as a hint, to reach the
first valid schedule sooner. Measured on 12.12.2026, 8 workers, seeds 0-2 (Small) and 0-1
(Large):

| Input | First valid, no hint | With greedy hint | With greedy + LS hint |
| --- | --- | --- | --- |
| Input_Small_10 (20 s) | 0.19-0.30 s | 0.20-0.25 s | 0.18-0.25 s (+5 s to build the hint) |
| Input_Large_50 (30 s) | 1.24 / 1.52 s | 1.02 / 1.51 s (+0.6 s to build the hint) | 1.06 / 1.51 s (+5 s) |

There was no measurable gain in time to the first valid schedule, and with the time to build
the hint it is slower. On Large_50 the cost after 30 s was 0.6-1.3% lower with the greedy hint
(58,315 to 57,985 and 58,675 to 57,930), but two seeds are not enough to rely on, and shortage
was the same. The engine is left unchanged. The cost effect is a candidate for the experiment
report, with more seeds. (A different case, where the hint does help, is section 5.2: there the
coverage stage is skipped because its result is already proven.)

The full comparison, with the same time budget for every method, is the experiment report
(SCRUM-46).

## 10. Complexity and a lower bound on shortage (Jira SCRUM-83)

### 10.1 What can be said about complexity

For the first schedule of a week (not a repair), two observations follow directly from the spec:

1. **Within one day, employees differ only in whether they are available.** Templates, breaks,
   costs and coverage do not depend on who works. The weekly rules (one shift a day, 4-5 shifts,
   40 paid hours) depend only on which days an employee works. The 40 hours cannot bind on their
   own: templates are 4, 6 or 8 hours (spec section 6), so five shifts are at most 40 hours.
   A schedule is therefore a choice, for each day d, of a multiset of k_d *work patterns*
   (template plus break times), together with an assignment of employees to days. The
   assignment exists exactly when there is a bipartite b-matching: each employee is matched to
   4-5 of their available days, and day d to exactly k_d employees. That is a max-flow problem
   with lower bounds, solvable in polynomial time.
2. **The number of work patterns per day is bounded by constants of the spec.** A day has at
   most 48 half-hours, durations are 4, 6 or 8 hours, and the break rules are fixed. Call that
   bound P.

So, for the spec's fixed parameters, the problem can be solved in time polynomial in the number
of employees N. Enumerate the at most (N+1)^6 vectors (k_1, ..., k_6). For each, check the
b-matching, and for each day take the best multiset of k_d patterns, which is O(k^(P-1)). The
lexicographic objective splits by day, because days do not share coverage. This algorithm is
useless in practice, because P is in the hundreds. **We therefore do not claim that the
problem is NP-hard.** For these fixed parameters, that claim would imply P = NP. Nor do we prove
anything about generalizations (a horizon or shift lengths given in the input).

The choice of an exact solver with a time budget (CP-SAT, section 4) rests on practical grounds:
three lexicographic objectives with proofs, break placement, a shared time budget, the same
model reused for repair, and the measurements in docs/experiments.md. It does not rest on a
hardness result. In a repair, locked and started shifts tie specific employees to specific
days, so observation 1 does not hold there.

### 10.2 The flow lower bound (`shiftopt/bounds.py`)

**Relaxation.** Keep, per day, only "each available employee works at most one shift". Drop the
weekly rules, and let a shift cover its whole interval, breaks included. Every schedule that is
valid in the real problem is valid here too, with at least the same coverage. So the relaxation's
least shortage is a **lower bound on the shortage of every valid schedule**.

**Why it is polynomial.** Without the per-employee rules, the coverage matrix of a day has the
consecutive-ones property (each template covers consecutive half-hours), so it is totally
unimodular. Concretely, each day is a min-cost flow:

* nodes are the half-hour boundaries of the day;
* A_d units of flow, one per employee available that day, travel from the first boundary to the
  last;
* a template is an arc from its start to its end, and a unit on it is working;
* the arc between consecutive boundaries is "idle in that half-hour". Every unit crosses every
  half-hour, so coverage = A_d - idle. The shortage max(0, required - A_d + idle) is convex in
  idle: up to A_d - required idle units cost 0, each further one costs 1, plus the constant
  max(0, required - A_d).

The flow solution is integral, and its cost is the day's bound. The relaxation lets one unit take
two shifts of the same day that do not overlap. That only widens the relaxation, so the bound
stays valid. The week's bound is the sum over the days.

**Values** (`shiftopt experiment --cases bounds`, under 1 ms per file):

| Input | Lower bound | Engine, proven | Note |
| --- | --- | --- | --- |
| Input_Small_10 | 0 | 0 | tight |
| Input_Large_50 | 24 (4 per day) | 24 | tight: the bound alone proves that 24 is the least shortage |
| Input_Infeasible | 0 | no valid schedule | the bound says nothing about feasibility |

On random small weeks (tests/test_bounds.py) the bound is often below the optimum, for example 30
against 50, because it ignores breaks and the weekly rules. It is a bound, not an estimate.

**Rejected: the bound as a constraint in the engine.** Adding `total_shortage >= bound` lets
CP-SAT stop the coverage stage as soon as it reaches the bound. Measured on Large_50, 20 s,
seeds 0-2: the coverage stage still took 11.8-17.2 s (10.0-17.5 s without the constraint), and
cost was not consistently better (61,670-64,850 against 59,675-65,130). This shows that the coverage stage spends its time *finding* a schedule with
shortage 24, not proving that 24 is the least. The engine is left unchanged.

## 11. Staffing buffer: decision support (lecturer feedback, 22.12.2026)

The lecturer's example: a basketball game on Tuesday evening will make some employees miss work,
so the manager wants that shift thickened in advance. `add_staffing_buffer` (chat) and
`shiftopt buffer` (command line), in `shiftopt/service/buffer.py`:

1. **A new input version, not an edited file.** The active version is copied with RequiredEmployees
   raised (or lowered) by `extra` in the chosen hours of one day, and the copy becomes the active
   input. The version records which version it came from and why (`input_versions.derived_from_id`,
   `note`). Employees, templates and break rules are unchanged; re-importing the file returns to its
   numbers. Spec section 4 stores every input version, so the buffered requirement is traceable.
2. **Only listed hours.** An hour that is not in Demand is forbidden for work (spec section 1) and
   a buffer refuses it, so every template still lies inside the active hours (spec section 6).
   RequiredEmployees stays a whole number >= 0 (spec section 5).
3. **Planning for it.** With no schedule of the week active, `create_schedule` plans for the new
   version as for any input. With a schedule active, `repair_schedule` re-plans the future shifts at
   once (mode REPLANNED; a one-for-one replacement cannot answer a changed requirement): the
   re-optimization of section 8 with its rules and order, least shortage, then fewest changes, then
   least cost, keeping started, completed and locked shifts and every absence of the week. The draft
   is a REPAIR run on the buffered version with the active schedule as its base.
4. **The decision.** `compare_draft` measures both schedules against the buffered requirement, so it
   shows how much shortage the active schedule would have there and what the draft costs. Nothing is
   active until the manager approves (spec section 4).
5. **Same week, same protections.** Approval compares any draft with the active schedule of the same
   week, whichever input version each was planned on: started shifts and locks are kept and no shift
   is given on a reported absence day (spec section 3). Absences belong to the week, so they carry
   over to a buffered version and are resolved by its approved repair.
6. **Output unchanged.** The four data sheets keep their columns. Coverage shows the requirement
   the schedule was planned for, buffer included, and the Instructions sheet lists the buffers.
7. **Questions use the current requirement.** After a buffer, `get_coverage` and `explain_shortage`
   measure a schedule against the current (buffered) requirement when it was derived from the
   schedule's input, and say so (`requirement_note`): "where will I be short on Tuesday?" is about
   the new need. The stored run totals and the Excel export keep the requirement the schedule was
   planned for, because the export reflects one result version and its Coverage must add up to the
   run's TotalShortageSlots (spec section 7).

A new *file* imported for the same week is different: it may change employees or templates, so a
repair refuses it (INPUT_VERSION_STALE) and a new schedule is created for it, as before.

## 12. Explaining shortage, and the export's highlighting (review of 22.12.2026)

`explain_shortage` (`shiftopt/service/explain.py`) answers "why is this half-hour short?" from the
input, the schedule and the recorded absences, on the server (spec section 4). Every employee not
active in the half-hour falls in one group: UNAVAILABLE, ABSENT, ON_BREAK, OTHER_SHIFT,
WEEKLY_LIMIT (5 shifts, or 40 paid hours with any covering template) or FREE (could take a template
that covers it, with its breaks placed elsewhere under the break rules). The groups and the
employees working add up to all employees. When coverage is proven optimal FREE is empty, since
such a shift would lower the shortage. On Input_Large_50 the explanation shows why 24 half-hours
are short: at the short half-hours every employee who is available that day is already working.

The export colours every Coverage row with a shortage light red and the surplus cell light green,
and puts a filter on the headers of the three data tables. These are cell formats written by the
server from the values, not conditional-formatting rules or formulas, so the sheets hold values
only and keep the spec's columns (spec section 7).

