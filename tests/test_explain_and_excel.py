"""Explaining shortage (service/explain.py) and the Excel export's highlighting and filters
(review of 22.12.2026).

The explanation is decision support computed on the server (spec section 4: numbers and reasons
come from the tools, not from the language model); it changes nothing. The Excel additions are
formatting only: the four data sheets keep their columns and values, with no formulas (spec
section 7).
"""
from __future__ import annotations

import datetime as dt

import openpyxl
import pytest

from shiftopt import clock
from shiftopt.db import Store
from shiftopt.domain import Assignment, Schedule
from shiftopt.export import export_run
from shiftopt.ingest import import_workbook
from shiftopt.mcp_server import build_server
from shiftopt.service import approve_draft, run_initial
from shiftopt.service.absence import report_absence
from shiftopt.service.explain import REASONS, explain, explain_shortage
from tests.builders import h, make_input
from tests.test_mcp_server import call

SUNDAY = dt.date(2026, 11, 1)


@pytest.fixture(autouse=True)
def fixed_now():
    clock.set_now(dt.datetime(2026, 10, 31, 12, 0))
    yield
    clock.set_now(None)


def shift(eid, sid, start, hours, breaks, cost=100.0, date=SUNDAY):
    from shiftopt.domain import Break
    return Assignment(date, eid, sid, start, start + hours * 60, tuple(Break(b, b + 30) for b in breaks),
                      float(hours), cost)


def week():
    """Sunday 08:00-16:00 needs 3; Monday 08:00-12:00 needs 1. E3 is off on Sunday."""
    return make_input([("E1", []), ("E2", []), ("E3", [1]), ("E4", []), ("E5", [])],
                      {1: {hh: 3 for hh in range(8, 16)}, 2: {hh: 1 for hh in range(8, 12)}},
                      [("S8", 1, h(8), 8, 200.0), ("S4", 1, h(8), 4, 100.0), ("M4", 2, h(8), 4, 100.0)])


def groups(x):
    return {g.reason: g for g in x.groups}


def test_every_missing_employee_has_exactly_one_reason():
    data = week()
    sched = Schedule([shift("E1", "S8", h(8), 8, [h(10), h(13)]),
                      shift("E2", "S4", h(8), 4, [h(10)]),
                      shift("E4", "M4", h(8), 4, [h(9)], date=dt.date(2026, 11, 2))])
    r = explain(data, sched, {("E5", SUNDAY)})
    assert r.total_shortage_slots > 0 and r.explained
    for x in r.explained:
        assert x.assigned + sum(g.count for g in x.groups) == len(data.employees)
        assert {g.reason for g in x.groups} <= set(REASONS)
    ten = next(x for x in r.explained if x.slot_start == "10:00")              # E1 and E2 both on a break
    g = groups(ten)
    assert g["UNAVAILABLE"].employees == ["E3 (E3)"] and g["ABSENT"].employees == ["E5 (E5)"]
    assert g["ON_BREAK"].count == 2
    assert g["FREE"].employees == ["E4 (E4)"] and g["FREE"].templates == ["S4", "S8"]   # E4 has no Sunday shift
    twelve = next(x for x in r.explained if x.slot_start == "12:00")           # E2's 4 h shift has ended
    assert groups(twelve)["OTHER_SHIFT"].employees == ["E2 (E2)"]


def test_weekly_limit_and_uncovered_half_hours():
    data = make_input([("E1", [])], {1: {hh: 1 for hh in range(8, 18)}},
                      [("S8", 1, h(8), 8, 200.0)])
    full_week = Schedule([shift("E1", "S8", h(8), 8, [h(10), h(13)], date=SUNDAY + dt.timedelta(days=i))
                          for i in range(1, 6)])
    r = explain(data, full_week, set())
    x = next(x for x in r.explained if x.slot_start == "10:00")
    assert groups(x)["WEEKLY_LIMIT"].count == 1                                # 5 shifts already
    late = next(x for x in r.explained if x.slot_start == "16:30")
    assert late.templates_covering == 0                                        # no template reaches 16:00-18:00


def test_a_break_that_must_fall_on_the_half_hour_does_not_count_as_free():
    # A 4 h shift 08:00-12:00 can only break at 09:00-09:30 or 09:30-10:00 or 10:00-10:30 (60 min
    # from either end), so at 09:30 the break can still avoid it; a 4 h shift with one option cannot.
    from shiftopt.service.explain import _break_can_avoid
    data = week()
    s4 = data.templates["S4"]
    rule = data.break_rules[4]
    assert _break_can_avoid(s4, rule, h(9, 30))
    narrow = type(rule)(4, 1, 30, 60, 150, 60)         # only one break start (09:00) remains
    assert not _break_can_avoid(s4, narrow, h(9))


