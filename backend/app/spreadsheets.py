from collections.abc import Callable, Iterable, Iterator
from dataclasses import asdict, dataclass
from io import BytesIO
from typing import TypeVar
from zipfile import BadZipFile, ZipFile

from defusedxml.common import DefusedXmlException
from fastapi import HTTPException, UploadFile
from fastapi.responses import Response
from openpyxl import Workbook, load_workbook
from openpyxl.styles import Font
from openpyxl.utils import get_column_letter
from openpyxl.utils.exceptions import InvalidFileException

from .file_limits import MAX_SPREADSHEET_BYTES as MAX_UPLOAD_BYTES
from .file_limits import XLSX_MEDIA_TYPE

MAX_EXPANDED_BYTES = 50 * 1024 * 1024
MAX_DATA_ROWS = 15_000
MAX_COLUMNS = 32
WorkbookResult = TypeVar("WorkbookResult")


@dataclass(frozen=True)
class Issue:
    row: int
    field: str
    message: str
    cell: str | None = None
    sheet: str | None = None


@dataclass(frozen=True)
class SheetRow:
    number: int
    values: dict[str, object]
    sheet: str | None = None
    cells: dict[str, str] | None = None


class SpreadsheetValidation:
    def __init__(self, sheet: str | None = None) -> None:
        self.issues: list[Issue] = []
        self.error_count = 0
        self.sheet = sheet

    def add(self, row: int, field: str, message: str, *, cell: str | None = None) -> None:
        self.error_count += 1
        if len(self.issues) < 100:
            self.issues.append(Issue(row, field, message, cell=cell, sheet=self.sheet))

    def extend(self, other: "SpreadsheetValidation") -> None:
        self.error_count += other.error_count
        self.issues.extend(other.issues[:100 - len(self.issues)])

    def raise_if_invalid(
        self, message: str = "No rows were imported. Correct the workbook and upload it again.", *, code: str | None = None,
    ) -> None:
        if self.error_count:
            raise HTTPException(
                status_code=422,
                detail={
                    "message": message,
                    **({"code": code} if code else {}),
                    "error_count": self.error_count,
                    "errors": [
                        {key: value for key, value in asdict(issue).items() if value is not None}
                        for issue in self.issues
                    ],
                },
            )


def _column_name(value: object) -> str:
    if not isinstance(value, str):
        return ""
    return "_".join(value.strip().lower().replace("-", " ").replace("_", " ").split())


def _blank(value: object) -> bool:
    return value is None or isinstance(value, str) and not value.strip()


def _rows(
    cells: Iterator[tuple],
    required: tuple[str, ...],
    optional: tuple[str, ...],
    validation: SpreadsheetValidation,
) -> list[SheetRow]:
    header = next(cells, ())
    columns: dict[int, str] = {}
    for index, cell in enumerate(header):
        if _blank(cell.value):
            continue
        name = _column_name(cell.value)
        if index >= MAX_COLUMNS or cell.data_type == "f" or name not in required + optional:
            validation.add(1, f"column_{index + 1}", "Use a column from the template.")
        elif name in columns.values():
            validation.add(1, name, "Column appears more than once.")
        else:
            columns[index] = name
    for name in required:
        if name not in columns.values():
            validation.add(1, name, "Required column is missing.")
    validation.raise_if_invalid()

    result: list[SheetRow] = []
    for number, row in enumerate(cells, 2):
        if number > MAX_DATA_ROWS + 1:
            validation.add(number, "row", f"Use at most {MAX_DATA_ROWS:,} data rows per upload.")
            break
        values: dict[str, object] = {}
        for index, cell in enumerate(row):
            if _blank(cell.value):
                continue
            name = columns.get(index)
            if name is None:
                validation.add(number, f"column_{index + 1}", "Data has no matching column.")
            elif cell.data_type in {"f", "e"}:
                validation.add(number, name, "Enter a value instead of a formula or Excel error.")
            else:
                values[name] = cell.value
        if values:
            result.append(SheetRow(number, values))
    if not result and not validation.error_count:
        validation.add(2, "row", "The workbook has no data rows.")
    validation.raise_if_invalid()
    return result


def read_xlsx(
    upload: UploadFile,
    required: tuple[str, ...],
    optional: tuple[str, ...] = (),
) -> list[SheetRow]:
    return read_workbook(upload, lambda workbook: read_template_rows(workbook, required, optional))


def read_template_rows(
    workbook: Workbook, required: tuple[str, ...], optional: tuple[str, ...] = (),
) -> list[SheetRow]:
    worksheet = workbook.worksheets[0]
    worksheet.reset_dimensions()
    return _rows(
        worksheet.iter_rows(max_col=MAX_COLUMNS + 1), required, optional, SpreadsheetValidation()
    )


def read_workbook_bytes(upload: UploadFile) -> bytes:
    data = upload.file.read(MAX_UPLOAD_BYTES + 1)
    if len(data) > MAX_UPLOAD_BYTES:
        raise HTTPException(413, "The workbook exceeds the 5 MB upload limit.")
    return data


def read_workbook(upload: UploadFile, parse: Callable[[Workbook], WorkbookResult]) -> WorkbookResult:
    if not (upload.filename or "").lower().endswith(".xlsx"):
        raise HTTPException(422, "Upload an .xlsx workbook.")
    data = read_workbook_bytes(upload)
    try:
        with ZipFile(BytesIO(data)) as archive:
            if sum(entry.file_size for entry in archive.infolist()) > MAX_EXPANDED_BYTES:
                raise HTTPException(413, "The expanded workbook exceeds the 50 MB limit.")
        workbook = load_workbook(BytesIO(data), read_only=True, keep_links=False)
        try:
            if not workbook.worksheets:
                raise HTTPException(422, "The workbook must contain a worksheet.")
            return parse(workbook)
        finally:
            workbook.close()
    except HTTPException:
        raise
    except (
        BadZipFile, DefusedXmlException, InvalidFileException,
        OSError, ValueError, KeyError, TypeError, SyntaxError, RuntimeError,
    ) as exc:
        raise HTTPException(422, "The file could not be read as an XLSX workbook.") from exc


def workbook_response(
    filename: str,
    columns: tuple[str, ...],
    rows: Iterable[Iterable[object]],
    instructions: Iterable[str],
) -> Response:
    workbook = Workbook()
    worksheet = workbook.active
    worksheet.title = "Records"
    worksheet.append(columns)
    worksheet.freeze_panes = "A2"
    for cell in worksheet[1]:
        cell.font = Font(bold=True)
        width = 32 if cell.value in {"full_name", "subject"} else max(16, len(cell.value) + 2)
        column = worksheet.column_dimensions[get_column_letter(cell.column)]
        column.width = width
        if cell.value == "lrn":
            column.number_format = "@"
    for row in rows:
        worksheet.append(tuple(row))
        # Names beginning with an equals sign must round-trip as literal text.
        for cell in worksheet[worksheet.max_row]:
            if isinstance(cell.value, str):
                cell.data_type = "s"
    worksheet.auto_filter.ref = worksheet.dimensions

    notes = workbook.create_sheet("Instructions")
    notes.column_dimensions["A"].width = 110
    for instruction in instructions:
        notes.append((instruction,))
    output = BytesIO()
    workbook.save(output)
    workbook.close()
    return Response(
        output.getvalue(),
        media_type=XLSX_MEDIA_TYPE,
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )
