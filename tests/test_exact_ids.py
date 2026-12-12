"""SCRUM-131: IDs are shown exactly as the system stores them, and cost is shown (spec section 4)."""
from __future__ import annotations

import re

from shiftopt.db import Store
from shiftopt.ingest import import_workbook
from shiftopt.mcp_server import build_server
from shiftopt.mcp_server.server import INSTRUCTIONS
from shiftopt.service import run_initial
from tests.test_mcp_server import call


def test_instructions_say_to_copy_ids_exactly_and_show_cost():
    text = " ".join(INSTRUCTIONS.split())
    assert "copy every employee, shift, run and schedule version ID exactly as the tool returned it" in text
    assert "(E001, not E01 or E1; SV-0002, not draft 2)" in text
    assert "Never shorten, pad or renumber an ID" in text
    assert "whenever a tool result includes cost" in text and "a cost column in any table of shifts" in text


def test_day_query_returns_full_ids_and_cost_per_shift(tmp_path, small_input):
    store = Store(str(tmp_path / "db.sqlite"))
    import_workbook(store, small_input)
    v = run_initial(store, 10, workers=2, seed=0).run.schedule_version
    out = call(build_server(store, export_dir=tmp_path), "get_coverage", {"ref": v, "day": "Wednesday"}).structured_content
    assert out["schedule_version"] == v and re.fullmatch(r"SV-\d{4}", v)
    shifts = out["day_shifts"]
    assert shifts
    for s in shifts:
        assert re.fullmatch(r"E\d{3}", s["employee_id"]), s["employee_id"]   # as stored: E001, never E01
        assert s["shift_id"] in {t for t in store.load_input(store.active_input_version()).templates}
        assert s["cost"] > 0
