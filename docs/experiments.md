# Experiment report (spec sections 9 and 10, deliverable 5; Jira SCRUM-46)

This report compares the CP-SAT engine with the greedy baseline that spec section 9 asks for,
and with the greedy baseline improved by local search. It covers the course files, the
infeasible file, a case where time runs out without a proof, and a repair.

## 1. How to reproduce

```bash
shiftopt experiment --out results                 # about 10 minutes with the defaults
shiftopt experiment --out results --cases small,infeasible --budget 5 --seeds 0   # a quick check
```

The command writes `results.csv` (one row per run) and `results.md` (hardware, every run, and a
summary over seeds). The results below are in [experiments/results.csv](experiments/results.csv)
[experiments/results.md](experiments/results.md) and the lower bounds in
[experiments/bounds.csv](experiments/bounds.csv), and the generated inputs in
[experiments/generated.csv](experiments/generated.csv)
(`shiftopt experiment --cases generated`).

## 2. Setup

| Item | Value |
| --- | --- |
| Hardware | Cloud Linux server, Intel Xeon 2.10 GHz, 2 logical CPUs |
| Software | Python 3.13, OR-Tools CP-SAT 9.15.6755 |
| Engine parallelism | 8 workers (the system default) on 2 CPUs |
| Seeds | 0, 1, 2 for the engine and the local search; the greedy is deterministic |
| Date | 12.12.2026 |

**Same data and budget.** Every method runs on the same imported input with the same time
budget. The engine and the local search may use the whole budget. The engine may stop early when
everything is proven. The greedy has no budget: it stops when its single pass ends.

**What is timed (spec section 9).** The clock starts on entering the optimization, on input that
is already imported and validated. It includes building the model, solving and the independent
check of the result. It does not include the import, the language model, the manager's approval
or the Excel export. For the engine this is the same `RunSummary` time the system reports (the
same service as `shiftopt solve`). The time to the first valid schedule is the time to a schedule
that meets every hard rule.

**Order of evaluation (spec section 9).** First validity: every schedule below was checked by the
independent checker, and an invalid schedule would not be compared. Then shortage, the number of
changes (repair only), cost, time to the first valid schedule, run time and proof status. Missing
values are left empty, never 0.

The methods:

* **Engine.** The system's run (`shiftopt solve`, the MCP tool create_schedule): the greedy first,
  then CP-SAT in the rest of the budget, returning the better valid schedule (docs/model.md
  section 5.1, SCRUM-135).
* **CP-SAT alone.** The same run without the greedy: lexicographic stages, shortage then cost
  (docs/model.md sections 4-5). Shown so that the comparison with the greedy that spec section 9
  asks for stays clear.
* **Greedy.** It covers the half-hour with the most shortage, using the shift that covers the most,
  then the cheapest (docs/model.md section 9, SCRUM-133).
* **Greedy+LS.** The greedy schedule, then hill climbing, then simulated annealing (section 9.1).
  Its score orders schedules exactly by shortage, then cost.

Every method also gets the coverage proof of the flow lower bound (docs/model.md section 10.2):
when a schedule's shortage equals the bound, coverage is proven.

## 3. Results

Medians over seeds 0-2 (the greedy is deterministic: one run). Every schedule passed the
independent checker. Measured on 12.12.2026 at 15:32.

