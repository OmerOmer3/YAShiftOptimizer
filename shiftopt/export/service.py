"""Export a stored run or schedule version (SCRUM-44). Used by the CLI and the MCP tool.

Export time is not part of the measured optimization time (spec section 9).
"""
from __future__ import annotations

import re
from pathlib import Path

from shiftopt.db import Store
from shiftopt.domain import Schedule
from shiftopt.export.excel_writer import write_workbook

_REF = re.compile(r"^(RUN|SV)-\d+$")


class ExportError(Exception):
    """The run or schedule version to export does not exist."""


def changed_assignments(base: Schedule, new: Schedule) -> int:
    """Changed (employee, date) pairs between the base version and the new one (spec section 3):
    added, removed, or moved to another shift template. Break-only moves are not counted."""
    from shiftopt.service.compare import diff_schedules
    return diff_schedules(base, new).changed_assignments


def _instructions(run, has_schedule: bool, buffers: list[str] | None = None) -> list[tuple[str, str]]:
    rows = [("תוכן", f"ריצה {run.run_id}" + (f", גרסת שיבוץ {run.schedule_version}" if run.schedule_version else "")
             + ". זהו צילום מצב: כל הערכים חושבו בשרת ואין בקובץ נוסחאות.")]
    if has_schedule:
        rows.append(("בדיקה", "Coverage ו-EmployeeSummary חושבו מחדש על ידי הבודק העצמאי מתוך השיבוץ עצמו."))
        rows.append(("הפסקות", "התחלה כלולה וסיום אינו כלול. עובד בהפסקה אינו נספר בכיסוי."))
        rows.append(("גרפים", "בגיליון Coverage, ליד הטבלה, יש גרף לכל יום: עמודה כחולה היא העובדים המשובצים בכל "
                     "חצי שעה (אחרי הפחתת ההפסקות), עמודה אדומה מעליה היא החוסר, והקו השחור הוא הדרישה. "
                     "עמודה שעולה מעל הקו היא עודף. הגרפים מציגים את ערכי הטבלה בלבד."))
        rows.append(("צבעים וסינון", "בגיליון Coverage שורה אדומה היא חצי שעה עם חוסר, ותא ירוק הוא עודף. בראש "
                     "כל עמודה בגיליונות הנתונים יש כפתור סינון, למשל להצגת עובד אחד, יום אחד או רק שורות החוסר. "
                     "הצבעים והסינון הם עיצוב בלבד; הערכים לא השתנו."))
        rows.append(("שעות שיא", "כדי להבטיח כוח אדם בשעה רגישה (למשל בזמן קמפיין או משחק), מבקשים בצ'אט "
                     "תוספת כוח אדם לאותן שעות (add_staffing_buffer), או מעלים את RequiredEmployees בקובץ ומייבאים "
                     "שוב. סדר המטרות של המערכת נשאר: קודם חוסר ואחר כך עלות."))
    else:
        rows.append(("אין שיבוץ", f"מצב {run.status}. גיליונות התוצאה מכילים כותרות בלבד. סיבה: {run.termination_reason}"))
    if buffers:
        rows.append(("תוספת כוח אדם", "הדרישה בגרסת קלט זו שונתה מהקובץ המקורי (תמיכה בהחלטות), ולכן "
                     "RequiredEmployees בגיליון Coverage כולל את התוספת: " + "; ".join(buffers)))
    rows.append(("ערכים ריקים", "מדד שאינו זמין או אינו רלוונטי (למשל מדדי העדפה בצוות זוגי) נשאר ריק ולא אפס."))
    rows.append(("זמני ריצה", "OptimizationSeconds כולל בניית מודל, פתרון ובדיקה עצמאית; לא כולל ייבוא וייצוא."))
    return rows


def resolve_run(store: Store, ref: str):
    """The run `ref` (RUN-0001), or the run that produced schedule version `ref` (SV-0001)."""
    ref = ref.strip().upper()
    if not _REF.match(ref):
        raise ExportError(f"'{ref}' is not a run ID (RUN-0001) or a schedule version (SV-0001)")
    if ref.startswith("SV-"):
        info = store.schedule_version_info(ref)
        if info is None:
            raise ExportError(f"schedule version {ref} not found")
        ref = info["run_id"]
    run = store.get_run(ref)
    if run is None:
        raise ExportError(f"run {ref} not found")
    return run


def export_run(store: Store, ref: str, path: str | Path) -> Path:
    """Export the run `ref` (RUN-0001) or the run that produced schedule version `ref` (SV-0001)."""
    run = resolve_run(store, ref)

    data = store.load_input(run.input_version)
    schedule = store.load_schedule(run.schedule_version) if run.schedule_version else None
    changed = None
    if schedule is not None:
        base = store.load_schedule(run.base_schedule_version) if run.base_schedule_version else None
        changed = 0 if base is None else changed_assignments(base, schedule)

    summary = {
        "RunID": run.run_id, "RunType": run.run_type, "GroupSize": run.group_size,
        "SolutionStatus": run.status, "ApprovalStatus": run.approval_status,
        "ScheduleVersion": run.schedule_version, "BaseScheduleVersion": run.base_schedule_version,
        "TimeBudgetSeconds": run.time_budget_seconds,
        "FirstFeasibleSeconds": None if run.first_feasible_seconds is None else round(run.first_feasible_seconds, 3),
        "OptimizationSeconds": round(run.optimization_seconds, 3),
        "ChangedAssignments": changed,
        "CoverageOptimalityProven": run.coverage_proven, "CostOptimalityProven": run.cost_proven,
        # Stability is an objective of repair runs only, preference of triples only (spec section 8).
        "StabilityOptimalityProven": run.stability_proven if run.run_type == "REPAIR" else None,
        "PreferenceOptimalityProven": None,
        "TerminationReason": run.termination_reason, "ValidationPassed": run.validation_passed,
    }
    return write_workbook(path, data, schedule, summary=summary, group_size=run.group_size,
                          instructions=_instructions(run, schedule is not None,
                                                     [v["note"] for v in reversed(store.input_lineage(run.input_version))
                                                      if v["note"]]))
