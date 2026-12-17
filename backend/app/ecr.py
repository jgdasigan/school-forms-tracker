import re
from collections.abc import Callable
from dataclasses import dataclass
from decimal import ROUND_HALF_UP, Decimal
from functools import cache

from openpyxl import Workbook
from openpyxl.utils import get_column_letter

from .spreadsheets import SheetRow, SpreadsheetValidation

INPUT_SHEET = "INPUT DATA"
INPUT_HEADER_ROW = 10
FIRST_LEARNER_ROW = 11
LAST_LEARNER_ROW = 60
CLASS_FIELDS = ((18, "school_year"), (27, "grade_level"), (28, "section"))
TERM_SHEETS = {term: f"TERM {term} SUMMARY" for term in (1, 2, 3)}
ATTENDANCE_SHEET = "ATTENDANCE RECORD SUMMARY"
ATTENDANCE_MONTHS = tuple(zip((6, 7, 8, 9, 10, 11, 12, 1, 2, 3, 4), "jun jul aug sep oct nov dec jan feb mar apr".split(), strict=True))
SUBJECT_COLUMNS = (
    "Filipino", "English", "Mathematics", "Science", "Araling Panlipunan",
    "Values Education", "Technology and Livelihood Education",
)
TERM_HEADERS = (
    "filipino", "english", "mathematics", "science", "ap", "gmrc/ve", "epp/tle", "mapeh",
)
INPUT_REFERENCE = r"'INPUT DATA'!(?P<cell>[LMQR](?:1[1-9]|[2-5][0-9]|60))"


@dataclass(frozen=True)
class EcrClass:
    school_year: str
    grade_level: int
    section: str


@dataclass(frozen=True)
class ParsedTerm:
    rows: list[SheetRow]
    skipped_heading_ranges: list[str]


LoadRoster = Callable[[], dict[str, SheetRow]]


def _text(value: object) -> str:
    return " ".join(str(value).split()).casefold() if value is not None else ""


def _source_cell(formula: object) -> str | None:
    if not isinstance(formula, str):
        return None
    normalized = formula.replace("$", "").upper()
    direct = re.fullmatch(rf"={INPUT_REFERENCE}", normalized)
    if direct:
        return direct["cell"]
    # Resolve only the ECR's fixed lookup, without running any workbook formula.
    guarded = re.fullmatch(rf'=IF\({INPUT_REFERENCE}="","",\'INPUT DATA\'!(?P=cell)\)', normalized)
    return guarded["cell"] if guarded else None


def _linked_identity(roster: dict[str, SheetRow], name_ref: str | None, lrn_ref: str | None) -> dict | None:
    learner = roster.get(lrn_ref) if lrn_ref else None
    name_column = {"M": "L", "R": "Q"}.get(lrn_ref[0]) if lrn_ref else None
    if not learner or not name_column or name_ref != f"{name_column}{lrn_ref[1:]}":
        return None
    identity = {field: learner.values.get(field) for field in ("lrn", "full_name")}
    return identity if all(identity.values()) else None


def _input_sheet(workbook: Workbook, validation: SpreadsheetValidation) -> list[tuple]:
    if INPUT_SHEET not in workbook.sheetnames:
        validation.add(1, "worksheet", "Upload an ECR workbook with its INPUT DATA sheet to infer the class.")
        validation.raise_if_invalid()
    rows = list(workbook[INPUT_SHEET].iter_rows(
        min_row=INPUT_HEADER_ROW, max_row=LAST_LEARNER_ROW, max_col=19
    ))
    if len(rows) <= CLASS_FIELDS[-1][0] - INPUT_HEADER_ROW:
        validation.add(INPUT_HEADER_ROW, "worksheet", "The INPUT DATA sheet is incomplete.")
        validation.raise_if_invalid()
    headers = rows[0]
    if tuple(_text(headers[index].value) for index in (10, 12, 13, 15, 17, 18)) != (
        "male", "lrn", "birthdate", "female", "lrn", "birthdate",
    ):
        validation.add(INPUT_HEADER_ROW, "columns", "Use the ECR INPUT DATA layout with separate male and female learner columns.")

    for number, field in CLASS_FIELDS:
        row = rows[number - INPUT_HEADER_ROW]
        if _text(row[2].value).replace(" ", "_") != field:
            validation.add(number, field, "The ECR school information header is missing or moved.")
        elif row[5].data_type in {"f", "e"}:
            validation.add(number, field, "Enter a literal value instead of a formula or Excel error.")
    validation.raise_if_invalid()
    return rows


def _learner_rows(rows: list[tuple], validation: SpreadsheetValidation) -> dict[str, SheetRow]:
    roster = {}
    for number, row in enumerate(rows[1:], FIRST_LEARNER_ROW):
        for start, sex, lrn_column in ((11, "Male", "M"), (16, "Female", "R")):
            cells = row[start:start + 3]
            fields = ("full_name", "lrn", "birth_date")
            locations = {field: f"{get_column_letter(start + index)}{number}" for index, field in enumerate(fields, 1)}
            values = {}
            for field, cell in zip(fields, cells, strict=True):
                if cell.data_type in {"f", "e"}:
                    validation.add(number, field, "Enter a literal value instead of a formula or Excel error.", cell=locations[field])
                elif _text(cell.value):
                    values[field] = cell.value
            if values:
                roster[f"{lrn_column}{number}"] = SheetRow(number, values | {"sex": sex}, INPUT_SHEET, locations)
    if not roster:
        validation.add(FIRST_LEARNER_ROW, "learners", "Enter at least one learner in INPUT DATA.")
    validation.raise_if_invalid()
    return roster


def _class_values(rows: list[tuple]) -> tuple[object, object, object]:
    year, grade, section = (rows[number - INPUT_HEADER_ROW][5].value for number, _ in CLASS_FIELDS)
    return year, grade, section


def _grade_level(value: object) -> str:
    return _text(value).removeprefix("grade ")


def _roster(workbook: Workbook, target: EcrClass) -> dict[str, SheetRow]:
    validation = SpreadsheetValidation(INPUT_SHEET)
    rows = _input_sheet(workbook, validation)
    school_year, grade_level, section = _class_values(rows)
    for (number, field), value, expected in zip(
        CLASS_FIELDS,
        (_text(school_year), _grade_level(grade_level), _text(section)),
        (_text(target.school_year), str(target.grade_level), _text(target.section)),
        strict=True,
    ):
        if value not in {"", expected}:
            validation.add(number, field, "The workbook does not match the selected class.")
    validation.raise_if_invalid()
    return _learner_rows(rows, validation)


def read_masterlist(workbook: Workbook, target: EcrClass) -> list[SheetRow] | None:
    if INPUT_SHEET not in workbook.sheetnames:
        return None
    return list(_roster(workbook, target).values())


def workbook_roster(workbook: Workbook, target: EcrClass) -> LoadRoster:
    # Keep attendance and grade validation in order without streaming INPUT DATA twice.
    return cache(lambda: _roster(workbook, target))


def read_sf9_signatories(workbook: Workbook) -> dict[str, str]:
    if INPUT_SHEET not in workbook.sheetnames:
        return {}
    sheet = workbook[INPUT_SHEET]
    validation = SpreadsheetValidation(INPUT_SHEET)
    names = {}
    signatories = {19: "school_head_name", 26: "adviser_name"}
    for row, (cell,) in enumerate(sheet.iter_rows(min_row=19, max_row=26, min_col=6, max_col=6), 19):
        if not (field := signatories.get(row)):
            continue
        address = f"F{row}"
        if cell.value is None:
            continue
        if cell.data_type in {"f", "e"} or not isinstance(cell.value, str):
            validation.add(row, field, "Enter the name as plain text.", cell=address)
            continue
        name = " ".join(cell.value.split())
        if len(name) > 160:
            validation.add(row, field, "Enter a name of at most 160 characters.", cell=address)
        elif name:
            names[field] = name
    validation.raise_if_invalid()
    return names


def read_masterlist_for_year(workbook: Workbook, school_year: str) -> tuple[EcrClass, list[SheetRow]]:
    validation = SpreadsheetValidation(INPUT_SHEET)
    rows = _input_sheet(workbook, validation)
    workbook_year, grade, section = _class_values(rows)
    if _text(workbook_year) not in {"", _text(school_year)}:
        validation.add(18, "school_year", "The school year in F18 does not match the selected year.")
    grade_level = _grade_level(grade)
    if grade_level not in {"7", "8", "9", "10"}:
        validation.add(27, "grade_level", "Enter Grade 7, 8, 9, or 10 in F27.")
    if not isinstance(section, str) or not section.strip():
        validation.add(28, "section", "Enter a section name in F28.")
    validation.raise_if_invalid()
    target = EcrClass(school_year, int(grade_level), section.strip())
    return target, list(_learner_rows(rows, validation).values())


def _mapeh(row: tuple, number: int, validation: SpreadsheetValidation) -> Decimal | None:
    components = [cell.value for cell in row[17:19]]
    if all(not _text(value) for value in components):
        return None
    if any(type(value) not in (int, float) or not 0 <= value <= 100 for value in components):
        validation.add(number, "MAPEH (R–S)", "Enter both MAPEH component grades as numbers from 0 to 100.")
        return None
    total = sum(Decimal(str(value)) for value in components)
    return (total / 2).quantize(Decimal("1"), rounding=ROUND_HALF_UP)


def _is_group_heading(label: object, name: object, lrn: object) -> bool:
    return _text(label) in {"male", "female"} and not (_text(name) or _text(lrn))


def grade_terms(workbook: Workbook, *, only: int | None = None) -> list[int]:
    return [
        term for term, name in TERM_SHEETS.items()
        if (only is None or term == only) and name in workbook.sheetnames and any(
            not _is_group_heading(row[1], row[2], row[5]) and any(_text(value) for value in row[10:19])
            for row in workbook[name].iter_rows(min_row=15, max_row=115, max_col=19, values_only=True)
        )
    ]


def has_attendance(workbook: Workbook) -> bool:
    return ATTENDANCE_SHEET in workbook.sheetnames and any(
        any(_text(value) for value in row)
        for row in workbook[ATTENDANCE_SHEET].iter_rows(
            min_row=14, max_row=114, min_col=6, max_col=16, values_only=True,
        )
    )


def read_attendance(workbook: Workbook, target: EcrClass, *, load_roster: LoadRoster | None = None) -> list[SheetRow]:
    if ATTENDANCE_SHEET not in workbook.sheetnames:
        return []
    # Read-only worksheets stream from the beginning on each cell lookup.
    rows = dict(enumerate(workbook[ATTENDANCE_SHEET].iter_rows(
        min_row=12, max_row=117, max_col=16, values_only=True,
    ), 12))
    populated = [(number, row) for number, row in rows.items()
                 if 14 <= number <= 114 and any(_text(value) for value in row[5:16])]
    if not populated:
        return []
    empty_row = (None,) * 16
    validation = SpreadsheetValidation(ATTENDANCE_SHEET)
    if (
        _text(rows.get(116, empty_row)[1]) != "total number of school days"
        or any(_text(rows.get(number, empty_row)[col])[:3] != name
               for number in (12, 116) for col, (_, name) in enumerate(ATTENDANCE_MONTHS, 5))
    ):
        validation.add(12, "months", "Use the attendance summary with June–April in columns F–P and school days in row 117.")
    validation.raise_if_invalid(
        "The attendance sheet layout wasn’t recognized. Use the original ATTENDANCE RECORD SUMMARY sheet.",
        code="invalid_workbook_attendance",
    )
    roster = load_roster() if load_roster else _roster(workbook, target)
    school_days = rows.get(117, empty_row)[5:16]
    result = []
    seen = set()
    invalid_totals = set()
    for number, row in populated:
        name_ref = _source_cell(row[2])
        lrn_column = {"L": "M", "Q": "R"}.get(name_ref[0]) if name_ref else None
        lrn_ref = f"{lrn_column}{name_ref[1:]}" if lrn_column else None
        identity = _linked_identity(roster, name_ref, lrn_ref)
        if identity is None or lrn_ref in seen:
            validation.add(number, "learner", "Use one attendance row per learner, linked to their name in INPUT DATA.", cell=f"C{number}")
            continue
        seen.add(lrn_ref)
        for col, ((month, month_name), days, present) in enumerate(zip(ATTENDANCE_MONTHS, school_days, row[5:16], strict=True), 6):
            if not _text(present):
                continue
            column = get_column_letter(col)
            if type(days) is not int or not 0 <= days <= 31:
                if col not in invalid_totals:
                    validation.add(117, month_name, "Enter the number of school days as a whole number from 0 to 31.", cell=f"{column}117")
                    invalid_totals.add(col)
                continue
            if type(present) is not int or not 0 <= present <= 31:
                validation.add(number, month_name, "Enter days present as a whole number from 0 to 31.", cell=f"{column}{number}")
                continue
            result.append(SheetRow(number, identity | {"month": month, "school_days": days, "days_present": present}, ATTENDANCE_SHEET))
    validation.raise_if_invalid(
        "Attendance needs corrections before import. Compare the entries with your attendance records and the monthly school days in row 117.",
        code="invalid_workbook_attendance",
    )
    return result


def read_grade_workbook(
    workbook: Workbook, target: EcrClass, *, terms: list[int] | None = None, load_roster: LoadRoster | None = None,
) -> dict[int, ParsedTerm]:
    validation = SpreadsheetValidation(INPUT_SHEET)
    if INPUT_SHEET not in workbook.sheetnames:
        validation.add(1, "worksheet", "Upload the full ECR workbook with its INPUT DATA sheet.")
    if terms is None:
        terms = grade_terms(workbook)
    if not terms:
        validation.add(1, "grades", "The workbook contains no grades in its term summaries.")
    validation.raise_if_invalid()
    roster = load_roster() if load_roster else _roster(workbook, target)
    result = {}
    for term in terms:
        name = TERM_SHEETS[term]
        term_validation = SpreadsheetValidation(name)
        result[term] = _term_rows(workbook, name, roster, term_validation)
        validation.extend(term_validation)
    validation.raise_if_invalid()
    return result


def read_term(
    workbook: Workbook, target: EcrClass, term: int, *, load_roster: LoadRoster | None = None,
) -> ParsedTerm | None:
    if INPUT_SHEET not in workbook.sheetnames and not any(name in workbook.sheetnames for name in TERM_SHEETS.values()):
        return None
    name = TERM_SHEETS[term]
    validation = SpreadsheetValidation(name)
    if INPUT_SHEET not in workbook.sheetnames or name not in workbook.sheetnames:
        validation.add(1, "worksheet", f"Include both {INPUT_SHEET} and {name} in the workbook.")
        validation.raise_if_invalid()

    roster = load_roster() if load_roster else _roster(workbook, target)
    result = _term_rows(workbook, name, roster, validation)
    validation.raise_if_invalid()
    return result


def _term_rows(
    workbook: Workbook, name: str, roster: dict[str, SheetRow], validation: SpreadsheetValidation,
) -> ParsedTerm:
    rows = workbook[name].iter_rows(min_row=11, max_row=115, max_col=20)
    identity_headers = next(rows, ())
    subject_headers = next(rows, ())
    mapeh_headers = next(rows, ())
    if (
        not identity_headers or _text(identity_headers[5].value) != "lrn"
        or tuple(_text(cell.value) for cell in subject_headers[10:18]) != TERM_HEADERS
        or tuple(_text(cell.value).replace(" ", "") for cell in mapeh_headers[17:19]) != ("ma", "peh")
    ):
        validation.add(12, "columns", "Use the ECR term summary layout with LRN in F and the subject grades in K–S.")
        return ParsedTerm([], [])
    next(rows, ())

    result = []
    skipped_heading_ranges = []
    seen = set()
    for number, row in enumerate(rows, 15):
        if not any(_text(cell.value) for cell in row[10:19]):
            continue
        if _is_group_heading(row[1].value, row[2].value, row[5].value):
            skipped_heading_ranges.append(f"K{number}:S{number}")
            continue
        lrn_ref = _source_cell(row[5].value)
        name_ref = _source_cell(row[2].value)
        identity = _linked_identity(roster, name_ref, lrn_ref)
        if identity is None:
            validation.add(number, "lrn", "Grades must be on a learner row with matching name and LRN links to INPUT DATA.")
            continue
        if lrn_ref in seen:
            validation.add(number, "lrn", "Use one grade row per learner in the term summary.")
            continue
        seen.add(lrn_ref)
        for subject, cell in zip(SUBJECT_COLUMNS, row[10:17], strict=True):
            if cell.data_type in {"f", "e"}:
                validation.add(number, subject, "Enter a grade instead of a formula or Excel error.")
            elif _text(cell.value):
                result.append(SheetRow(number, identity | {"subject": subject, "grade": cell.value}, name))
        grade = _mapeh(row, number, validation)
        if grade is not None:
            result.append(SheetRow(number, identity | {"subject": "MAPEH", "grade": grade}, name))

    if not result and not validation.error_count:
        validation.add(15, "grades", "Enter at least one grade for the selected term.")
    return ParsedTerm(result, skipped_heading_ranges)
