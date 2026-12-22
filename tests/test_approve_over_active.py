"""Approving a draft over an active schedule of the same week (spec sections 3 and 4).

Spec section 3: "shifts that have started or are completed, and locked shifts, are kept,
breaks included", and the absent employee's shift is removed. Spec section 4: before a
draft is approved, the server checks that what it is based on is still current.

An initial draft has no base schedule, so before this check a new initial draft made after
the week had started could be approved over a repaired schedule: the absent employee got the
day back, every lock was dropped and the started shifts were rewritten (found in the review of
22.12.2026). Now every draft that would replace an active schedule of the same input must keep
its started shifts (SHIFT_STARTED) and its locked shifts (LOCK_VIOLATED), and no draft may give
a shift on a reported absence day, open or resolved (VALIDATION_FAILED).
"""
from __future__ import annotations

import dataclasses
import datetime as dt
import types

import pytest

from shiftopt import clock
from shiftopt.db import Store
from shiftopt.domain import Schedule
from shiftopt.ingest import import_workbook
from shiftopt.mcp_server import build_server
from shiftopt.service import ApprovalRefused, approve_draft, run_initial
from shiftopt.service.absence import report_absence
from shiftopt.service.approve import started_shifts_not_kept
from shiftopt.service.locks import set_lock
from shiftopt.service.repair import run_repair
from tests.test_mcp_server import call

SATURDAY_BEFORE = dt.datetime(2026, 10, 31, 12, 0)   # the sample week starts on Sunday 1.11.2026
TUESDAY_NOON = dt.datetime(2026, 11, 3, 12, 0)       # Sunday, Monday and Tuesday morning have started
SUNDAY = dt.date(2026, 11, 1)
WEDNESDAY = dt.date(2026, 11, 4)


@pytest.fixture(autouse=True)
def fixed_now():
    clock.set_now(SATURDAY_BEFORE)
    yield
    clock.set_now(None)


@pytest.fixture
def store(tmp_path, small_input):
    s = Store(str(tmp_path / "db.sqlite"))
    assert import_workbook(s, small_input).status == "OK"
    return s


@pytest.fixture
def first(store):
    """The first schedule of the week, approved before the week starts."""
    v = run_initial(store, 10, workers=2).run.schedule_version
    approve_draft(store, v)
    return v


def copy(schedule: Schedule, drop=lambda a: False) -> Schedule:
    return Schedule(assignments=[dataclasses.replace(a, is_locked=False) for a in schedule.assignments if not drop(a)])


def save_initial(store: Store, schedule: Schedule) -> str:
    """An INITIAL draft (no base) with the given assignments, as a new run would store it."""
    result = types.SimpleNamespace(time_budget_seconds=1, status="FEASIBLE", termination_reason="TEST",
                                   first_feasible_seconds=0.1, total_shortage_slots=None, total_cost=None,
                                   coverage_proven=None, cost_proven=None, solver_info={}, diagnostics=[])
    _, v = store.save_run(input_version=store.active_input_version(), run_type="INITIAL", group_size=2,
                          result=result, validation_passed=True, optimization_seconds=0.1,
                          started_at=dt.datetime.now(), schedule=schedule)
    assert store.schedule_version_info(v)["base_version"] is None
    return v


def snapshot(store):
    return store.active_schedule_version(), store.list_schedule_versions(), store.list_audit(), store.list_absences()


def refused(store, version, code, **kw):
    before = snapshot(store)
    with pytest.raises(ApprovalRefused) as ei:
        approve_draft(store, version, **kw)
    assert ei.value.code == code, ei.value
    assert snapshot(store) == before                     # nothing changes, nothing is logged
    return ei.value


def repaired_mid_week(store, first):
    """The review scenario: a lock and an absence on Wednesday, repaired and approved on Tuesday."""
    sched = store.load_schedule(first)
    wed = [a for a in sched.assignments if a.date == WEDNESDAY]
    absent, kept_locked = wed[0], wed[1]
    set_lock(store, absent.employee_id, WEDNESDAY, True)
    set_lock(store, kept_locked.employee_id, WEDNESDAY, True)
    clock.set_now(TUESDAY_NOON)
    report_absence(store, absent.employee_id, WEDNESDAY)
    repair = run_repair(store, 10, workers=2).run.schedule_version
    assert repair is not None
    approve_draft(store, repair)
    assert store.list_absences()[0]["status"] == "RESOLVED"
    return repair, absent


