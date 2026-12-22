"""Staffing buffer: plan more employees than the file asks for in chosen hours (decision support).

Lecturer feedback (22.12.2026): "I know there is a basketball game on Tuesday evening and some
employees will not show up, so I thicken that shift in advance." The manager raises (or lowers)
RequiredEmployees for some hours of one day from the chat, sees what it costs, and decides.

How it fits the spec:

  * Demand comes from the input workbook (spec section 5) and every version of it is stored
    (section 4: "saving an input version"). A buffer never edits the manager's file or the
    stored version: it makes a NEW input version derived from the active one, with the same
    employees, templates and break rules and only the chosen demand changed, and records which
    version it came from and why (input_versions.derived_from_id and note). Re-importing the
    file returns to the file's numbers.
  * Only hours already listed in Demand can change. An hour that is not listed is forbidden for
    work (section 1), and a buffer must not open it; the import's checks (templates inside the
    active hours) therefore still hold. RequiredEmployees stays a whole number >= 0 (section 5).
  * The optimization is unchanged: shortage is measured against the requirement the schedule is
    planned for, so a buffered hour that is not met shows as shortage, and cost comes second
    (section 2). The output schema is unchanged; Coverage shows the buffered requirement and the
    Instructions sheet says which hours were buffered (section 7).
  * Nothing becomes active without approval (section 4). Before the week has a schedule, the
    manager creates one for the new version. If a schedule is already active, repair_schedule
    re-plans only future shifts, keeping started, completed and locked shifts and the absences
    (section 3), and the comparison shows shortage and cost before and after.
"""
from __future__ import annotations

import datetime as dt
import unicodedata
from dataclasses import dataclass, field, replace

from shiftopt.db import Store
from shiftopt.db.store import StaleState
from shiftopt.domain import DemandHour, fmt_minutes

MAX_EXTRA = 50          # at most this many employees added or removed per hour (the scope is up to 50 employees)
MAX_REASON = 100        # characters of the manager's reason that are kept
_BIDI = set("\u202a\u202b\u202c\u202d\u202e\u2066\u2067\u2068\u2069")


class BufferRefused(Exception):
    def __init__(self, code: str, message: str, details: list[str] | None = None):
        super().__init__(message)
        self.code, self.message, self.details = code, message, details or []

    def __str__(self) -> str:
        return f"{self.code}: {self.message}"


@dataclass
class HourChange:
    date: dt.date
    hour_start: int
    before: int
    after: int


@dataclass
class BufferOutcome:
    input_version: str                 # the new, now active, input version
    derived_from: str
    date: dt.date
    changes: list[HourChange] = field(default_factory=list)
    note: str = ""
    active_schedule_version: str | None = None
    next_step: str = ""


def clean_reason(text: str | None) -> str:
    """The manager's reason, kept as plain data: trimmed, short, no control or direction-override
    characters (as for text in the input file, SCRUM-138)."""
    if not text:
        return ""
    t = " ".join(text.split())
    t = "".join(ch for ch in t if unicodedata.category(ch) != "Cc" and ch not in _BIDI)
    return t[:MAX_REASON]


def add_staffing_buffer(store: Store, date: dt.date, from_hour: int, to_hour: int, extra: int,
                        reason: str | None = None) -> BufferOutcome:
    """Add `extra` employees (negative: fewer) to RequiredEmployees of every hour in
    [from_hour, to_hour) on `date`, as a new input version that becomes active."""
    active = store.active_input_version()
    data = store.load_input(active) if active else None
    if data is None:
        raise BufferRefused("NO_ACTIVE_INPUT", "No input has been imported yet; import the week's file first.")
    if date not in data.week_dates:
        raise BufferRefused("INVALID_PARAMETER", f"{date.isoformat()} is not a day of the planning week "
                                                 f"({data.week_dates[0].isoformat()} to {data.week_dates[-1].isoformat()}).")
    if not (0 <= from_hour < to_hour <= 24):
        raise BufferRefused("INVALID_PARAMETER", f"The hours must satisfy 0 <= from < to <= 24 (whole hours, "
                                                 f"the end not included); got {from_hour}-{to_hour}.")
    if extra == 0 or abs(extra) > MAX_EXTRA:
        raise BufferRefused("INVALID_PARAMETER", f"extra must be a whole number of employees between -{MAX_EXTRA} "
                                                 f"and {MAX_EXTRA}, not 0; got {extra}.")

    hours = [h * 60 for h in range(from_hour, to_hour)]
    missing = [fmt_minutes(m) for m in hours if (date, m) not in data.demand]
    if missing:
        listed = sorted(m for (d, m) in data.demand if d == date)
        span = f"{fmt_minutes(listed[0])}-{fmt_minutes(listed[-1] + 60)}" if listed else "none"
        raise BufferRefused("INVALID_PARAMETER",
                            f"{', '.join(missing)} on {date.isoformat()} is not an active hour (not in Demand), and "
                            "an hour that is not in Demand is forbidden for work (spec section 1); a buffer only "
                            f"changes listed hours. Active hours that day: {span}.", missing)
    changes = [HourChange(date, m, data.demand[(date, m)].required, data.demand[(date, m)].required + extra)
               for m in hours]
    negative = [f"{fmt_minutes(c.hour_start)}: {c.before} {extra:+d}" for c in changes if c.after < 0]
    if negative:
        raise BufferRefused("INVALID_PARAMETER", "RequiredEmployees cannot go below zero (spec section 5).", negative)

    why = clean_reason(reason)
    note = (f"{'+' if extra > 0 else ''}{extra} employee(s) on {date.isoformat()} "
            f"{fmt_minutes(hours[0])}-{fmt_minutes(hours[-1] + 60)}" + (f" ({why})" if why else ""))
    demand = dict(data.demand)
    for c in changes:
        demand[(date, c.hour_start)] = DemandHour(date, c.hour_start, c.after)
    new_data = replace(data, demand=demand)
    try:
        version = store.save_input_version(new_data, derived_from=active, note=note, expected_active=active)
    except StaleState as e:
        raise BufferRefused("CONFLICT", "Another input became active meanwhile; nothing was changed. Try again.") from e

    sched = store.active_schedule_version()
    same_week = sched is not None and \
        store.input_version_info(store.schedule_version_info(sched)["input_version"])["week_start"] == data.week_start
    if same_week:
        step = (f"The active schedule {sched} was planned for the previous requirement and has not changed. To "
                "plan for the new one, call repair_schedule: it re-plans only future shifts and keeps started, "
                "completed and locked shifts; then compare_draft shows the shortage and cost before and after.")
    else:
        step = ("Create a schedule for this input version (create_schedule); drafts made before the buffer were "
                "planned for the previous requirement and can no longer be approved.")
    return BufferOutcome(input_version=version, derived_from=active, date=date, changes=changes, note=note,
                         active_schedule_version=sched if same_week else None, next_step=step)
