"""Approve a draft so that it becomes the active schedule (SCRUM-37, spec section 4).

"The active schedule changes only after the manager explicitly approves the draft
version." Before approving, the server checks that the input the draft is based on is
still current, that the schedule version it is based on (repair drafts) is still the
active one, and that the schedule passes the independent checker; the language
model's opinion is never relied on. Approval is the only operation that changes the
active schedule; it runs in one transaction that also writes the audit-log entry
(SCRUM-24), so there is no approval without a record.

Initial drafts have no base (spec section 8), so choosing another initial draft of the
same input is allowed; BASE_VERSION_STALE applies to drafts that have one (SCRUM-38).

A repair draft must also keep every shift that is locked in the active schedule, with
the same template and breaks (spec section 3, SCRUM-39). A lock can be set after the
draft was made, so this is checked at approval (LOCK_VIOLATED). The one exception is the
shift of an employee reported absent, which is removed even if locked (spec section 3);
the draft marks that employee as exempt from the minimum.

No draft, initial or repair, may give a shift to an employee on a day they are reported
absent (SCRUM-40); approving a repair draft that removes an absent shift resolves it. This
holds for resolved absences too: a reported absence stays true for that day.

Any draft that would replace an active schedule of the same week (the same input, or another
version of that week's input, such as one made by a staffing buffer), initial drafts included,
must also keep what the week has already fixed (spec section 3: "shifts that have started or
are completed, and locked shifts, are kept, breaks included"):

  * every shift that has started by now, in the active schedule or in the draft, is the same
    in both (same template, times and breaks), so an approval never rewrites the past or adds
    a shift to it (SHIFT_STARTED). The shift of an employee reported absent is the exception:
    it is removed even after its start time;
  * every locked shift of the active schedule is kept exactly (LOCK_VIOLATED).

Without this, a new initial draft made after the week started could be approved over a
repaired schedule and silently undo its absences, locks and past shifts. Such a week is
changed through a repair draft instead.
"""
from __future__ import annotations

import datetime as dt
from dataclasses import dataclass, field

from shiftopt import clock
from shiftopt.db import Store
from shiftopt.db.store import StaleState
from shiftopt.domain import Schedule, fmt_minutes
from shiftopt.service.absence import absent_shifts_kept
from shiftopt.validator import validate


class ApprovalRefused(Exception):
    def __init__(self, code: str, message: str, details: list[str] | None = None):
        super().__init__(message)
        self.code, self.message, self.details = code, message, details or []

    def __str__(self) -> str:
        return f"{self.code}: {self.message}"


@dataclass
class ApprovalOutcome:
    schedule_version: str
    run_id: str
    approved_at: dt.datetime
    replaced_version: str | None
    total_cost: float | None
    total_shortage_slots: int | None
    validation_details: list[str] = field(default_factory=list)


def locked_shifts_not_kept(active, draft, absent: set[tuple[str, dt.date]] = frozenset()) -> list[str]:
    """Locked shifts of `active` that `draft` does not keep exactly (template, times, breaks).
    The one locked shift that may be missing is the one of a reported absence, matched by
    employee AND date (`absent`): an absence on Wednesday does not free the same employee's
    locked Thursday shift (spec section 3: "all other locks are kept")."""
    kept = {(a.employee_id, a.date): a for a in draft.assignments}
    out = []
    for a in active.assignments:
        if not a.is_locked:
            continue
        b = kept.get((a.employee_id, a.date))
        if b is None and (a.employee_id, a.date) in absent:
            continue
        if b is None or (b.shift_id, b.start, b.end, b.breaks) != (a.shift_id, a.start, a.end, a.breaks):
            out.append(f"{a.employee_id} on {a.date.isoformat()} ({a.shift_id}) is locked and was "
                       f"{'removed' if b is None else 'changed'}")
    return out


def _shift_key(a) -> tuple:
    return (a.shift_id, a.start, a.end, tuple(a.breaks))


def started_shifts_not_kept(active: Schedule, draft: Schedule, at: dt.datetime,
                            absent: set[tuple[str, dt.date]] = frozenset()) -> list[str]:
    """Shifts that have started by `at`, in `active` or in `draft`, and are not the same in both
    (spec section 3: the past is kept as it is). (employee, date) pairs in `absent` are skipped:
    the absent employee's shift is removed whenever the repair is approved."""
    old = {(a.employee_id, a.date): a for a in active.assignments}
    new = {(a.employee_id, a.date): a for a in draft.assignments}
    out = []
    for key in sorted(old.keys() | new.keys(), key=lambda k: (k[1], k[0])):
        if key in absent:
            continue
        a, b = old.get(key), new.get(key)
        started = [x for x in (a, b) if x is not None and clock.has_started(x.date, x.start, at)]
        if not started or (a is not None and b is not None and _shift_key(a) == _shift_key(b)):
            continue
        s = started[0]
        when = f"{key[1].isoformat()} {fmt_minutes(s.start)}"
        if b is None:
            out.append(f"{key[0]} on {when} ({a.shift_id}) has started and would be removed")
        elif a is None:
            out.append(f"{key[0]} on {when} ({b.shift_id}) would be added to a shift that has started")
        else:
            out.append(f"{key[0]} on {when} ({a.shift_id}) has started and would be changed")
    return out


