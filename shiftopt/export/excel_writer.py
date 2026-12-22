"""Write one result version as an .xlsx in the output schema (spec sections 7-9, SCRUM-44).

Rules taken from the spec and checked by tests/test_export.py:
  * four data sheets, Schedule / Coverage / EmployeeSummary / RunSummary, with the
    column names and order of the course sample Output_Small_10.xlsx; Instructions is optional;
  * every metric is computed here and written as a value, never as an Excel formula;
  * a metric that is not available is left empty, not zero;
  * when there is no schedule the result sheets keep their headers only, and RunSummary
    still reports the status and the termination reason;
  * a chart per day on the Coverage sheet, next to the table (SCRUM-136): drawing objects that
    point at the table's cells, so the data sheets, columns and values stay as the spec says.

Coverage and EmployeeSummary come from the independent checker's metrics
(shiftopt.validator.metrics), not from the optimizer, so the exported numbers are the
ones that were verified.
"""
from __future__ import annotations

import datetime as dt
from pathlib import Path

import openpyxl
from openpyxl.chart import BarChart, LineChart, Reference
from openpyxl.styles import Font, PatternFill
from openpyxl.utils import get_column_letter

from shiftopt.domain import InputData, Schedule, minutes_to_time
from shiftopt.validator.metrics import compute_metrics

SCHEMA_VERSION = "1.0"
DATA_SHEETS = ("RunSummary", "Schedule", "Coverage", "EmployeeSummary")

SCHEDULE_COLUMNS = ["Date", "EmployeeID", "ShiftID", "StartTime", "EndTime", "Break1Start", "Break1End",
                    "Break2Start", "Break2End", "PaidHours", "Cost", "IsLocked"]
COVERAGE_COLUMNS = ["Date", "SlotStart", "SlotEnd", "RequiredEmployees", "AssignedEmployees", "Shortage", "Surplus"]
EMPLOYEE_COLUMNS = ["EmployeeID", "ShiftCount", "PaidHours", "TotalCost", "PreferredShiftStart",
                    "PreferredShiftCount", "PreferenceRate", "MinShiftsExempt"]
RUN_SUMMARY_KEYS = ["SchemaVersion", "RunID", "InputFile", "WeekStart", "RunType", "GroupSize", "SolutionStatus",
                    "ApprovalStatus", "ScheduleVersion", "BaseScheduleVersion", "TimeBudgetSeconds",
                    "FirstFeasibleSeconds", "OptimizationSeconds", "TotalCost", "TotalShortageSlots",
                    "ChangedAssignments", "MinPreferenceRate", "CoverageOptimalityProven", "CostOptimalityProven",
                    "StabilityOptimalityProven", "PreferenceOptimalityProven", "TerminationReason",
                    "ValidationPassed"]

# Display formats of the course sample Output_Small_10.xlsx (SCRUM-132); values do not depend on them.
DATE_FMT, TIME_FMT, PCT_FMT, MONEY_FMT = "yyyy-mm-dd", "hh:mm", "0.0%", "#,##0.00"


def _t(minutes: int | None) -> dt.time | None:
    return None if minutes is None else minutes_to_time(minutes)


def _n(x: float | None):
    """Whole numbers as int (8, not 8.0); money keeps its cents."""
    if x is None:
        return None
    return int(x) if float(x).is_integer() else round(x, 2)


def _sheet(wb, title: str, header: list[str]):
    ws = wb.create_sheet(title)
    ws.append(header)
    for c in ws[1]:
        c.font = Font(bold=True)
    ws.freeze_panes = "A2"
    return ws


def _formats(ws, formats: dict[int, str]) -> None:
    """formats: 1-based column -> number format, applied to every data row."""
    for row in ws.iter_rows(min_row=2):
        for col, fmt in formats.items():
            row[col - 1].number_format = fmt


def _widths(ws) -> None:
    for i, col in enumerate(ws.iter_cols(min_row=1, max_row=1), start=1):
        ws.column_dimensions[get_column_letter(i)].width = max(10, len(str(col[0].value)) + 2)


HEBREW_DAYS = {6: "ראשון", 0: "שני", 1: "שלישי", 2: "רביעי", 3: "חמישי", 4: "שישי", 5: "שבת"}  # by weekday()
CHART_ROWS = 18          # rows of sheet height per chart
CHART_COLUMN = "I"       # charts start right of the table (A-G) and one empty column


