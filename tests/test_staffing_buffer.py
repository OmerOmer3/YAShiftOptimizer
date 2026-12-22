"""Staffing buffer, decision support (lecturer feedback 22.12.2026; service/buffer.py).

"I know there is a basketball game on Tuesday evening and some employees will not show up, so
I thicken that shift in advance." The manager raises RequiredEmployees for some hours, the
system plans for it, and the comparison shows what it costs.

Spec rules this must keep: an hour not in Demand stays forbidden (section 1); RequiredEmployees
is a whole number >= 0 (section 5); every input version is stored and the file is not edited
(section 4); nothing becomes active without approval (section 4); started, completed and locked
shifts and the absences are kept (section 3); the output schema is unchanged (section 7).
"""
from __future__ import annotations

import dataclasses
import datetime as dt

import openpyxl
import pytest

from shiftopt import clock
from shiftopt.cli import main
from shiftopt.db import Store
from shiftopt.export import export_run
from shiftopt.ingest import import_workbook
from shiftopt.mcp_server import build_server
from shiftopt.service import ApprovalRefused, approve_draft, run_initial
from shiftopt.service.absence import AbsenceRefused, report_absence
from shiftopt.service.buffer import BufferRefused, add_staffing_buffer
from shiftopt.service.compare import compare
from shiftopt.service.repair import run_repair
from shiftopt.validator import validate
from tests.test_approve_over_active import save_initial
from tests.test_mcp_server import call

SATURDAY_BEFORE = dt.datetime(2026, 10, 31, 12, 0)
MONDAY_NOON = dt.datetime(2026, 11, 2, 12, 0)
TUESDAY = dt.date(2026, 11, 3)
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
def active(store):
    v = run_initial(store, 10, workers=2).run.schedule_version
    approve_draft(store, v)
    return v


# ------------------------------------------------------------------ the new input version
def test_buffer_makes_a_new_active_version_and_changes_only_those_hours(store):
    before = store.load_input("IN-0001")
    out = add_staffing_buffer(store, TUESDAY, 14, 16, 2, "basketball game")
    assert (out.input_version, out.derived_from) == ("IN-0002", "IN-0001")
    assert store.active_input_version() == "IN-0002"
    after = store.load_input("IN-0002")
    changed = {k for k in before.demand if before.demand[k].required != after.demand[k].required}
    assert changed == {(TUESDAY, 14 * 60), (TUESDAY, 15 * 60)}
    assert all(after.demand[k].required == before.demand[k].required + 2 for k in changed)
    assert set(after.demand) == set(before.demand)                       # no hour opened or closed
    assert (after.employees, after.templates, after.break_rules) == (before.employees, before.templates,
                                                                     before.break_rules)
    assert store.load_input("IN-0001").demand == before.demand          # the file's version is unchanged
    info = store.input_version_info("IN-0002")
    assert info["derived_from"] == "IN-0001" and "basketball game" in info["note"] and "14:00-16:00" in info["note"]
    assert info["file_name"] == before.source_file                      # RunSummary InputFile: the source file


@pytest.mark.parametrize("args, code", [
    ((TUESDAY, 22, 23, 1), "INVALID_PARAMETER"),       # not in Demand: forbidden hours stay forbidden
    ((TUESDAY, 7, 9, 1), "INVALID_PARAMETER"),         # 07:00 is not active
    ((dt.date(2026, 11, 7), 10, 12, 1), "INVALID_PARAMETER"),   # Saturday, outside the week
    ((TUESDAY, 12, 12, 1), "INVALID_PARAMETER"),       # empty range
    ((TUESDAY, 10, 12, 0), "INVALID_PARAMETER"),       # nothing to change
    ((TUESDAY, 10, 12, 51), "INVALID_PARAMETER"),
    ((TUESDAY, 16, 18, -1), "INVALID_PARAMETER"),      # 16:00 and 17:00 need 0: cannot go below zero
])
def test_refusals_change_nothing(store, args, code):
    with pytest.raises(BufferRefused) as ei:
        add_staffing_buffer(store, *args)
    assert ei.value.code == code
    assert store.active_input_version() == "IN-0001" and store.count_input_versions() == 1


def test_reason_is_kept_as_plain_short_data(store):
    out = add_staffing_buffer(store, TUESDAY, 10, 11, 1, "game\u202e tonight\n" + "x" * 300)
    assert "\u202e" not in out.note and "\n" not in out.note and len(out.note) < 200


