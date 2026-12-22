# YAShiftOptimizer

Weekly shift scheduling for a customer service department. The system reads the
week's data from Excel, minimizes understaffing first and cost second, repairs the
schedule after an absence, and lets the manager work in plain language through an
existing MCP chat client. All calculation and validation run in Python on the server.
the language model only understands requests and presents results.

Final project, B.Sc. Computer Science, Bar-Ilan University.

## Install

Python 3.11 or newer. The database defaults to `shiftopt.db` in the current folder; pass `--db PATH` before the command to use another one.

```bash
python -m venv .venv
source .venv/bin/activate        # Windows: .venv\Scripts\activate
pip install -e ".[dev]"
```

## Run

```bash
# Import and validate an input workbook; on success it becomes the active input version
shiftopt import samples/Input_Small_10.xlsx

# Create a draft schedule for the active input within a time budget (seconds)
shiftopt solve --time-budget 60 --workers 8 --seed 0

# List stored runs, or show one in RunSummary form
shiftopt runs
shiftopt show-run RUN-0001

# Check any schedule workbook against an input with the independent validator
shiftopt validate samples/Input_Small_10.xlsx samples/Output_Small_10.xlsx

# Export a run (or a schedule version, SV-0001) in the output schema of spec sections 7-8
shiftopt export RUN-0001 Schedule.xlsx

# Approve a draft: the only operation that changes the active schedule
shiftopt approve SV-0001

# Lock or unlock a future shift of the active schedule (a date or a day name in the planning week)
shiftopt lock E003 2026-11-04
shiftopt unlock E003 Wednesday

# Report a full-day absence before the shift starts; list reported absences
shiftopt absence E003 Wednesday
shiftopt absences

# Propose a repair draft for the open absences: one replacement for the same shift if possible,
# otherwise re-optimize future shifts (shortage, then changes, then cost)
shiftopt repair --time-budget 30

# Decision support: plan 2 more employees on Tuesday 18:00-22:00 (a new input version; the file is not
# edited). Then 'solve', or 'repair' if a schedule is active, and 'compare' shows shortage and cost
shiftopt buffer Tuesday 18 22 2 --reason "basketball game"

# What a draft changes compared with the schedule it would replace, and shortage and cost before and after
shiftopt compare SV-0002

# The record of approvals, locks, unlocks and reported absences, newest first
shiftopt log

# Greedy baseline on the active input, next to the latest engine run on it (spec section 9).
# Nothing is stored; the greedy proves nothing, so it reports FEASIBLE or NO_SOLUTION_FOUND only
shiftopt greedy [--compare RUN-0001]
shiftopt greedy --local-search 20 --seed 0   # greedy improved by local search within 20 s
shiftopt experiment --out results            # experiment report data, about 15 minutes (docs/experiments.md)
shiftopt generate-input --seed 7 --out week.xlsx   # a valid input unlike the samples, for testing
```

Rules that depend on the current time (a shift that has started cannot be locked, changed
or reported absent) use the computer's clock. The sample week (1-6 November 2026) is in the
past, so for demos and tests the time can be fixed:

```bash
shiftopt --now 2026-11-03T07:00 lock E003 Wednesday        # this command only
export SHIFTOPT_NOW=2026-11-03T07:00                        # every command (and the chat server)
```

## Chat client (MCP)

The manager works through an existing MCP chat client; the server runs on the same computer
over stdio and uses the same database as the command line.

```bash
shiftopt-mcp --db shiftopt.db --export-dir exports      # or: python -m shiftopt.mcp_server ...
```

Claude Desktop: Settings → Developer → Edit Config, then add (use absolute paths):

```json
{
  "mcpServers": {
    "yashiftoptimizer": {
      "command": "/absolute/path/to/.venv/bin/shiftopt-mcp",
      "args": ["--db", "/absolute/path/to/shiftopt.db", "--export-dir", "/absolute/path/to/exports"],
      "env": {"SHIFTOPT_NOW": "2026-11-02T07:00"}
    }
  }
}
```

