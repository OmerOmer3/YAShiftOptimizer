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
[experiments/bounds.csv](experiments/bounds.csv).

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

* **Engine (CP-SAT).** Lexicographic stages: shortage, then cost (docs/model.md).
* **Greedy.** It covers the half-hour with the most shortage, using the shift that covers the most,
  then the cheapest (docs/model.md section 9, SCRUM-133).
* **Greedy+LS.** The greedy schedule, then hill climbing, then simulated annealing (section 9.1).
  Its score orders schedules exactly by shortage, then cost.

## 3. Results

Medians over seeds 0-2. Every schedule passed the independent checker.

| Case | Method | Budget | Status | Shortage | Cost: median (range) | First valid | Run time | Proof |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| Small_10 | Engine | 20 s | OPTIMAL (3/3) | 0 | 11,510 | 0.19 s | 1.1 s | both proven |
| Small_10 | Greedy | 20 s | FEASIBLE | 1 | 12,605 | 0.03 s | 0.03 s | none |
| Small_10 | Greedy+LS | 20 s | FEASIBLE | 0 | 11,540 | 0.03 s | 20 s | none |
| Large_50 | Engine | 20 s | FEASIBLE (3/3) | 24 | 61,245 (58,485-63,360) | 1.34 s | 20 s | shortage proven, cost not |
| Large_50 | Greedy | 20 s | FEASIBLE | 31 | 67,015 | 0.60 s | 0.60 s | none |
| Large_50 | Greedy+LS | 20 s | FEASIBLE | 24 | 58,225 (58,180-58,265) | 0.58 s | 20 s | none |
| Large_50 | Engine | 60 s | OPTIMAL (2/3) | 24 | 57,900 (57,900-57,910) | 1.47 s | 44 s | both proven in 2 of 3 |
| Large_50 | Greedy | 60 s | FEASIBLE | 31 | 67,015 | 0.60 s | 0.60 s | none |
| Large_50 | Greedy+LS | 60 s | FEASIBLE | 24 | 58,180 (58,150-58,270) | 0.57 s | 60 s | none |
| Infeasible | Engine | 20 s | INFEASIBLE | | | | 0.04 s | infeasibility proven |
| Infeasible | Greedy | 20 s | NO_SOLUTION_FOUND | | | | 0.01 s | none |
| Infeasible | Greedy+LS | 20 s | NO_SOLUTION_FOUND | | | | 0.02 s | none |
| Time-out: Large_50 | Engine | 1 s | NO_SOLUTION_FOUND | | | | 1.05 s | none |
| Time-out: Large_50 | Greedy | 1 s | FEASIBLE | 31 | 67,015 | 0.58 s | 0.58 s | none |
| Time-out: Large_50 | Greedy+LS | 1 s | FEASIBLE | 24 | 59,800 | 0.60 s | 1.0 s | none |

Repair (engine only, seed 0, budget 20 s). E001 is absent on 4.11.2026 from the approved Small_10
schedule (shortage 0, cost 11,510). No single replacement exists, so the future shifts were
re-optimized: shortage 2, **2 changes**, cost 11,370, first valid 0.25 s, run time 1.2 s,
OPTIMAL. The proof covers the re-optimization of future shifts. Started, completed and locked
shifts were fixed. No baseline method repairs, so there is nothing to compare it with.

## 4. Findings

1. **Validity.** Every schedule from every method passed the independent checker. No result had
   to be left out of the comparison.
2. **Shortage.** The engine reaches the proven minimum (0 and 24) in every run that found a
   schedule. The greedy leaves 1 and 31 half-hours. The local search reaches the same minimum on
   both files. It cannot prove that itself, but the lower bound in finding 8 does.
3. **Cost.** With enough time the engine is best and proves it: 11,510 on Small_10 and 57,900 on
   Large_50 (proven in 2 of 3 seeds at 60 s). With 20 s on Large_50, the local search had a lower
   cost than the engine (median 58,225 against 61,245), and the engine's cost varied widely
   between seeds. So the engine's advantage depends on the budget. The reason: with 20 s the
   coverage stage took 10-17 s, which left 2-10 s for cost. That time is spent *finding* a
   schedule with shortage 24, not proving it. With the flow lower bound as a constraint, CP-SAT
   stops the stage the moment it reaches 24, and the stage still took as long (docs/model.md
   section 10.2).
4. **Time to the first valid schedule.** The greedy is about twice as fast on Large_50 (0.6 s
   against 1.1-1.5 s). On Small_10 both take under 0.3 s.
5. **Proof.** Only the engine proves anything: optimality (OPTIMAL) or that no schedule exists
   (INFEASIBLE). The greedy and the local search never report OPTIMAL or INFEASIBLE.
6. **Infeasible input.** The engine proves in 0.04 s that no schedule exists, with a reason
   (E001 cannot reach 4 shifts). The baselines only report NO_SOLUTION_FOUND. **That does not
   show that no valid schedule exists** (spec section 9); here it is the engine's proof that does.
7. **Time running out without a proof.** With 1 s on Large_50, the engine did not reach a valid
   schedule. It reports NO_SOLUTION_FOUND, not INFEASIBLE, with empty metrics, as spec section 9
   requires. The greedy did find one in 0.58 s. A schedule therefore exists: a budget that is too
   short is not a property of the week. The run time (1.05 s) is slightly over the budget because
   it includes model building and the check.

8. **Lower bound on shortage** (docs/model.md section 10.2; `bounds.csv`). A network-flow
   relaxation, computed in under 1 ms, shows that no valid schedule has less than 0 shortage on
   Small_10 and 24 on Large_50. On both course files the engine's and the local search's
   shortage equals the bound, so even the results that were not proven by the engine are
   known to have the least possible shortage.

## 5. Limits

* Measured on a 2-CPU cloud server, with the engine's 8 workers sharing 2 CPUs. On a computer with
  more cores the engine is expected to be faster. The command above repeats the measurement.
* Three seeds per case. The engine's cost at 20 s on Large_50 varies widely between seeds, so its
  median is less certain than the others.
* The evaluation file is unknown (up to 50 employees, spec section 9). Large_50 is the closest
  sample.
* An earlier idea, giving the baseline schedule to CP-SAT as a starting hint, is measured and
  rejected in docs/model.md section 9.2 (SCRUM-134).