def approve_draft(store: Store, version: str, *, now: dt.datetime | None = None) -> ApprovalOutcome:
    version = version.strip().upper()
    info = store.schedule_version_info(version) if version.startswith("SV-") else None
    if info is None:
        raise ApprovalRefused("NOT_FOUND", f"Schedule version {version} not found.")
    if info["approval_status"] != "DRAFT":
        state = "the active schedule" if info["is_active"] else "approved earlier and later replaced"
        raise ApprovalRefused("ALREADY_APPROVED", f"{version} is not a draft: it is {state}.")

    active_input = store.active_input_version()
    if info["input_version"] != active_input:
        raise ApprovalRefused("INPUT_VERSION_STALE",
                              f"{version} was made from input {info['input_version']}, but the current input is "
                              f"{active_input}. Create a new schedule for the current input.")

    active_schedule = store.active_schedule_version()
    if info["base_version"] is not None and info["base_version"] != active_schedule:
        now = active_schedule or "no active schedule"
        raise ApprovalRefused("BASE_VERSION_STALE",
                              f"{version} was built on {info['base_version']}, but the active schedule is now {now}. "
                              "Approving it would overwrite a newer schedule; create a new draft instead.")

    draft = store.load_schedule(version)
    active_info = store.schedule_version_info(active_schedule) if active_schedule else None
    week = store.input_version_info(info["input_version"])["week_start"]
    if active_info is not None and store.input_version_info(active_info["input_version"])["week_start"] == week:
        # The draft would replace a schedule of the same week: keep its past and its locks,
        # whether the draft is a repair or a new initial schedule, and whichever input version
        # of the week it was planned on (spec section 3).
        active = store.load_schedule(active_schedule)
        absent_days = {(a["employee_id"], a["date"]) for a in store.list_absences(week_start=week)}
        at = now or clock.now()
        past = started_shifts_not_kept(active, draft, at, absent_days)
        if past:
            raise ApprovalRefused("SHIFT_STARTED",
                                  f"{version} would change {len(past)} shift(s) of the active schedule {active_schedule} "
                                  f"that had already started by {at:%Y-%m-%d %H:%M}; it was not approved. Once the "
                                  "week has started, the schedule is changed through a repair (report the absence, "
                                  "then repair the schedule), which keeps the past as it is.", past)
        broken = locked_shifts_not_kept(active, draft, absent_days)
        if broken:
            raise ApprovalRefused("LOCK_VIOLATED",
                                  f"{version} changes {len(broken)} locked shift(s) of the active schedule "
                                  f"{active_schedule}; it was not approved. Unlock them first, or create a new "
                                  "repair draft.", broken)
    absent = absent_shifts_kept(store, info["input_version"], draft)
    if absent:
        raise ApprovalRefused("VALIDATION_FAILED",
                              f"{version} gives a shift to an employee on a day they are reported absent; it "
                              "was not approved. Repair the active schedule instead.", absent)

    run = store.get_run(info["run_id"])
    report = validate(store.load_input(info["input_version"]), draft, group_size=run.group_size)
    if not report.passed:
        details = [str(v) for v in report.violations[:20]]
        raise ApprovalRefused("VALIDATION_FAILED",
                              f"{version} does not pass the independent checker "
                              f"({len(report.violations)} violation(s)); it was not approved.", details)

    expected_active = active_schedule
    try:
        approved_at, replaced = store.approve(version, expected_input=active_input, expected_active=expected_active)
    except StaleState as e:
        # The state changed between the checks above and the write: refuse, nothing was changed.
        messages = {"INPUT_VERSION_STALE": "A new input was imported while approving; nothing was changed.",
                    "ACTIVE_CHANGED": "The active schedule changed while approving; nothing was changed. Try again.",
                    "ALREADY_APPROVED": f"{version} was approved by another request; nothing was changed.",
                    "BASE_VERSION_STALE": f"The schedule {version} was built on is no longer active; nothing was "
                                          "changed."}
        code = e.code if e.code in ("INPUT_VERSION_STALE", "ALREADY_APPROVED", "BASE_VERSION_STALE") else "CONFLICT"
        raise ApprovalRefused(code, messages[e.code]) from e

    return ApprovalOutcome(schedule_version=version, run_id=info["run_id"], approved_at=approved_at,
                           replaced_version=replaced, total_cost=run.total_cost,
                           total_shortage_slots=run.total_shortage_slots)