On Windows the command is `C:\path\to\.venv\Scripts\shiftopt-mcp.exe`. Restart the client after editing.
The `env` line fixes the server's current time for a demo with the sample files; leave it out to use the clock.
Tools so far: `get_system_status` (also shows the current time the server uses), `import_input`, `create_schedule`, `get_run_status`, `resolve_reference`, `approve_draft`, `list_changes`, `get_coverage`, `get_employee_schedule`, `export_schedule`, `lock_shift`, `unlock_shift`, `report_absence`, `repair_schedule` (a single replacement for the same shift, or else re-optimized future shifts), `compare_draft` (the changes and the numbers before and after), `add_staffing_buffer` (decision support: more or fewer employees in chosen hours, then `repair_schedule` re-plans the future shifts, mode REPLANNED), `explain_shortage` (for every understaffed half-hour, why each missing employee is not there: unavailable, absent, on a break, on another shift, at the weekly limit, or still free). `get_system_status` also lists open absences and the staffing buffers in the active input. A solve runs on a worker thread, so the server stays responsive.
Every number the assistant reports comes from a tool result; business errors come back as
`{"ok": false, "error": {"code", "message", "candidates"}}` so the assistant can ask the manager.

**Security settings** (threat model: [docs/security.md](docs/security.md)):

* `import_input` reads files only from the user's home folder (desktop, downloads, OneDrive).
  To allow another folder, add `--import-dir <folder>` to `args`, or set `SHIFTOPT_IMPORT_DIRS`
  in `env` (several folders separated by `;` on Windows, `:` elsewhere).
* In the client, keep `approve_draft` on **Needs approval** (Claude Desktop: the connector's tool
  permissions). Approval is the one action that changes the active schedule; this way a person
  confirms every approval, even if text in the data tries to trigger one.

## Test

```bash
pytest -q
```

CI runs the same command on every push (`.github/workflows/ci.yml`).

### Acceptance cases (spec section 10)

Each key acceptance case of spec section 10 and the tests that cover it (`file::test`):

| Spec case | Tests |
| --- | --- |
| Shift and break boundaries | `test_acceptance.py::test_shift_covers_its_last_half_hour_but_not_its_end`, `test_domain.py::test_half_open_interval_excludes_end`, `test_validator_rules.py::test_break_too_early`, `::test_break_too_late`, `::test_breaks_too_close`, `::test_wrong_break_count`, `::test_shift_not_matching_template`, `test_greedy.py::test_break_options_follow_the_break_rules` |
| Breaks reduce coverage | `test_validator_rules.py::test_break_reduces_coverage`, `test_domain.py::test_break_removes_only_its_own_slot`, `test_engine.py::test_breaks_are_placed_where_they_cost_no_coverage`, `::test_two_employees_stagger_breaks` |
| Unavailable days | `test_validator_rules.py::test_work_on_unavailable_day`, `test_engine.py::test_unavailable_days_and_five_shift_cap`, `test_import_errors.py::test_unavailable_day_out_of_range` |
| Four and five shifts | `test_acceptance.py::test_exactly_four_and_exactly_five_shifts_are_accepted`, `::test_three_and_six_shifts_are_rejected`, `::test_engine_gives_four_to_five_shifts_even_when_demand_wants_six`, `test_validator_rules.py::test_too_few_shifts`, `test_engine.py::test_minimum_is_not_lowered_automatically` |
| The 40-hour count includes breaks | `test_acceptance.py::test_five_8h_shifts_count_as_40_paid_hours_including_breaks`, `::test_shift_reported_without_its_breaks_is_rejected`, `test_validator_rules.py::test_six_shifts_and_over_40_hours` |
| A missing hour versus zero demand | `test_import_samples.py::test_missing_hour_is_forbidden_but_zero_demand_is_allowed`, `test_validator_rules.py::test_shift_in_missing_hour`, `test_import_errors.py::test_template_outside_active_hours` |
| Duplicates in the input | `test_import_errors.py::test_duplicate_employee_id`, `::test_duplicate_shift_id`, `::test_duplicate_demand_key`, `::test_same_unavailable_day_twice` |
| Locks and past shifts kept | `test_repair_replacement.py::test_started_and_locked_shifts_stay_exactly_as_they_are`, `test_repair_reoptimize.py::test_started_and_locked_shifts_are_fixed_and_the_past_gets_no_new_shift`, `test_locks.py::test_repair_draft_that_changes_a_locked_shift_is_refused`, `::test_started_and_completed_shifts_cannot_be_locked`, `test_absence.py::test_started_shift_cannot_be_reported`, `test_approve_over_active.py` (no draft, initial or repair, rewrites started or locked shifts of the active schedule) |
| Absence exemption | `test_absence.py::test_exemption_is_only_for_the_absent_employee`, `test_engine.py::test_absence_exemption_allows_fewer_than_four_shifts`, `test_validator_rules.py::test_absence_exemption_allows_three_shifts` |
| Approving a stale version | `test_stale_draft.py` (all tests), `test_compare.py::test_only_approval_changes_the_active_schedule_and_a_stale_repair_is_refused`, `test_approve_over_active.py::test_a_new_initial_draft_after_the_week_started_cannot_undo_a_repair` |
| A deliberately wrong result in the independent checker | `test_validator_mutations.py` (one wrong schedule per checker rule, plus a test that fails if a rule has no case), `test_validator_independence.py` |
| No preferences; a preference that cannot be met | Groups of three only; does not apply to a pair (spec section 2) |