# ------------------------------------------------------------------ the past is kept
def test_a_new_initial_draft_after_the_week_started_cannot_undo_a_repair(store, first):
    repair, absent = repaired_mid_week(store, first)
    sunday = next(a for a in store.load_schedule(repair).assignments if a.date == SUNDAY)
    # A new schedule of the week as a new run could make it: the first schedule again, so it gives
    # the absent employee Wednesday back and has no locks, and one Sunday shift less.
    draft = save_initial(store, copy(store.load_schedule(first),
                                     drop=lambda a: (a.employee_id, a.date) == (sunday.employee_id, SUNDAY)))
    e = refused(store, draft, "SHIFT_STARTED")
    assert repair in e.message and "2026-11-03 12:00" in e.message and "repair" in e.message
    assert any(sunday.employee_id in d and "would be removed" in d for d in e.details)
    assert store.active_schedule_version() == repair


def test_a_new_initial_run_after_the_week_started_is_refused_through_the_chat(store, first, tmp_path):
    repair, _ = repaired_mid_week(store, first)
    other = run_initial(store, 10, workers=2, seed=1).run.schedule_version
    srv = build_server(store, export_dir=tmp_path)
    r = call(srv, "approve_draft", {"ref": other}).structured_content
    assert not r["ok"] and r["error"]["code"] in ("SHIFT_STARTED", "LOCK_VIOLATED", "VALIDATION_FAILED")
    assert store.active_schedule_version() == repair


def test_a_draft_that_keeps_the_past_can_still_be_approved_mid_week(store, first):
    clock.set_now(TUESDAY_NOON)
    same = save_initial(store, copy(store.load_schedule(first)))
    approve_draft(store, same)
    assert store.active_schedule_version() == same


def test_a_draft_may_not_add_a_shift_that_has_started(store, first):
    sched = store.load_schedule(first)
    sunday = next(a for a in sched.assignments if a.date == SUNDAY)
    active = copy(sched, drop=lambda a: (a.employee_id, a.date) == (sunday.employee_id, SUNDAY))
    out = started_shifts_not_kept(active, sched, TUESDAY_NOON)
    assert out == [f"{sunday.employee_id} on 2026-11-01 {sunday.start // 60:02d}:{sunday.start % 60:02d} "
                   f"({sunday.shift_id}) would be added to a shift that has started"]


def test_the_absent_employees_shift_may_be_removed_after_its_start(store, first):
    sched = store.load_schedule(first)
    a = next(x for x in sched.assignments if x.date == WEDNESDAY)
    without = copy(sched, drop=lambda x: x is a)
    after_start = dt.datetime.combine(WEDNESDAY, dt.time()) + dt.timedelta(minutes=a.start + 1)
    assert started_shifts_not_kept(sched, without, after_start, {(a.employee_id, WEDNESDAY)}) == []
    assert len(started_shifts_not_kept(sched, without, after_start)) == 1


def test_before_the_week_nothing_has_started(store, first):
    sched = store.load_schedule(first)
    assert started_shifts_not_kept(sched, Schedule(), SATURDAY_BEFORE) == []


# ------------------------------------------------------------------ locks and absences
def test_a_new_initial_draft_must_keep_the_locks(store, first):
    a = next(x for x in store.load_schedule(first).assignments if x.date == WEDNESDAY)
    set_lock(store, a.employee_id, WEDNESDAY, True)
    draft = save_initial(store, copy(store.load_schedule(first),
                                     drop=lambda x: (x.employee_id, x.date) == (a.employee_id, WEDNESDAY)))
    e = refused(store, draft, "LOCK_VIOLATED")
    assert a.employee_id in e.details[0] and "removed" in e.details[0]


def test_a_resolved_absence_is_not_given_back(store, first):
    a = next(x for x in store.load_schedule(first).assignments if x.date == WEDNESDAY)
    report_absence(store, a.employee_id, WEDNESDAY)
    repair = run_repair(store, 10, workers=2).run.schedule_version
    approve_draft(store, repair)
    assert store.list_absences()[0]["status"] == "RESOLVED"
    again = save_initial(store, copy(store.load_schedule(first)))      # the first schedule, absent shift included
    e = refused(store, again, "VALIDATION_FAILED")
    assert a.employee_id in e.details[0] and "absent" in e.details[0]
    assert store.list_absences()[0]["status"] == "RESOLVED"