def test_two_buffers_add_up(store):
    add_staffing_buffer(store, TUESDAY, 14, 16, 2)
    add_staffing_buffer(store, TUESDAY, 15, 16, 1)
    data = store.load_input()
    assert [data.demand[(TUESDAY, h * 60)].required for h in (14, 15)] == [3 + 2, 3 + 3]
    assert [v["input_version"] for v in store.input_lineage("IN-0003")] == ["IN-0003", "IN-0002", "IN-0001"]


# ------------------------------------------------------------------ planning before a schedule is active
def test_without_an_active_schedule_the_new_requirement_is_planned_from_scratch(store):
    old = run_initial(store, 10, workers=2).run
    out = add_staffing_buffer(store, TUESDAY, 14, 16, 2)
    assert out.active_schedule_version is None and "create_schedule" in out.next_step
    with pytest.raises(ApprovalRefused) as ei:                          # planned for the old requirement
        approve_draft(store, old.schedule_version)
    assert ei.value.code == "INPUT_VERSION_STALE"
    new = run_initial(store, 10, workers=2).run
    assert new.input_version == "IN-0002" and new.validation_passed
    sched = store.load_schedule(new.schedule_version)
    working = sum(1 for a in sched.assignments if a.date == TUESDAY for s in a.working_slots() if 14 * 60 <= s < 16 * 60)
    assert working + new.total_shortage_slots >= 4 * 5                  # 4 half-hours x 5 required, or reported short


# ------------------------------------------------------------------ re-planning an active schedule
def test_repair_replans_the_active_schedule_and_compare_shows_the_price(store, active):
    out = add_staffing_buffer(store, TUESDAY, 14, 16, 2, "game")
    assert out.active_schedule_version == active and "repair_schedule" in out.next_step
    assert store.active_schedule_version() == active                     # a buffer changes no schedule
    rep = run_repair(store, 10, workers=2)
    assert rep.mode == "REPLANNED" and rep.run.run_type == "REPAIR" and rep.run.validation_passed
    assert rep.run.input_version == "IN-0002" and rep.run.base_schedule_version == active
    c = compare(store, rep.run.schedule_version)
    assert c.before.shortage_slots > 0 and c.after.shortage_slots < c.before.shortage_slots   # both on the new need
    assert c.after.cost >= c.before.cost
    approve_draft(store, rep.run.schedule_version)
    assert store.active_schedule_version() == rep.run.schedule_version


def test_mid_week_replan_keeps_started_and_locked_shifts(store, active):
    sched = store.load_schedule(active)
    locked = next(a for a in sched.assignments if a.date == WEDNESDAY)
    from shiftopt.service.locks import set_lock
    set_lock(store, locked.employee_id, WEDNESDAY, True)
    clock.set_now(MONDAY_NOON)
    add_staffing_buffer(store, TUESDAY, 14, 16, 2)
    rep = run_repair(store, 10, workers=2)
    new = {(a.employee_id, a.date): a for a in store.load_schedule(rep.run.schedule_version).assignments}
    for a in sched.assignments:
        key = (a.employee_id, a.date)
        if clock.has_started(a.date, a.start, MONDAY_NOON) or key == (locked.employee_id, WEDNESDAY):
            assert key in new and (new[key].shift_id, new[key].breaks) == (a.shift_id, a.breaks)
    approve_draft(store, rep.run.schedule_version)


def test_a_new_initial_draft_of_the_buffered_input_cannot_rewrite_the_past(store, active):
    clock.set_now(MONDAY_NOON)
    add_staffing_buffer(store, TUESDAY, 14, 16, 2)
    first = store.load_schedule(active)
    sunday = next(a for a in first.assignments if a.date == dt.date(2026, 11, 1))
    draft = save_initial(store, dataclasses.replace(first, assignments=[
        a for a in first.assignments if (a.employee_id, a.date) != (sunday.employee_id, sunday.date)]))
    assert store.schedule_version_info(draft)["input_version"] == "IN-0002"   # another input version, same week
    with pytest.raises(ApprovalRefused) as ei:
        approve_draft(store, draft)
    assert ei.value.code == "SHIFT_STARTED"


