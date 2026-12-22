"""After a staffing buffer, the chat's questions use the current requirement (review of 22.12.2026).

Found in the demo of the basketball scenario: after "+2 on Tuesday 14-16", asking where the
active schedule is short answered "nowhere", because it was measured against the requirement it
was planned for. get_coverage and explain_shortage now measure a schedule against the current
requirement when a buffer made it from the schedule's input, and say so. The schedule, its run
totals and its Excel export are unchanged: the export reflects one result version and its
Coverage must add up to the run's TotalShortageSlots (spec section 7).
"""
from __future__ import annotations

import datetime as dt

import openpyxl
import pytest

from shiftopt import clock
from shiftopt.db import Store
from shiftopt.export import export_run
from shiftopt.ingest import import_workbook
from shiftopt.mcp_server import build_server
from shiftopt.service import approve_draft, run_initial
from shiftopt.service.buffer import add_staffing_buffer
from shiftopt.service.explain import explain_shortage
from shiftopt.service.queries import get_coverage
from shiftopt.service.repair import run_repair
from tests.test_mcp_server import call

TUESDAY = dt.date(2026, 11, 3)


@pytest.fixture(autouse=True)
def fixed_now():
    clock.set_now(dt.datetime(2026, 10, 31, 12, 0))
    yield
    clock.set_now(None)


@pytest.fixture
def store(tmp_path, small_input):
    s = Store(str(tmp_path / "db.sqlite"))
    assert import_workbook(s, small_input).status == "OK"
    v = run_initial(s, 10, workers=2).run
    assert v.total_shortage_slots == 0
    approve_draft(s, v.schedule_version)
    return s


def test_without_a_buffer_nothing_changes(store):
    info, r = get_coverage(store)
    assert info["requirement_version"] == "IN-0001" and info["requirement_note"] is None
    assert r.total_shortage_slots == 0


def test_the_active_schedule_is_measured_against_the_buffered_requirement(store):
    add_staffing_buffer(store, TUESDAY, 14, 16, 2, "basketball game")
    info, r = get_coverage(store, day_text="Tuesday")
    assert info["requirement_version"] == "IN-0002"
    assert "basketball game" in info["requirement_note"] and "planned for IN-0001" in info["requirement_note"]
    short = {x.slot_start for x in r.shortage_slots}
    assert short and short <= {"14:00", "14:30", "15:00", "15:30"} and r.total_shortage_slots > 0
    _, e = explain_shortage(store, None, "Tuesday")
    assert {x.slot_start for x in e.explained} == short
    assert all(x.required == 5 for x in e.explained)


def test_run_totals_and_export_keep_the_planned_requirement(store, tmp_path):
    active = store.active_schedule_version()
    run = store.get_run(store.schedule_version_info(active)["run_id"])
    add_staffing_buffer(store, TUESDAY, 14, 16, 2)
    assert store.get_run(run.run_id).total_shortage_slots == 0
    wb = openpyxl.load_workbook(export_run(store, active, tmp_path / "out.xlsx"))
    assert sum(r[5].value for r in wb["Coverage"].iter_rows(min_row=2)) == 0     # = TotalShortageSlots
    summary = {r[0].value: r[1].value for r in wb["RunSummary"].iter_rows(min_row=2)}
    assert summary["TotalShortageSlots"] == 0


def test_the_replanned_draft_is_planned_on_the_current_requirement(store):
    add_staffing_buffer(store, TUESDAY, 14, 16, 2)
    draft = run_repair(store, 10, workers=2).run.schedule_version
    info, r = get_coverage(store, draft)
    assert info["requirement_version"] == "IN-0002" and info["requirement_note"] is None
    assert r.total_shortage_slots == store.get_run(info["run_id"]).total_shortage_slots


def test_two_buffers_are_both_named(store):
    add_staffing_buffer(store, TUESDAY, 14, 16, 2, "game")
    add_staffing_buffer(store, TUESDAY, 10, 11, 1, "training")
    info, _ = get_coverage(store)
    assert info["requirement_version"] == "IN-0003"
    assert info["requirement_note"].index("game") < info["requirement_note"].index("training")


def test_a_new_file_is_not_used_for_the_old_schedule(store, small_input):
    assert import_workbook(store, small_input).status == "OK"
    info, _ = get_coverage(store)
    assert info["requirement_version"] == "IN-0001" and info["requirement_note"] is None


def test_chat_tools_report_the_requirement(store, tmp_path):
    srv = build_server(store, export_dir=tmp_path)
    call(srv, "add_staffing_buffer", {"day": "Tuesday", "from_hour": 14, "to_hour": 16, "extra": 2, "reason": "game"})
    cov = call(srv, "get_coverage", {"day": "Tuesday"}).structured_content
    assert cov["ok"] and cov["requirement_version"] == "IN-0002" and "game" in cov["requirement_note"]
    assert cov["total_shortage_slots"] > 0
    ex = call(srv, "explain_shortage", {"day": "Tuesday"}).structured_content
    assert ex["ok"] and ex["requirement_version"] == "IN-0002" and ex["total_shortage_slots"] == cov["total_shortage_slots"]