| Case | Method | Budget | Status | Shortage | Cost: median (range) | First valid | Run time |
| --- | --- | --- | --- | --- | --- | --- | --- |
| Small_10 | Engine | 20 s | OPTIMAL (3/3) | 0 | 11,510 | 0.03 s | 1.8 s |
| Small_10 | CP-SAT alone | 20 s | OPTIMAL (3/3) | 0 | 11,510 | 0.25 s | 1.6 s |
| Small_10 | Greedy | 20 s | FEASIBLE | 1 | 12,605 | 0.05 s | 0.05 s |
| Small_10 | Greedy+LS | 20 s | FEASIBLE | 0 | 11,555 (11,525-11,555) | 0.03 s | 20 s |
| Large_50 | Engine | 20 s | FEASIBLE (3/3), coverage proven | 24 | 61,835 (60,585-63,430) | 1.01 s | 20 s |
| Large_50 | CP-SAT alone | 20 s | FEASIBLE (3/3), coverage proven | 24 | 61,925 (61,800-63,290) | 1.71 s | 20 s |
| Large_50 | Greedy | 20 s | FEASIBLE | 31 | 67,015 | 0.65 s | 0.65 s |
| Large_50 | Greedy+LS | 20 s | FEASIBLE, coverage proven | 24 | 58,325 (58,280-58,455) | 0.79 s | 20 s |
| Large_50 | Engine | 60 s | OPTIMAL (3/3) | 24 | 57,900 | 0.70 s | 48 s |
| Large_50 | CP-SAT alone | 60 s | OPTIMAL (2/3) | 24 | 57,900 | 1.55 s | 54 s |
| Large_50 | Greedy | 60 s | FEASIBLE | 31 | 67,015 | 1.00 s | 1.00 s |
| Large_50 | Greedy+LS | 60 s | FEASIBLE, coverage proven | 24 | 58,240 (58,200-58,280) | 0.99 s | 60 s |
| Infeasible | Engine | 20 s | INFEASIBLE (proof) | | | | 0.08 s |
| Infeasible | CP-SAT alone | 20 s | INFEASIBLE (proof) | | | | 0.05 s |
| Infeasible | Greedy | 20 s | NO_SOLUTION_FOUND | | | | 0.02 s |
| Infeasible | Greedy+LS | 20 s | NO_SOLUTION_FOUND | | | | 0.01 s |
| Time-out: Large_50 | Engine | 1 s | FEASIBLE (the greedy's schedule) | 31 | 67,015 | 0.79 s | 1.03 s |
| Time-out: Large_50 | CP-SAT alone | 1 s | NO_SOLUTION_FOUND | | | | 1.04 s |
| Time-out: Large_50 | Greedy | 1 s | FEASIBLE | 31 | 67,015 | 0.59 s | 0.59 s |
| Time-out: Large_50 | Greedy+LS | 1 s | FEASIBLE, coverage proven | 24 | 61,035 | 0.74 s | 1.0 s |

The greedy's time varies between runs on this shared server (0.59-1.00 s on the same file).

Repair (engine only, seed 0, budget 20 s). E001 is absent on 4.11.2026 from the approved Small_10
schedule (shortage 0, cost 11,510). No single replacement exists, so the future shifts were
re-optimized: shortage 2, **2 changes**, cost 11,370, first valid 0.35 s, run time 1.5 s,
OPTIMAL. The proof covers the re-optimization of future shifts. Started, completed and locked
shifts were fixed. No baseline method repairs, so there is nothing to compare it with.

## 4. Findings

1. **Validity.** Every schedule from every method passed the independent checker. No result had
   to be left out of the comparison.
2. **Shortage.** The engine and CP-SAT alone reach the least possible shortage (0 and 24) in
   every run with 20 s or more. With 1 s the engine returned the greedy's schedule (31), and
   CP-SAT alone had none (finding 7). The greedy leaves 1 and 31 half-hours. The local search
   reaches the same minimum on both files. It cannot prove that itself, but the lower bound in
   finding 8 does.
3. **Cost.** With enough time the engine is best and proves it: 11,510 on Small_10 and 57,900 on
   Large_50 (all three seeds proven at 60 s; CP-SAT alone proved two of three, which on three
   seeds may be chance). With 20 s on Large_50, the local search had a lower cost than the engine
   (median 58,325 against 61,835), and the engine's cost varied widely between seeds. So the
   engine's advantage depends on the budget. The reason: with 20 s the coverage stage took
   10-17 s, which left 2-10 s for cost. That time is spent *finding* a schedule with shortage 24,
   not proving it. With the flow lower bound as a constraint, CP-SAT stops the stage the moment
   it reaches 24, and the stage still took as long (docs/model.md section 10.2).
4. **Time to the first valid schedule.** Because the greedy runs first, the engine's first valid
   schedule comes earlier than CP-SAT's alone: 0.70-1.01 s against 1.55-1.71 s on Large_50 and
   0.03 s against 0.25 s on Small_10.
5. **Proof.** Only CP-SAT proves optimality of cost and infeasibility. Coverage is also proven by
   the flow lower bound, for every method. The greedy and the local search never report OPTIMAL
   or INFEASIBLE.
6. **Infeasible input.** The engine proves in under 0.1 s that no schedule exists, with a reason
   (E001 cannot reach 4 shifts). The baselines only report NO_SOLUTION_FOUND. **That does not
   show that no valid schedule exists** (spec section 9); here it is the engine's proof that does.
7. **Time running out without a proof.** With 1 s on Large_50, CP-SAT alone did not reach a valid
   schedule. It reports NO_SOLUTION_FOUND, not INFEASIBLE, with empty metrics, as spec section 9
   requires. A schedule exists, since the greedy found one: a budget that is too short is not a
   property of the week. **The engine now returns that schedule** (FEASIBLE, reason
   `GREEDY_SCHEDULE_RETURNED`) instead of NO_SOLUTION_FOUND (SCRUM-135). Run times are about
   0.03-0.04 s over the budget because they include model building and the check.
8. **Lower bound on shortage** (docs/model.md section 10.2; `bounds.csv`). A network-flow
   relaxation, computed in under 1 ms, shows that no valid schedule has less than 0 shortage on
   Small_10 and 24 on Large_50. On both course files the engine's and the local search's
   shortage equals the bound, so their coverage is proven even when CP-SAT did not prove it.

9. **Generated inputs unlike the samples** (SCRUM-139; `generated.csv`). The evaluation file
   is new (spec section 9), so the engine was also run on 20 valid files from
   `shiftopt generate-input --seed 1..20`. They have 8-48 employees, 3-6 activity days,
   different hours per day, missing hours and zero demand, and templates starting on whole and
   half hours. Budget 20 s, seed 0:
   * all 20 files imported as OK;
   * the 15 files with four or more activity days ended **OPTIMAL**, in 0.8-5.3 s; the first
     valid schedule came within 0.19 s; every schedule passed the independent checker, and its
     shortage equals the flow lower bound;
   * on all 15 the greedy's shortage already equals the flow lower bound, so CP-SAT skips the
     coverage stage and spends the budget on cost (docs/model.md section 5.2). Before that
     change the same 15 runs took 1.4-7.8 s (median 3.0 s, now 1.8 s), with the same totals;
   * the 5 files with three activity days ended **INFEASIBLE** with a proof in under 0.25 s.
     They are valid input, not INVALID_INPUT, exactly the case of spec section 6.

## 5. Limits

* Measured on a 2-CPU cloud server, with the engine's 8 workers sharing 2 CPUs. On a computer with
  more cores the engine is expected to be faster. The command above repeats the measurement.
* Three seeds per case. The engine's cost at 20 s on Large_50 varies widely between seeds, so its
  median is less certain than the others. The numbers differ a little from the first run of this
  report (same day, same server), which shows the noise of a shared 2-CPU server.
* The evaluation file is unknown (up to 50 employees, spec section 9). Large_50 is the closest
  sample, and finding 9 covers 20 generated files that differ from the samples.
* An earlier idea, giving the baseline schedule to CP-SAT as a starting hint, is measured and
  rejected in docs/model.md section 9.2 (SCRUM-134). The greedy's schedule is used as a start
  only when its coverage is already proven, and the coverage stage is skipped
  (docs/model.md section 5.2); that does not apply to the course files, so findings 1-7 are
  unchanged.