With only 4, 6 and 8-hour templates (spec section 6) and at most five shifts, 40 paid hours
can be reached but not exceeded by valid shifts. The 40-hour tests therefore check that breaks
are counted (40, not 37.5) and that a schedule over 40 is rejected.

## Layout

| Package | Responsibility | Status |
| --- | --- | --- |
| `shiftopt/domain.py` | Shared model: 30-minute slots, half-open intervals | Sprint 1 |
| `shiftopt/ingest` | Excel import, schema 1.0 checks, errors by sheet/row/column | Sprint 1 |
| `shiftopt/db` | Input tables, runs, schedule versions, assignments with locks, absences, audit log | Sprints 1-4 |
| `shiftopt/validator` | Independent hard-rule checker and metrics; never imports `engine` | Sprint 1 |
| `shiftopt/engine` | CP-SAT model: shortage first, then cost, one time budget ([docs/model.md](docs/model.md)) | Sprint 2 |
| `shiftopt/service` | Runs and drafts, approval, locks, absences, repair, comparison | Sprints 2-4 |
| `shiftopt/mcp_server` | MCP server (SDK 2.x `MCPServer`): typed tools, structured errors, stdio | Sprint 3 |
| `shiftopt/export` | Output workbook (RunSummary, Schedule, Coverage, EmployeeSummary, Instructions); metrics from the independent checker, values only; a chart per day on the Coverage sheet (required, scheduled, shortage) | Sprints 3, 6 |
| `shiftopt/baseline` | Greedy baseline for comparison, checked by the same independent checker ([docs/model.md](docs/model.md), section 9) | Sprint 5 |
| `shiftopt/bounds.py` | Lower bound on shortage by a min-cost flow relaxation ([docs/model.md](docs/model.md), section 10) | Sprint 5 |
| `samples/` | Course sample files (input schema 1.0, sample output) | |
| `docs/model.md` | Optimization model: variables, constraints, objective order, time budget | Sprint 2 |
| `docs/security.md` | Threat model and defenses: prompt injection, path traversal, least privilege | Sprint 6 |
| `docs/experiments.md` | Experiment report: engine against the greedy and local search, infeasible and time-out cases, a repair ([raw results](docs/experiments/)) | Sprint 5 |
| `shiftopt/generate.py` | Generator of valid inputs unlike the samples (`shiftopt generate-input`); kept examples in `tests/generated` | Sprint 6 |
| `shiftopt/experiments.py` | Runner for the experiment report (`shiftopt experiment`) | Sprint 5 |

## Conventions

- Times are minutes since midnight; intervals are half-open `[start, end)`.
- Coverage is per 30-minute slot; hourly demand applies to both halves of the hour.
- Day of week: 1 Sunday ... 6 Friday.
- Errors are reported, never silently dropped. Valid input with no possible schedule is
  `INFEASIBLE`, not `INVALID_INPUT`; running out of time is `NO_SOLUTION_FOUND`, never `INFEASIBLE`.
- Every schedule the engine returns is re-checked by the independent validator before it is
  saved as a draft. A new run never changes the active schedule.
- Money is stored in whole cents.
