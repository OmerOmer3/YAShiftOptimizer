"""SCRUM-137: malicious and malformed input files (docs/security.md, section 5).

Fail closed: whatever a file holds, the import ends in OK or INVALID_INPUT with sheet, row,
column and a reason (spec section 6), never in an exception, and a refused file never replaces
the active input. Checks run in layers: the package before parsing (size, zip bomb, macros),
then each sheet (row limit), then each cell (types, text length, control characters, number
range). The export writes input text that Excel would run as plain text.
"""
from __future__ import annotations

import datetime as dt
import random
import zipfile

import openpyxl
import pytest

from shiftopt.db import Store
from shiftopt.export.service import export_run
from shiftopt.ingest import import_workbook, read_input
from shiftopt.ingest.excel_reader import MAX_NUMBER, MAX_ROWS, MAX_TEXT, _as_number
from shiftopt.service import run_initial


def codes(path):
    res = read_input(path)
    assert res.status in ("OK", "INVALID_INPUT")
    return {e.code for e in res.errors}


def edited(small_input, tmp_path, fn, name="x.xlsx"):
    wb = openpyxl.load_workbook(small_input)
    fn(wb)
    path = tmp_path / name
    wb.save(path)
    return path


def repacked(small_input, tmp_path, add=None, name="z.xlsx"):
    path = tmp_path / name
    with zipfile.ZipFile(small_input) as zin, zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as zout:
        for it in zin.infolist():
            zout.writestr(it, zin.read(it.filename))
        for k, v in (add or {}).items():
            zout.writestr(k, v)
    return path


# ------------------------------------------------------------ the package, before parsing
def test_not_an_xlsx(tmp_path):
    (tmp_path / "a.xlsx").write_text("hello")
    (tmp_path / "b.xlsx").write_bytes(b"")
    assert codes(tmp_path / "a.xlsx") == codes(tmp_path / "b.xlsx") == {"UNREADABLE"}


def test_zip_that_is_not_a_workbook(tmp_path):
    with zipfile.ZipFile(tmp_path / "z.xlsx", "w") as z:
        z.writestr("a.txt", "x")
    assert codes(tmp_path / "z.xlsx") == {"UNREADABLE"}


def test_zip_bomb_is_refused_before_parsing(small_input, tmp_path):
    bomb = repacked(small_input, tmp_path, {"xl/media/bomb.xml": b"A" * (30 * 2**20)})
    assert bomb.stat().st_size < 2**20                       # a small file ...
    assert codes(bomb) == {"TOO_LARGE"}                      # ... that unpacks to 30 MB


def test_highly_compressed_part_is_refused(small_input, tmp_path):
    part = repacked(small_input, tmp_path, {"xl/media/p.xml": b"A" * (3 * 2**20)})
    assert codes(part) == {"TOO_LARGE"}                      # 3 MB packed into a few KB: ratio far above 100


def test_huge_file_is_refused(tmp_path, small_input, monkeypatch):
    monkeypatch.setattr("shiftopt.ingest.excel_reader.MAX_FILE_BYTES", 1000)
    assert codes(small_input) == {"TOO_LARGE"}


def test_workbook_with_macros_is_refused(small_input, tmp_path):
    vba = repacked(small_input, tmp_path, {"xl/vbaProject.bin": b"\xd0\xcf\x11\xe0" + b"0" * 64})
    assert codes(vba) == {"MACROS"}


# ------------------------------------------------------------ sheets and cells
def test_too_many_rows(small_input, tmp_path):
    def rows(wb):
        for i in range(MAX_ROWS + 1):
            wb["Employees"].append([f"X{i}", f"n{i}"])
    assert "TOO_LARGE" in codes(edited(small_input, tmp_path, rows))


def test_text_longer_than_the_limit(small_input, tmp_path):
    path = edited(small_input, tmp_path, lambda wb: wb["Employees"].__setitem__("B2", "a" * (MAX_TEXT + 1)))
    assert codes(path) == {"TOO_LONG"}
    ok = edited(small_input, tmp_path, lambda wb: wb["Employees"].__setitem__("B2", "א" * MAX_TEXT), "ok.xlsx")
    assert codes(ok) == set()                                # exactly at the limit, in Hebrew: accepted


def test_bidi_override_in_a_name_is_refused(small_input, tmp_path):
    """'Trojan Source': U+202E makes text display reversed, so a name could pass for another."""
    path = edited(small_input, tmp_path, lambda wb: wb["Employees"].__setitem__("B2", "abc‮dcba"))
    assert codes(path) == {"CONTROL_CHARACTER"}


def test_hebrew_name_with_ordinary_marks_is_accepted(small_input, tmp_path):
    path = edited(small_input, tmp_path, lambda wb: wb["Employees"].__setitem__("B2", "נועה כהן-לוי (ג'וני)"))
    assert codes(path) == set()


@pytest.mark.parametrize("sheet,cell,value", [("Demand", "C2", 10**15), ("Shifts", "E2", 1e300),
                                               ("Shifts", "E2", MAX_NUMBER + 1)])
