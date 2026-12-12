"""SCRUM-136: a chart per day on the Coverage sheet, without changing the output schema (spec section 7)."""
from __future__ import annotations

import datetime as dt
import re
import zipfile

import openpyxl

from shiftopt.export.service import export_run
from tests.test_export import _rows, exported, solved  # noqa: F401  (module fixtures)


def _chart_xml(path) -> list[str]:
    with zipfile.ZipFile(path) as z:
        return [z.read(n).decode("utf-8") for n in sorted(z.namelist()) if re.match(r"xl/charts/chart\d+\.xml", n)]


def test_one_chart_per_working_day_on_the_coverage_sheet(exported, small_output):
    wb = openpyxl.load_workbook(exported)
    days = {r[0] for r in _rows(exported, "Coverage")[1:]}
    assert len(wb["Coverage"]._charts) == len(days) == 6
    for name in ("Schedule", "EmployeeSummary", "RunSummary"):
        assert wb[name]._charts == []
    # The output schema is unchanged: the same four data sheets first, the same Coverage columns.
    assert wb.sheetnames[:4] == openpyxl.load_workbook(small_output).sheetnames[:4]
    assert _rows(exported, "Coverage")[0] == _rows(small_output, "Coverage")[0]


def test_charts_only_point_at_the_coverage_table(exported):
    charts = _chart_xml(exported)
    assert len(charts) == 6
    last = openpyxl.load_workbook(exported)["Coverage"].max_row
    for xml in charts:
        refs = re.findall(r"<(?:c:)?f>([^<]+)</(?:c:)?f>", xml)
        assert refs
        for ref in refs:
            m = re.fullmatch(r"'?Coverage'?!\$([A-Z])\$(\d+):\$([A-Z])\$(\d+)", ref)
            assert m, ref
            col, top, col2, bottom = m.group(1), int(m.group(2)), m.group(3), int(m.group(4))
            assert col == col2 and col in "BDEF"           # SlotStart, Required, Assigned, Shortage
            assert 2 <= top <= bottom <= last
        assert "Required" in xml and "Assigned" in xml and "Shortage" in xml
        # Title, legend and both axis titles sit outside the plot; in Excel the axis titles
        # covered the plot without this (seen 12.12.2026).
        # The XML may be written with or without the 'c:' prefix, depending on the environment.
        assert len(re.findall(r'<(?:c:)?overlay val="0"\s*/>', xml)) == 4


def test_each_chart_covers_exactly_its_day(exported):
    rows = _rows(exported, "Coverage")[1:]
    first_row_of = {}
    for i, r in enumerate(rows, start=2):
        first_row_of.setdefault(r[0], i)
    starts = sorted(int(re.search(r"\$B\$(\d+):", xml).group(1)) for xml in _chart_xml(exported))
    assert starts == sorted(first_row_of.values())


def test_no_schedule_means_no_charts(solved, tmp_path):
    store, _, infeasible, _ = solved
    path = export_run(store, infeasible.run_id, tmp_path / "none.xlsx")
    wb = openpyxl.load_workbook(path)
    assert wb["Coverage"]._charts == [] and wb["Coverage"].max_row == 1


def test_instructions_explain_the_charts_and_peaks(exported):
    text = " ".join(str(v) for r in _rows(exported, "Instructions") for v in r if v)
    assert "גרף לכל יום" in text and "עודף" in text
    assert "RequiredEmployees" in text and "קודם חוסר ואחר כך עלות" in text
