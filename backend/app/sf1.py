import re
from collections.abc import Iterable
from datetime import date, datetime
from struct import error as StructError

import xlrd
from fastapi import HTTPException, UploadFile
from openpyxl.utils import get_column_letter
from xlrd.compdoc import CompDocError
from xlrd.xldate import XLDateError

from .academic_year import parse_year_name
from .ecr import EcrClass
from .spreadsheets import MAX_DATA_ROWS, SheetRow, SpreadsheetValidation, read_workbook_bytes

CLASS_ROW = 4
HEADER_ROW = 5
FIRST_LEARNER_ROW = 7
LEARNER_COLUMNS = ((1, "lrn", "lrn"), (3, "full_name", "name"), (8, "birth_date", "birth date"))
SECTION_COLUMN = 39
INVALID_CELL = object()


def _text(value: object) -> str:
    return " ".join(value.split()).casefold() if isinstance(value, str) else ""


def is_sf1(title: object) -> bool:
    return re.fullmatch(r"school form 1 \(sf ?1\) school register(?: .*|$)", _text(title)) is not None


def _xls_value(cell, datemode: int) -> object:
    if cell.ctype == xlrd.XL_CELL_ERROR:
        return INVALID_CELL
    if cell.ctype == xlrd.XL_CELL_DATE:
        try:
            return xlrd.xldate_as_datetime(cell.value, datemode)
        except (ValueError, OverflowError, XLDateError):
            return INVALID_CELL
    return cell.value


def read_sf1_xls(upload: UploadFile, school_year: str, target: EcrClass | None):
    data = read_workbook_bytes(upload)
    if data.startswith(b"PK"):
        raise HTTPException(422, "Use the .xlsx extension for an XLSX workbook.")
    try:
        with xlrd.open_workbook(file_contents=data, on_demand=True) as workbook:
            if not workbook.nsheets:
                raise HTTPException(422, "The workbook must contain a worksheet.")
            sheet = workbook.sheet_by_index(0)
            rows = (
                tuple(_xls_value(cell, workbook.datemode) for cell in sheet.row_slice(index, end_colx=SECTION_COLUMN))
                for index in range(min(sheet.nrows, FIRST_LEARNER_ROW + MAX_DATA_ROWS))
            )
            return read_sf1(sheet.name, rows, school_year, target)
    except (xlrd.XLRDError, CompDocError, StructError, AssertionError, IndexError, ValueError) as exc:
        raise HTTPException(422, "The file could not be read as an XLS workbook.") from exc


def read_sf1_xlsx(sheet, school_year: str, target: EcrClass | None):
    sheet.reset_dimensions()
    rows = (
        tuple(INVALID_CELL if cell.data_type in {"f", "e"} else cell.value for cell in row)
        for row in sheet.iter_rows(max_col=SECTION_COLUMN)
    )
    return read_sf1(sheet.title, rows, school_year, target)


def _birth_date(value: object) -> date:
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    if isinstance(value, str):
        value = value.strip()
        if re.fullmatch(r"\d{1,2}([/-])\d{1,2}\1\d{4}", value):
            return datetime.strptime(value.replace("-", "/"), "%m/%d/%Y").date()
        return date.fromisoformat(value)
    raise ValueError("Invalid SF1 birth date")