def test_numbers_outside_the_range(small_input, tmp_path, sheet, cell, value):
    path = edited(small_input, tmp_path, lambda wb: wb[sheet].__setitem__(cell, value))
    assert "OUT_OF_RANGE" in codes(path)


def test_infinite_and_nan_numbers_are_refused():
    for v in (float("inf"), float("-inf"), float("nan")):
        with pytest.raises(Exception):
            _as_number(v)


def test_padded_id_is_the_same_id(small_input, tmp_path):
    path = edited(small_input, tmp_path, lambda wb: wb["Employees"].__setitem__("A3", " E001 "))
    assert "DUPLICATE_ID" in codes(path)


def test_date_with_a_time_and_number_as_text(small_input, tmp_path):
    def bad(wb):
        wb["Demand"]["A2"] = dt.datetime(2026, 11, 1, 9, 30)
        wb["Demand"]["C3"] = "5"
        wb["Employees"]["A2"] = 1001
    assert {"WRONG_TYPE"} <= codes(edited(small_input, tmp_path, bad))


# ------------------------------------------------------------ fail closed, and the store
def test_refused_file_never_replaces_the_active_input(tmp_path, small_input):
    store = Store(str(tmp_path / "db.sqlite"))
    good = import_workbook(store, small_input).input_version
    bomb = repacked(small_input, tmp_path, {"xl/media/bomb.xml": b"A" * (30 * 2**20)})
    assert import_workbook(store, bomb).status == "INVALID_INPUT"
    assert store.active_input_version() == good


def test_unexpected_failure_while_reading_is_invalid_input(small_input, monkeypatch):
    def boom(path):
        raise RecursionError("crafted part")
    monkeypatch.setattr("shiftopt.ingest.excel_reader._read_checked", boom)
    res = read_input(small_input)
    assert res.status == "INVALID_INPUT" and res.errors[0].code == "UNREADABLE"


# ------------------------------------------------------------ formula injection in the export
def test_input_text_that_looks_like_a_formula_is_exported_as_text(small_input, tmp_path):
    def inject(wb):
        for ref, v in (("A2", "=HYPERLINK(\"http://x\",\"x\")"), ("A3", "+1+1"), ("A4", "@SUM(1)"), ("A5", "-2+3")):
            c = wb["Shifts"][ref]
            c.value, c.data_type = v, "s"                    # text in the file, not a formula
    path = edited(small_input, tmp_path, inject)
    store = Store(str(tmp_path / "db.sqlite"))
    assert import_workbook(store, path).status == "OK"         # IDs are text; the spec allows any text
    run = run_initial(store, 10, workers=2, seed=0).run
    out = openpyxl.load_workbook(export_run(store, run.run_id, tmp_path / "out.xlsx"))
    cells = [c for ws in out for row in ws.iter_rows() for c in row]
    assert not [c.coordinate for c in cells if c.data_type == "f"]
    ids = {c.value for c in cells if isinstance(c.value, str)}
    used = {a.shift_id for a in store.load_schedule(run.schedule_version).assignments}
    injected = {"=HYPERLINK(\"http://x\",\"x\")", "+1+1", "@SUM(1)", "-2+3"} & used
    assert injected and injected <= ids                       # the used ones are exported, exactly, as text


# ------------------------------------------------------------ fuzz tests
VALUES = [None, "", " ", "x", "E001", "שלום", 0, -1, 1.5, 10**9, 1e300, True, dt.date(2026, 11, 1),
          dt.datetime(2026, 11, 1, 7, 15), dt.time(8, 15), "=1+1", "a" * 500, "‮", "-"]


@pytest.mark.parametrize("seed", range(40))
def test_fuzz_cells(small_input, tmp_path, seed):
    """Random cells of the sample get random values: the import ends in OK or INVALID_INPUT."""
    rng = random.Random(seed)
    wb = openpyxl.load_workbook(small_input)
    for _ in range(rng.randint(1, 6)):
        ws = wb[rng.choice(["Settings", "Employees", "Demand", "Shifts", "BreakRules"])]
        cell = ws.cell(rng.randint(1, ws.max_row + 1), rng.randint(1, ws.max_column + 1))
        cell.value = rng.choice(VALUES)
    if rng.random() < 0.2:
        del wb[rng.choice(["Employees", "Demand", "Shifts"])]
    path = tmp_path / "f.xlsx"
    wb.save(path)
    res = read_input(path)                                    # never raises
    assert res.status in ("OK", "INVALID_INPUT")
    assert all(e.sheet and e.message for e in res.errors)


@pytest.mark.parametrize("seed", range(40))
def test_fuzz_bytes(small_input, tmp_path, seed):
    """Random bytes of the file are changed: the import ends in OK or INVALID_INPUT."""
    rng = random.Random(seed)
    data = bytearray(small_input.read_bytes())
    for _ in range(rng.randint(1, 20)):
        data[rng.randrange(len(data))] = rng.randrange(256)
    path = tmp_path / "b.xlsx"
    path.write_bytes(bytes(data))
    assert read_input(path).status in ("OK", "INVALID_INPUT")
