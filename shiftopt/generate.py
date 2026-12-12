"""Generator of valid input workbooks unlike the course samples (SCRUM-139; spec sections 5-6, 9).

    shiftopt generate-input --seed 7 --out week.xlsx [--employees 30] [--days 5]

The evaluation uses a new input file in the same schema, up to 50 employees, with activity
hours and templates set by the data (spec section 9). This writes files that vary everything
the spec allows, so the system can be tested on more than the course samples:

* 1-50 employees, Hebrew or English names, 0-2 unavailable days (distinct, 1-6), and sometimes
  a preferred start (which a pair ignores, spec section 5);
* 3-6 activity days out of Sunday-Friday (three days make four shifts impossible, so a valid
  file that is INFEASIBLE, not INVALID_INPUT; spec section 6). With four or more, unavailable
  days leave every employee four available activity days, so most files have a solution, like
  the evaluation file;
* different activity hours per day, sometimes a missing hour inside the day, and zero demand;
* templates of 4, 6 and 8 hours starting on whole or half hours, each inside the hours of its
  day with no gap and not past midnight, with costs of up to two decimals;
* the three fixed BreakRules rows and the Instructions sheet.

Every rule of spec sections 5-6 is kept, so every file must import as OK.
"""
from __future__ import annotations

import argparse
import datetime as dt
import random
from pathlib import Path

import openpyxl

WEEK_START = dt.date(2027, 1, 3)          # a Sunday, unlike the samples' week
BREAK_RULES = [(4, 1, 30, 60, 60, 60), (6, 2, 30, 60, 60, 60), (8, 2, 30, 60, 60, 60)]
HEBREW_NAMES = ["נועה", "איתי", "מאיה", "יונתן", "שירה", "אורי", "תמר", "דניאל", "רוני", "עדי"]
ENGLISH_NAMES = ["Alex", "Dana", "Sam", "Lior", "Maya", "Noam", "Yael", "Omer", "Gal", "Tal"]


def _day_hours(rng: random.Random) -> list[int]:
    """Whole hours with a Demand row for one day; sometimes one missing hour inside the day."""
    first = rng.randint(6, 10)
    last = min(rng.randint(first + 8, first + 14), 24)       # the last hour starts at last-1, before midnight
    hours = list(range(first, last))
    if len(hours) > 10 and rng.random() < 0.3:
        hours.remove(rng.choice(hours[5:-5]))                 # a missing hour, not a zero
    return hours


def _segments(hours: list[int]) -> list[tuple[int, int]]:
    """Runs of consecutive hours, as (first, end) in whole hours."""
    out, start = [], hours[0]
    for a, b in zip(hours, hours[1:]):
        if b != a + 1:
            out.append((start, a + 1))
            start = b
    out.append((start, hours[-1] + 1))
    return out


def generate(seed: int, *, employees: int | None = None, days: int | None = None) -> openpyxl.Workbook:
    rng = random.Random(seed)
    n = employees if employees is not None else rng.randint(5, 50)
    k = days if days is not None else rng.choice([3, 4, 5, 5, 6, 6, 6])
    active = sorted(rng.sample(range(1, 7), k))

    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Settings"
    ws.append(["SchemaVersion", "WeekStart"])
    ws.append(["1.0", WEEK_START])
    ws["B2"].number_format = "yyyy-mm-dd"

    ws = wb.create_sheet("Employees")
    ws.append(["EmployeeID", "EmployeeName", "UnavailableDay1", "UnavailableDay2", "PreferredShiftStart"])
    for i in range(1, n + 1):
        name = f"{rng.choice(HEBREW_NAMES + ENGLISH_NAMES)} {i:02d}"
        # Unavailable days leave at least four available activity days when there are four or
        # more, so that the week is feasible unless the activity days themselves are too few.
        blocked = rng.sample(range(1, 7), rng.choice([0, 0, 1, 1, 2]))
        while k >= 4 and sum(1 for d in active if d not in blocked) < 4:
            blocked.pop()
        pref = dt.time(rng.choice(range(7, 14)), rng.choice([0, 30])) if rng.random() < 0.3 else None
        ws.append([f"E{i:03d}", name, *(blocked + [None, None])[:2], pref])
        ws.cell(ws.max_row, 5).number_format = "hh:mm"

    ws = wb.create_sheet("Demand")
    ws.append(["Date", "HourStart", "RequiredEmployees"])
    hours_of: dict[int, list[int]] = {}
    peak = max(1, n // 6)
    for day in active:
        hours = hours_of[day] = _day_hours(rng)
        for hr in hours:
            req = 0 if rng.random() < 0.08 else rng.randint(1, peak)
            ws.append([WEEK_START + dt.timedelta(days=day - 1), dt.time(hr, 0), req])
            ws.cell(ws.max_row, 1).number_format = "yyyy-mm-dd"
            ws.cell(ws.max_row, 2).number_format = "hh:mm"

    ws = wb.create_sheet("Shifts")
    ws.append(["ShiftID", "DayOfWeek", "StartTime", "DurationHours", "Cost"])
    for day in active:
        made = set()
        while not made:                                       # every activity day gets a template
            for _ in range(rng.randint(3, 8)):
                seg_first, seg_end = rng.choice(_segments(hours_of[day]))
                fits = [d for d in (4, 6, 8) if seg_end - seg_first >= d]
                if not fits:
                    continue
                dur = rng.choice(fits)
                starts = [m for m in range(seg_first * 60, (seg_end - dur) * 60 + 1, 30)]  # whole or half hours
                start = rng.choice(starts)
                if (start, dur) in made:
                    continue
                made.add((start, dur))
                cost = round(dur * rng.uniform(40, 60), rng.choice([0, 1, 2]))
                sid = f"G{day}_{start // 60:02d}{start % 60:02d}_{dur}"
                ws.append([sid, day, dt.time(start // 60, start % 60), dur, cost])
                ws.cell(ws.max_row, 3).number_format = "hh:mm"
                ws.cell(ws.max_row, 5).number_format = "#,##0.00"

    ws = wb.create_sheet("BreakRules")
    ws.append(["DurationHours", "BreakCount", "BreakMinutes", "MinStartGapMinutes", "MinEndGapMinutes",
                "MinBetweenBreaksMinutes"])
    for row in BREAK_RULES:
        ws.append(list(row))

    ws = wb.create_sheet("Instructions")
    ws.append(["Topic", "Explanation"])
    ws.append(["מקור", f"קובץ שנוצר אוטומטית לבדיקה (seed {seed}): {n} עובדים, {k} ימי פעילות. כל הנתונים בדויים."])
    return wb


def build_parser(p: argparse.ArgumentParser | None = None) -> argparse.ArgumentParser:
    p = p or argparse.ArgumentParser(prog="shiftopt generate-input", description=__doc__.splitlines()[0])
    p.add_argument("--seed", type=int, required=True, help="the same seed always writes the same file")
    p.add_argument("--out", required=True, help="the .xlsx file to write")
    p.add_argument("--employees", type=int, help="1-50 (default: drawn from the seed)")
    p.add_argument("--days", type=int, help="activity days, 1-6 (default: drawn from the seed)")
    return p


def main_from_args(a) -> int:
    if a.employees is not None and not 1 <= a.employees <= 50:
        print("ERROR  --employees must be 1-50 (spec section 9: up to 50 employees).")
        return 2
    if a.days is not None and not 1 <= a.days <= 6:
        print("ERROR  --days must be 1-6.")
        return 2
    out = Path(a.out)
    generate(a.seed, employees=a.employees, days=a.days).save(out)
    print(f"Wrote {out}")
    return 0