def test_absences_carry_over_to_the_buffered_input(store, active):
    a = next(x for x in store.load_schedule(active).assignments if x.date == WEDNESDAY)
    report_absence(store, a.employee_id, WEDNESDAY)
    add_staffing_buffer(store, TUESDAY, 14, 16, 1)
    rep = run_repair(store, 10, workers=2)
    assert rep.mode == "REPLANNED"
    assert (a.employee_id, WEDNESDAY) not in {(x.employee_id, x.date)
                                              for x in store.load_schedule(rep.run.schedule_version).assignments}
    approve_draft(store, rep.run.schedule_version)
    assert store.list_absences()[0]["status"] == "RESOLVED"               # answered across input versions
    # A later draft may not give the day back, whichever version of the week it is planned on.
    again = save_initial(store, store.load_schedule(active))
    with pytest.raises(ApprovalRefused) as ei:
        approve_draft(store, again)
    assert ei.value.code == "VALIDATION_FAILED"


def test_repair_refuses_when_a_new_file_was_imported(store, active, small_input):
    assert import_workbook(store, small_input).status == "OK"            # IN-0002 from a file, not a buffer
    with pytest.raises(AbsenceRefused) as ei:
        run_repair(store, 10, workers=2)
    assert ei.value.code == "INPUT_VERSION_STALE"


def test_nothing_to_repair_without_absence_or_buffer(store, active):
    with pytest.raises(AbsenceRefused) as ei:
        run_repair(store, 10, workers=2)
    assert ei.value.code == "NOT_FOUND" and "staffing buffer" in ei.value.message


# ------------------------------------------------------------------ export, chat and command line
def test_export_shows_the_buffered_requirement_and_says_why(store, active, tmp_path):
    add_staffing_buffer(store, TUESDAY, 14, 16, 2, "game")
    rep = run_repair(store, 10, workers=2)
    path = export_run(store, rep.run.schedule_version, tmp_path / "out.xlsx")
    wb = openpyxl.load_workbook(path)
    assert wb.sheetnames[:4] == ["RunSummary", "Schedule", "Coverage", "EmployeeSummary"]
    req = {(r[0].value.date(), r[1].value.hour * 60 + r[1].value.minute): r[3].value
           for r in wb["Coverage"].iter_rows(min_row=2)}
    assert req[(TUESDAY, 14 * 60)] == req[(TUESDAY, 14 * 60 + 30)] == 5
    notes = {r[0].value: r[1].value for r in wb["Instructions"].iter_rows(min_row=2)}
    assert "game" in notes["תוספת כוח אדם"] and "14:00-16:00" in notes["תוספת כוח אדם"]
    run_summary = {r[0].value: r[1].value for r in wb["RunSummary"].iter_rows(min_row=2)}
    assert run_summary["InputFile"] == "Input_Small_10.xlsx" and run_summary["RunType"] == "REPAIR"
    assert validate(store.load_input("IN-0002"), store.load_schedule(rep.run.schedule_version)).passed


def test_chat_tool_and_status(store, active, tmp_path):
    srv = build_server(store, export_dir=tmp_path)
    r = call(srv, "add_staffing_buffer", {"day": "שלישי", "from_hour": 14, "to_hour": 16, "extra": 2,
                                          "reason": "משחק כדורסל"}).structured_content
    assert r["ok"] and r["input_version"] == "IN-0002" and r["weekday"] == "Tuesday"
    assert [(c["hour_start"], c["required_before"], c["required_after"]) for c in r["changes"]] == \
        [("14:00", 3, 5), ("15:00", 3, 5)]
    assert r["active_schedule_version"] == active and "repair_schedule" in r["next_step"]
    s = call(srv, "get_system_status", {}).structured_content
    assert s["active_input_version"] == "IN-0002" and "משחק כדורסל" in s["active_input_changes"][0]
    bad = call(srv, "add_staffing_buffer", {"day": "Tuesday", "from_hour": 22, "to_hour": 23, "extra": 1})
    assert not bad.structured_content["ok"] and bad.structured_content["error"]["code"] == "INVALID_PARAMETER"
    rep = call(srv, "repair_schedule", {"time_budget_seconds": 10, "workers": 2}).structured_content
    assert rep["ok"] and rep["mode"] == "REPLANNED"


def test_cli_buffer(store, capsys, tmp_path):
    db = str(tmp_path / "db.sqlite")
    assert main(["--db", db, "buffer", "Tuesday", "14", "16", "2", "--reason", "game"]) == 0
    out = capsys.readouterr().out
    assert "IN-0002" in out and "3 -> 5" in out
    assert main(["--db", db, "buffer", "Tuesday", "22", "23", "1"]) == 1
    assert "not an active hour" in capsys.readouterr().out