def _coverage_charts(cov) -> None:
    """One chart per day next to the Coverage table (SCRUM-136, lecturer feedback 12.12.2026).

    Stacked columns: scheduled employees (AssignedEmployees) and, on top, the shortage, so a
    column reaches the requirement wherever staff is missing; a line shows RequiredEmployees.
    A column above the line is a surplus. The charts only point at the table's cells: the four
    data sheets, their columns and values are unchanged, and there are no formulas (spec
    section 7)."""
    rows_of: dict = {}
    for r in range(2, cov.max_row + 1):
        rows_of.setdefault(cov.cell(r, 1).value, []).append(r)
    for i, (day, rows) in enumerate(sorted(rows_of.items())):
        first, last = rows[0], rows[-1]
        cats = Reference(cov, min_col=2, min_row=first, max_row=last)                 # SlotStart
        bars = BarChart()
        bars.type, bars.grouping, bars.overlap = "col", "stacked", 100
        bars.add_data(Reference(cov, min_col=5, min_row=first, max_row=last), titles_from_data=False)   # Assigned
        bars.add_data(Reference(cov, min_col=6, min_row=first, max_row=last), titles_from_data=False)   # Shortage
        bars.series[0].tx = _series_title("משובצים (Assigned)")
        bars.series[1].tx = _series_title("חוסר (Shortage)")
        bars.series[0].graphicalProperties.solidFill = "4472C4"
        bars.series[1].graphicalProperties.solidFill = "C00000"
        line = LineChart()
        line.add_data(Reference(cov, min_col=4, min_row=first, max_row=last), titles_from_data=False)   # Required
        line.series[0].tx = _series_title("נדרשים (Required)")
        line.series[0].graphicalProperties.line.solidFill = "000000"
        line.series[0].graphicalProperties.line.width = 22000
        line.series[0].smooth = False
        bars.set_categories(cats)
        line.set_categories(cats)
        bars += line
        d = day.date() if isinstance(day, dt.datetime) else day
        bars.title = f"יום {HEBREW_DAYS[d.weekday()]} {d:%d.%m.%Y}: נדרשים מול משובצים"
        bars.y_axis.title = "עובדים"
        bars.x_axis.title = "תחילת חצי שעה"
        bars.x_axis.number_format = "hh:mm"
        bars.x_axis.delete = False
        bars.y_axis.delete = False
        bars.y_axis.majorGridlines = None
        bars.roundedCorners = False
        bars.gapWidth = 40                      # wider columns: easier to see them pass the line
        bars.legend.position = "b"
        bars.legend.overlay = False
        bars.title.overlay = False
        # Without this, Excel draws the axis titles over the plot area (seen on 12.12.2026).
        bars.x_axis.title.overlay = False
        bars.y_axis.title.overlay = False
        bars.height, bars.width = 8.5, 24
        cov.add_chart(bars, f"{CHART_COLUMN}{1 + i * CHART_ROWS}")


SHORTAGE_FILL = PatternFill("solid", fgColor="FFC7CE")   # light red: a half-hour with missing employees
SHORTAGE_FONT = Font(color="9C0006")
SURPLUS_FILL = PatternFill("solid", fgColor="C6EFCE")    # light green: more employees than required


def _highlight_coverage(cov) -> None:
    """Colour the Coverage rows a manager looks for first (review of 22.12.2026): every half-hour
    with a shortage in light red, the surplus cell in light green. The fills are written as
    formatting on the cells, computed here from the values: no conditional-formatting rule and no
    formula, so the sheet holds values only (spec section 7)."""
    for row in cov.iter_rows(min_row=2):
        shortage, surplus = row[5].value or 0, row[6].value or 0
        if shortage > 0:
            for c in row:
                c.fill = SHORTAGE_FILL
            row[5].font = SHORTAGE_FONT
        if surplus > 0:
            row[6].fill = SURPLUS_FILL


def _filters(ws) -> None:
    """A filter button on every column header, to show one employee, one day or only the short
    half-hours. Formatting only: the data and the column order stay as the spec gives them."""
    ws.auto_filter.ref = f"A1:{get_column_letter(ws.max_column)}{max(ws.max_row, 1)}"


FORMULA_START = ("=", "+", "-", "@", "\t", "\r")