@pytest.fixture
def large(tmp_path, large_input):
    s = Store(str(tmp_path / "db.sqlite"))
    assert import_workbook(s, large_input).status == "OK"
    return s


def test_proven_coverage_leaves_no_free_employee_and_explains_the_sample(large):
    run = run_initial(large, 30, workers=8).run
    if not run.coverage_proven:
        pytest.skip("coverage not proven on this machine within the budget")
    info, r = explain_shortage(large, run.schedule_version)
    assert r.total_shortage_slots == run.total_shortage_slots and r.free_employees_total == 0
    # Input_Large_50 is short because too few employees are available: everyone else is working.
    x = r.explained[0]
    assert set(groups(x)) <= {"UNAVAILABLE", "ABSENT", "WEEKLY_LIMIT", "ON_BREAK", "OTHER_SHIFT"}


@pytest.fixture
def small(tmp_path, small_input):
    s = Store(str(tmp_path / "db.sqlite"))
    assert import_workbook(s, small_input).status == "OK"
    return s


def test_chat_tool_and_absences(small, tmp_path):
    v = run_initial(small, 10, workers=2).run.schedule_version
    approve_draft(small, v)
    srv = build_server(small, export_dir=tmp_path)
    r = call(srv, "explain_shortage", {}).structured_content
    assert r["ok"] and r["schedule_version"] == v and r["total_shortage_slots"] == 0 and r["explained"] == []
    bad = call(srv, "explain_shortage", {"day": "Saturday"}).structured_content
    assert not bad["ok"] and bad["error"]["code"] == "NOT_FOUND"
    a = next(x for x in small.load_schedule(v).assignments if x.date == dt.date(2026, 11, 4))
    report_absence(small, a.employee_id, a.date)
    _, e = explain_shortage(small, v, "Wednesday")
    assert e.day == dt.date(2026, 11, 4)         # the active schedule still has the shift: no new shortage


# ------------------------------------------------------------------ Excel: highlighting and filters
def test_export_highlights_shortage_and_has_filters(large, tmp_path):
    run = run_initial(large, 5, workers=2).run
    path = export_run(large, run.run_id, tmp_path / "out.xlsx")
    wb = openpyxl.load_workbook(path)
    assert wb.sheetnames[:4] == ["RunSummary", "Schedule", "Coverage", "EmployeeSummary"]
    cov = wb["Coverage"]
    short_rows = [r for r in cov.iter_rows(min_row=2) if (r[5].value or 0) > 0]
    ok_rows = [r for r in cov.iter_rows(min_row=2) if not r[5].value]
    assert short_rows and ok_rows
    assert all(c.fill.fgColor.rgb.endswith("FFC7CE") for r in short_rows for c in r)
    assert all(not r[0].fill.fgColor.rgb.endswith("FFC7CE") for r in ok_rows)
    surplus = [r for r in cov.iter_rows(min_row=2) if (r[6].value or 0) > 0]
    assert all(r[6].fill.fgColor.rgb.endswith("C6EFCE") for r in surplus)
    for name in ("Schedule", "Coverage", "EmployeeSummary"):
        ws = wb[name]
        assert ws.auto_filter.ref == f"A1:{openpyxl.utils.get_column_letter(ws.max_column)}{ws.max_row}"
        assert not ws.conditional_formatting                          # fills, not rules
        assert all(c.data_type != "f" for row in ws.iter_rows() for c in row)   # values only (spec section 7)
    notes = {r[0].value: r[1].value for r in wb["Instructions"].iter_rows(min_row=2)}
    assert "אדומה" in notes["צבעים וסינון"]


def test_export_without_a_schedule_keeps_headers_only(tmp_path, infeasible_input):
    s = Store(str(tmp_path / "db.sqlite"))
    assert import_workbook(s, infeasible_input).status == "OK"
    run = run_initial(s, 5, workers=2).run
    wb = openpyxl.load_workbook(export_run(s, run.run_id, tmp_path / "out.xlsx"))
    for name in ("Schedule", "Coverage", "EmployeeSummary"):
        assert wb[name].max_row == 1 and wb[name].auto_filter.ref is not None
