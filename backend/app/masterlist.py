from dataclasses import dataclass, field

from fastapi import HTTPException, UploadFile
from openpyxl import Workbook

from .ecr import (
    INPUT_SHEET, EcrClass, grade_terms, has_attendance, read_masterlist, read_masterlist_for_year,
    read_sf9_signatories,
)
from .sf1 import is_sf1, read_sf1_xls, read_sf1_xlsx
from .spreadsheets import SheetRow, read_template_rows, read_workbook


@dataclass(frozen=True)
class MasterlistImport:
    target: EcrClass
    section_source: SheetRow
    rows: list[SheetRow]
    signatories: dict[str, str] = field(default_factory=dict)
    followup: dict[str, list[int] | bool] = field(default_factory=dict)


def read_masterlist_upload(
    upload: UploadFile, school_year: str, template_columns: tuple[str, ...],
    *, target: EcrClass | None = None, detect_grades: bool = False,
) -> MasterlistImport:
    filename = (upload.filename or "").lower()
    if filename.endswith(".xls"):
        return MasterlistImport(*read_sf1_xls(upload, school_year, target))
    if not filename.endswith(".xlsx"):
        raise HTTPException(422, "Upload an .xlsx workbook or an SF1 .xls workbook.")

    def parse(workbook: Workbook) -> MasterlistImport:
        sheet = workbook.worksheets[0]
        if INPUT_SHEET not in workbook.sheetnames and is_sf1(sheet["A1"].value):
            return MasterlistImport(*read_sf1_xlsx(sheet, school_year, target))
        source = SheetRow(28, {}, INPUT_SHEET)
        if target is None:
            if INPUT_SHEET not in workbook.sheetnames:
                raise HTTPException(422, "Choose an ECR or SF1 workbook to use its grade level and section.")
            destination, roster = read_masterlist_for_year(workbook, school_year)
        else:
            destination, roster = target, read_masterlist(workbook, target)
            if roster is None:
                rows = read_template_rows(workbook, template_columns[:2], template_columns[2:])
                return MasterlistImport(destination, source, rows)

        followup = {}
        if detect_grades:
            if terms := grade_terms(workbook):
                followup["grade_terms"] = terms
            if has_attendance(workbook):
                followup["attendance_available"] = True
        return MasterlistImport(destination, source, roster, read_sf9_signatories(workbook), followup)

    return read_workbook(upload, parse)