def read_sf1(
    sheet: str, rows: Iterable[tuple], school_year: str, target: EcrClass | None,
) -> tuple[EcrClass, SheetRow, list[SheetRow]]:
    validation = SpreadsheetValidation(sheet)
    cells = iter(rows)
    title, _, _, class_row, header, _ = (next(cells, ()) for _ in range(6))

    def value(row: tuple, column: int) -> object:
        return row[column - 1] if column <= len(row) else None

    if not is_sf1(value(title, 1)):
        validation.add(1, "worksheet", "Upload an SF1 School Register workbook.", cell="A1")
    for column, field, label in LEARNER_COLUMNS:
        heading = _text(value(header, column))
        if heading != label and not heading.startswith(f"{label} ("):
            validation.add(HEADER_ROW, field, f"Use the SF1 {label.upper()} header.", cell=f"{get_column_letter(column)}5")
    validation.raise_if_invalid()

    workbook_year, grade, section = (value(class_row, column) for column in (20, 31, SECTION_COLUMN))
    if workbook_year not in (None, ""):
        try:
            sf1_year = parse_year_name(str(workbook_year))[0]
        except HTTPException:
            validation.add(CLASS_ROW, "school_year", "Enter a school year such as 2025-2026 in the SF1.", cell="T4")
        else:
            if sf1_year != parse_year_name(school_year)[0]:
                validation.add(
                    CLASS_ROW, "school_year", f"The SF1 lists {sf1_year}; you selected {school_year}.", cell="T4",
                )
    grade_text = _text(grade).removeprefix("grade ")
    grade_level = next((level for level in (7, 8, 9, 10) if grade == level or grade_text == str(level)), None)
    section_name = section.strip() if isinstance(section, str) else ""
    if target is None:
        if grade_level is None:
            validation.add(CLASS_ROW, "grade_level", "Enter Grade 7, 8, 9, or 10.", cell="AE4")
        if not section_name:
            validation.add(CLASS_ROW, "section", "Enter a section name.", cell="AM4")
    else:
        if grade not in (None, ""):
            if grade_level is None:
                validation.add(CLASS_ROW, "grade_level", "Enter Grade 7, 8, 9, or 10.", cell="AE4")
            elif grade_level != target.grade_level:
                validation.add(
                    CLASS_ROW, "grade_level",
                    f"The SF1 lists Grade {grade_level}; you selected Grade {target.grade_level}.", cell="AE4",
                )
        if section not in (None, "") and _text(section) != _text(target.section):
            message = (
                f"The SF1 lists {section_name[:160]}; you selected {target.section}."
                if section_name else "Enter a section name."
            )
            validation.add(CLASS_ROW, "section", message, cell="AM4")
    validation.raise_if_invalid(
        "No rows were imported. Match the school year and class in the SF1, or correct the class details in the workbook.",
    )

    learners = []
    for number, row in enumerate(cells, FIRST_LEARNER_ROW):
        if number >= FIRST_LEARNER_ROW + MAX_DATA_ROWS:
            validation.add(number, "row", f"Use at most {MAX_DATA_ROWS:,} data rows per upload.")
            break
        lrn, name, birth_date = (value(row, column) for column, _, _ in LEARNER_COLUMNS)
        if _text(lrn).startswith("list and code of indicators"):
            break
        marker = _text(name).lstrip("<=> ")
        is_summary = birth_date in (None, "") and (lrn in (None, "") or type(lrn) in (int, float) and 0 <= lrn < 10**11)
        if is_summary and marker == "combined":
            break
        if is_summary and marker in {"total male", "total female"}:
            continue
        values = {}
        locations = {}
        for (column, field, _), cell in zip(LEARNER_COLUMNS, (lrn, name, birth_date), strict=True):
            address = f"{get_column_letter(column)}{number}"
            locations[field] = address
            if cell is None or isinstance(cell, str) and not cell.strip():
                continue
            if cell is INVALID_CELL:
                validation.add(number, field, "Enter a value instead of an Excel error or formula.", cell=address)
                continue
            if field == "birth_date":
                try:
                    cell = _birth_date(cell)
                except ValueError:
                    validation.add(number, field, "Enter a birth date as MM/DD/YYYY, MM-DD-YYYY, or an Excel date.", cell=address)
                    continue
            values[field] = cell
        if values:
            learners.append(SheetRow(number, values, sheet, locations))
    if not learners and not validation.error_count:
        validation.add(FIRST_LEARNER_ROW, "learners", "Enter at least one learner in the SF1 roster.")
    validation.raise_if_invalid()
    source = SheetRow(CLASS_ROW, {}, sheet, {"grade_level": "AE4", "name": "AM4"})
    if target is None:
        assert grade_level is not None
        target = EcrClass(school_year, grade_level, section_name)
    return target, source, learners