def _no_formula_text(ws) -> None:
    """Formula injection (SCRUM-137): text from the input such as an ID "=HYPERLINK(...)" would
    become a live formula when the file is opened. Such text is written as a string, exactly as
    it is; the export holds values only (spec section 7)."""
    for row in ws.iter_rows():
        for c in row:
            if isinstance(c.value, str) and c.value.startswith(FORMULA_START):
                c.data_type = "s"


def _series_title(text: str):
    from openpyxl.chart.series import SeriesLabel
    return SeriesLabel(v=text)


def summary_metrics(data: InputData, schedule: Schedule | None, group_size: int) -> dict:
    """The RunSummary values that come from the schedule itself (empty when there is none)."""
    if schedule is None:
        return {"TotalCost": None, "TotalShortageSlots": None, "MinPreferenceRate": None}
    m = compute_metrics(data, schedule, group_size=group_size)
    return {"TotalCost": _n(m.total_cost), "TotalShortageSlots": m.total_shortage_slots,
            "MinPreferenceRate": m.min_preference_rate}


def write_workbook(path: str | Path, data: InputData, schedule: Schedule | None, *, summary: dict,
                   group_size: int, instructions: list[tuple[str, str]] | None = None) -> Path:
    """Write the workbook. `summary` holds RunSummary values by key; missing keys stay empty,
    except the ones computed from the schedule here (TotalCost, TotalShortageSlots, MinPreferenceRate)."""
    path = Path(path)
    wb = openpyxl.Workbook()
    wb.remove(wb.active)

    values = {"SchemaVersion": SCHEMA_VERSION, "InputFile": data.source_file or None, "WeekStart": data.week_start,
              "GroupSize": group_size}
    values.update(summary)
    values.update(summary_metrics(data, schedule, group_size))
    ws = _sheet(wb, "RunSummary", ["Metric", "Value"])
    for key in RUN_SUMMARY_KEYS:
        ws.append([key, values.get(key)])
        v = ws.cell(ws.max_row, 2)
        if isinstance(v.value, dt.date):
            v.number_format = DATE_FMT
        elif key == "MinPreferenceRate":
            v.number_format = PCT_FMT
    ws.column_dimensions["A"].width = 28
    ws.column_dimensions["B"].width = 24

    sched = _sheet(wb, "Schedule", SCHEDULE_COLUMNS)
    cov = _sheet(wb, "Coverage", COVERAGE_COLUMNS)
    emp = _sheet(wb, "EmployeeSummary", EMPLOYEE_COLUMNS)

    if schedule is not None:
        # One row per shift, no row for a day off; ordered like the sample (employee, then date).
        for a in sorted(schedule.assignments, key=lambda a: (a.employee_id, a.date)):
            b = list(a.breaks) + [None, None]
            sched.append([a.date, a.employee_id, a.shift_id, _t(a.start), _t(a.end),
                          _t(b[0] and b[0].start), _t(b[0] and b[0].end),
                          _t(b[1] and b[1].start), _t(b[1] and b[1].end),
                          _n(a.paid_hours), _n(a.cost), bool(a.is_locked)])
        m = compute_metrics(data, schedule, group_size=group_size)
        for r in m.coverage:
            cov.append([r.date, _t(r.slot_start), _t(r.slot_end), r.required, r.assigned, r.shortage, r.surplus])
        for e in m.employees:
            emp.append([e.employee_id, e.shift_count, _n(e.paid_hours), _n(e.total_cost), _t(e.preferred_start),
                        e.preferred_count, e.preference_rate, bool(e.min_shifts_exempt)])

    if schedule is not None:
        _coverage_charts(cov)
        _highlight_coverage(cov)
    for w in (sched, cov, emp):
        _filters(w)
    for w in wb.worksheets:
        _no_formula_text(w)

    _formats(sched, {1: DATE_FMT, **{c: TIME_FMT for c in range(4, 10)}, 11: MONEY_FMT})
    _formats(cov, {1: DATE_FMT, 2: TIME_FMT, 3: TIME_FMT})
    _formats(emp, {4: MONEY_FMT, 5: TIME_FMT, 7: PCT_FMT})
    for w in (sched, cov, emp):
        _widths(w)

    if instructions:
        ins = _sheet(wb, "Instructions", ["Topic", "Explanation"])
        for row in instructions:
            ins.append(list(row))
        ins.column_dimensions["A"].width = 16
        ins.column_dimensions["B"].width = 100
        ins.sheet_view.rightToLeft = True

    path.parent.mkdir(parents=True, exist_ok=True)
    wb.save(path)
    return path
