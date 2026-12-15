import re
from dataclasses import dataclass
from decimal import ROUND_HALF_UP, Decimal

from openpyxl import Workbook

from .spreadsheets import SheetRow, SpreadsheetValidation

INPUT_SHEET = "INPUT DATA"
FIRST_LEARNER_ROW = 11
LAST_LEARNER_ROW = 60
TERM_SHEETS = {term: f"TERM {term} SUMMARY" for term in (1, 2, 3)}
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


def _roster(workbook: Workbook, target: EcrClass) -> dict[str, SheetRow]:
    sheet = workbook[INPUT_SHEET]
    validation = SpreadsheetValidation(INPUT_SHEET)
    rows = list(sheet.iter_rows(min_row=10, max_row=LAST_LEARNER_ROW, max_col=19))
    headers = rows[0]
    if tuple(_text(headers[index].value) for index in (10, 12, 13, 15, 17, 18)) != (
        "male", "lrn", "birthdate", "female", "lrn", "birthdate",
    ):
        validation.add(10, "columns", "Use the ECR INPUT DATA layout with separate male and female learner columns.")
        validation.raise_if_invalid()

    for number, field, expected in (
        (18, "school_year", target.school_year), (27, "grade_level", target.grade_level),
        (28, "section", target.section),
    ):
        row = rows[number - 10]
        if _text(row[2].value).replace(" ", "_") != field:
            validation.add(number, field, "The ECR school information header is missing or moved.")
        elif _text(row[5].value) not in {"", _text(expected)}:
            validation.add(number, field, "The workbook does not match the selected class.")

    roster = {}
    for number, row in enumerate(rows[1:], FIRST_LEARNER_ROW):
        for start, sex, lrn_column in ((11, "Male", "M"), (16, "Female", "R")):
            cells = row[start:start + 3]
            fields = ("full_name", "lrn", "birth_date")
            values = {}
            for field, cell in zip(fields, cells, strict=True):
                if cell.data_type in {"f", "e"}:
                    validation.add(number, f"{cell.column_letter} ({field})", "Enter a literal value instead of a formula or Excel error.")
                elif _text(cell.value):
                    values[field] = cell.value
            if values:
                roster[f"{lrn_column}{number}"] = SheetRow(number, values | {"sex": sex}, INPUT_SHEET)
    if not roster:
        validation.add(FIRST_LEARNER_ROW, "learners", "Enter at least one learner in INPUT DATA.")
    validation.raise_if_invalid()
    return roster


def read_masterlist(workbook: Workbook, target: EcrClass) -> list[SheetRow] | None:
    if INPUT_SHEET not in workbook.sheetnames:
        return None
    return list(_roster(workbook, target).values())


def _mapeh(row: tuple, number: int, validation: SpreadsheetValidation) -> Decimal | None:
    components = [cell.value for cell in row[17:19]]
    if all(not _text(value) for value in components):
        return None
    if any(type(value) not in (int, float) or not 0 <= value <= 100 for value in components):
        validation.add(number, "MAPEH (R–S)", "Enter both MAPEH component grades as numbers from 0 to 100.")
        return None
    total = sum(Decimal(str(value)) for value in components)
    return (total / 2).quantize(Decimal("1"), rounding=ROUND_HALF_UP)


def read_term(workbook: Workbook, target: EcrClass, term: int) -> list[SheetRow] | None:
    if INPUT_SHEET not in workbook.sheetnames and not any(name in workbook.sheetnames for name in TERM_SHEETS.values()):
        return None
    name = TERM_SHEETS[term]
    validation = SpreadsheetValidation(name)
    if INPUT_SHEET not in workbook.sheetnames or name not in workbook.sheetnames:
        validation.add(1, "worksheet", f"Include both {INPUT_SHEET} and {name} in the workbook.")
        validation.raise_if_invalid()

    roster = _roster(workbook, target)
    rows = workbook[name].iter_rows(min_row=11, max_row=115, max_col=20)
    identity_headers = next(rows)
    subject_headers = next(rows)
    mapeh_headers = next(rows)
    if (
        _text(identity_headers[5].value) != "lrn"
        or tuple(_text(cell.value) for cell in subject_headers[10:18]) != TERM_HEADERS
        or tuple(_text(cell.value).replace(" ", "") for cell in mapeh_headers[17:19]) != ("ma", "peh")
    ):
        validation.add(12, "columns", "Use the ECR term summary layout with LRN in F and the subject grades in K–S.")
        validation.raise_if_invalid()
    next(rows)

    result = []
    seen = set()
    for number, row in enumerate(rows, 15):
        if not any(_text(cell.value) for cell in row[10:19]):
            continue
        lrn_ref = _source_cell(row[5].value)
        name_ref = _source_cell(row[2].value)
        name_column = {"M": "L", "R": "Q"}.get(lrn_ref[0]) if lrn_ref else None
        learner = roster.get(lrn_ref) if lrn_ref else None
        if (
            not learner or not name_column or name_ref != f"{name_column}{lrn_ref[1:]}"
            or not all(learner.values.get(field) for field in ("lrn", "full_name"))
        ):
            validation.add(number, "lrn", "Grades must be on a learner row with matching name and LRN links to INPUT DATA.")
            continue
        if lrn_ref in seen:
            validation.add(number, "lrn", "Use one grade row per learner in the term summary.")
            continue
        seen.add(lrn_ref)
        identity = {field: learner.values[field] for field in ("lrn", "full_name") if field in learner.values}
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
    validation.raise_if_invalid()
    return result
