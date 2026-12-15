import os
import re
import unicodedata
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import date, datetime, timezone
from decimal import Decimal
from functools import cache
from io import BytesIO
from math import isfinite
from pathlib import Path as FilePath
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, File, Form, HTTPException, Path, Request, Response, UploadFile
from fastapi.routing import APIRoute
from pydantic import BaseModel, ConfigDict, Field, ValidationError
from pypdf import PageObject, PdfReader, PdfWriter
from pypdf.errors import PyPdfError
from pypdf.generic import ArrayObject, DictionaryObject, IndirectObject, NullObject, StreamObject
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.pdfgen.canvas import Canvas
from sqlalchemy import JSON, LargeBinary, String, select
from sqlalchemy.dialects.postgresql import insert as postgresql_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.orm import Mapped, Session, mapped_column

from . import academic
from .auth import User, current_user, require_registrar
from .db import Base, get_db

FormType = Literal["sf9", "sf10"]
Database = Annotated[Session, Depends(get_db)]
Staff = Annotated[User, Depends(current_user)]
Registrar = Annotated[User, Depends(require_registrar)]
RecordId = Annotated[int, Path(gt=0)]
LearnerReference = Annotated[str, Path(pattern=r"^[0-9]{12}$")]

FORM_LABELS = {"sf9": "SF9", "sf10": "SF10-JHS"}
FORM_ASSETS = FilePath(__file__).with_name("assets")
SF10_HISTORY_SLOTS = 5
# RAPID is a single-school register. These are the identifiers in the school's ECR header.
SF10_SCHOOL = {
    "name": "Pateros National High School", "id": "305466", "district": "10",
    "division": "Taguig City and Pateros", "region": "NCR",
}
MAX_TEMPLATE_BYTES = 5 * 1024 * 1024
MAX_MAPPING_BYTES = 128 * 1024
MAX_UPLOAD_REQUEST_BYTES = MAX_TEMPLATE_BYTES + MAX_MAPPING_BYTES + 16 * 1024
MAX_TEMPLATE_PAGES = 12
MAX_FIELDS = 1000
MAX_RECORDS = 100
MAX_OUTPUT_PAGES = 240
MAX_OUTPUT_BYTES = 32 * 1024 * 1024
MAX_PAGE_CONTENT = 2 * 1024 * 1024
MAX_DOCUMENT_CONTENT = 8 * 1024 * 1024
MAX_RENDER_CONTENT = 64 * 1024 * 1024
MAX_FIELD_TEXT = 512
MIN_FONT_SIZE = 4
AMBIGUOUS_SUBJECT = object()
PDF_ERRORS = (PyPdfError, ValueError, TypeError, LookupError, AttributeError, OSError, ArithmeticError, RecursionError)
STATIC_PAGE_KEYS = frozenset({
    "/Type", "/Contents", "/Resources", "/MediaBox", "/CropBox", "/Rotate",
    "/BleedBox", "/TrimBox", "/ArtBox", "/Group", "/UserUnit",
})
PAGE_CONTENT_FILTERS = frozenset({
    "/FlateDecode", "/Fl", "/ASCII85Decode", "/A85", "/ASCIIHexDecode", "/AHx",
    "/LZWDecode", "/LZW", "/RunLengthDecode", "/RL",
})
FONT = TTFont("RAPIDForms", "Vera.ttf")
pdfmetrics.registerFont(FONT)


@cache
def sf9_font(role: Literal["ARIAL", "BOOKMAN"]) -> TTFont:
    filename = "arial.ttf" if role == "ARIAL" else "BOOKOS.TTF"
    configured = os.getenv(f"RAPID_SF9_{role}_FONT_PATH")
    if configured:
        path = FilePath(configured)
    else:
        windows_fonts = FilePath(os.environ["WINDIR"]) / "Fonts" if "WINDIR" in os.environ else FilePath("/mnt/c/Windows/Fonts")
        path = windows_fonts / filename
        if not path.is_file():
            return FONT
    font = TTFont(f"RAPIDSF9{role}", str(path))
    pdfmetrics.registerFont(font)
    return font


def overlay_font(form_type: FormType | None, path: str) -> TTFont:
    if form_type != "sf9":
        return FONT
    parts = path.split(".")
    is_term_grade = (
        len(parts) >= 2 and parts[-2] == "term_grades"
        or len(parts) == 3 and parts[0] == "grades" and parts[-1] == "grade"
    )
    return sf9_font("ARIAL" if is_term_grade or parts[-1] == "general_average" else "BOOKMAN")


class FormUploadBudgetRoute(APIRoute):
    def get_route_handler(self):
        handler = super().get_route_handler()
        if "POST" not in self.methods:
            return handler

        async def bounded_upload(request: Request):
            def too_large() -> HTTPException:
                return HTTPException(413, "The template upload exceeds the request budget.")

            length = request.headers.get("content-length", "")
            if length.isascii() and length.isdecimal():
                if len(length) > 10 or int(length) > MAX_UPLOAD_REQUEST_BYTES:
                    raise too_large()

            # FastAPI parses multipart before the handler, so enforce the limit even on chunked requests.
            received = 0

            async def receive():
                nonlocal received
                message = await request.receive()
                received += len(message.get("body", b""))
                if received > MAX_UPLOAD_REQUEST_BYTES:
                    raise too_large()
                return message

            return await handler(Request(request.scope, receive))

        return bounded_upload


router = APIRouter(prefix="/forms", tags=["forms"], route_class=FormUploadBudgetRoute)


class FormTemplate(Base):
    __tablename__ = "form_templates"

    form_type: Mapped[str] = mapped_column(String(4), primary_key=True)
    pdf: Mapped[bytes] = mapped_column(LargeBinary)
    mapping: Mapped[dict] = mapped_column(JSON)
    page_count: Mapped[int]
    updated_at: Mapped[str] = mapped_column(String(32))


class TemplateStatus(BaseModel):
    configured: bool
    page_count: int | None = None
    updated_at: str | None = None


class OverlayField(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, allow_inf_nan=False)

    path: Annotated[
        str, Field(max_length=180, pattern=r"^[a-zA-Z0-9_][a-zA-Z0-9_-]*(\.[a-zA-Z0-9_][a-zA-Z0-9_-]*)*$")
    ]
    page: Annotated[int, Field(ge=1, le=MAX_TEMPLATE_PAGES)]
    x: Annotated[float, Field(ge=0)]
    y: Annotated[float, Field(ge=0)]
    font_size: Annotated[float, Field(ge=MIN_FONT_SIZE, le=36)] = 9
    max_width: Annotated[float, Field(gt=0)] | None = None
    align: Literal["left", "center", "right"] = "left"


class TemplateMapping(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    fields: Annotated[list[OverlayField], Field(min_length=1, max_length=MAX_FIELDS)]


@dataclass(frozen=True)
class BuiltInTemplate:
    pdf: bytes
    mapping: TemplateMapping
    page_count: int


class TemplateError(ValueError):
    pass


class FieldRenderError(ValueError):
    pass


class PdfBudgetExceeded(ValueError):
    pass


class PdfResponse(Response):
    media_type = "application/pdf"


@dataclass(frozen=True)
class PrintPage:
    width: float
    height: float
    overlay_transform: tuple[float, float, float, float, float, float]


class BoundedPdfBuffer(BytesIO):
    def __init__(self, budget: int):
        super().__init__()
        self.budget = budget

    def write(self, data: bytes) -> int:
        if self.tell() + len(data) > self.budget:
            raise PdfBudgetExceeded
        return super().write(data)


def print_page(page) -> PrintPage:
    media = page.mediabox
    crop = page.cropbox
    boxes = tuple(float(value) for value in (*media, *crop))
    if not all(isfinite(value) and abs(value) <= 14400 for value in boxes):
        raise TemplateError("The PDF has invalid page boundaries.")
    if page.user_unit != 1:
        raise TemplateError("Re-export as a PDF with standard 72-point inches.")
    left = max(boxes[0], boxes[4])
    bottom = max(boxes[1], boxes[5])
    right = min(boxes[2], boxes[6])
    top = min(boxes[3], boxes[7])
    width, height = right - left, top - bottom
    if not (36 <= width <= 2880 and 36 <= height <= 2880):
        raise TemplateError("The PDF has unsupported paper dimensions.")
    rotation = page.rotation % 360
    # Map upright crop-box coordinates back onto the original, unrotated page.
    if rotation == 0:
        return PrintPage(width, height, (1, 0, 0, 1, left, bottom))
    if rotation == 90:
        return PrintPage(height, width, (0, 1, -1, 0, right, bottom))
    if rotation == 180:
        return PrintPage(width, height, (-1, 0, 0, -1, right, top))
    if rotation == 270:
        return PrintPage(height, width, (0, -1, 1, 0, left, top))
    raise TemplateError("The PDF has unsupported page rotation.")


def page_content_size(page) -> int:
    if "/Contents" not in page or isinstance(page["/Contents"], NullObject):
        return 0
    contents = page["/Contents"]
    streams = contents if isinstance(contents, ArrayObject) else [contents]
    decoded_size = 0
    for reference in streams:
        stream = reference.get_object()
        if not isinstance(stream, StreamObject):
            raise TemplateError("The PDF has invalid page contents.")
        filters = stream["/Filter"] if "/Filter" in stream else []
        if not isinstance(filters, (list, tuple)):
            filters = [filters]
        if len(filters) > 3 or any(str(value.get_object()) not in PAGE_CONTENT_FILTERS for value in filters):
            raise TemplateError("The PDF uses unsupported page content encoding. Re-export a flat PDF.")
        decoded_size += len(stream.get_data())
        if decoded_size > MAX_PAGE_CONTENT:
            raise TemplateError("The PDF page contents are too complex. Re-export a simpler blank PDF.")
    return decoded_size


def read_template(pdf: bytes, *, check_static: bool = False) -> tuple[PdfReader, list[PrintPage], int]:
    if not pdf.startswith(b"%PDF-"):
        raise TemplateError("Upload an exported PDF file.")
    reader = PdfReader(BytesIO(pdf), strict=True)
    if reader.is_encrypted:
        raise TemplateError("Upload an unencrypted PDF with no password protection.")
    if int(reader.root_object["/Pages"]["/Count"]) > MAX_TEMPLATE_PAGES:
        raise TemplateError(f"The PDF must contain between 1 and {MAX_TEMPLATE_PAGES} pages.")
    if not 1 <= len(reader.pages) <= MAX_TEMPLATE_PAGES:
        raise TemplateError(f"The PDF must contain between 1 and {MAX_TEMPLATE_PAGES} pages.")
    if check_static:
        require_static_pdf(reader)
    layouts = []
    decoded_content = 0
    for page in reader.pages:
        layouts.append(print_page(page))
        decoded_content += page_content_size(page)
        if decoded_content > MAX_DOCUMENT_CONTENT:
            raise TemplateError("The PDF page contents are too complex. Re-export a simpler blank PDF.")
    return reader, layouts, decoded_content


def require_static_pdf(reader: PdfReader) -> None:
    catalog = reader.root_object
    if any(key in catalog for key in ("/AcroForm", "/OpenAction", "/AA", "/AF")):
        raise TemplateError("Export a flat PDF without forms, scripts, or attachments.")
    if "/OCProperties" in catalog:
        raise TemplateError("Export a flat PDF without optional layers.")
    names = catalog["/Names"] if "/Names" in catalog else {}
    if "/JavaScript" in names or "/EmbeddedFiles" in names:
        raise TemplateError("Export a flat PDF without forms, scripts, or attachments.")

    objects = []
    for page in reader.pages:
        if page.get("/AA") is not None or ("/Annots" in page and page["/Annots"]):
            raise TemplateError("Export a flat PDF without links, comments, or interactive fields.")
        objects.extend((page.raw_get(key), 0) for key in STATIC_PAGE_KEYS if key in page)

    # Copy only the printable page graph and reject unsafe dependencies in that graph.
    checked: set[IndirectObject] = set()
    visited = 0
    while objects:
        value, depth = objects.pop()
        visited += 1
        if visited > 100_000 or depth > 64:
            raise TemplateError("The PDF resource structure is too complex. Re-export the blank PDF.")
        if isinstance(value, IndirectObject):
            if value in checked:
                continue
            checked.add(value)
            value = value.get_object()
        if isinstance(value, DictionaryObject):
            if (
                any(key in value for key in ("/AA", "/JS", "/AF", "/OpenAction"))
                or value.get("/Type") in ("/Action", "/Filespec", "/EmbeddedFile")
                or (isinstance(value, StreamObject) and ("/F" in value or "/Ref" in value))
            ):
                raise TemplateError("Export a flat PDF without external content, scripts, or attachments.")
            objects.extend((item, depth + 1) for item in value.values())
        elif isinstance(value, ArrayObject):
            objects.extend((item, depth + 1) for item in value)


def field_width(field: OverlayField, page: PrintPage) -> float:
    if field.align == "left":
        available = page.width - field.x
    elif field.align == "right":
        available = field.x
    else:
        available = 2 * min(field.x, page.width - field.x)
    return field.max_width if field.max_width is not None else available


def validate_fields(mapping: TemplateMapping, layouts: list[PrintPage]) -> None:
    for index, field in enumerate(mapping.fields, 1):
        if field.page > len(layouts):
            raise TemplateError(f"Mapping field {index} refers to a page that does not exist.")
        page = layouts[field.page - 1]
        width = field_width(field, page)
        left = field.x - {"left": 0, "center": 0.5, "right": 1}[field.align] * width
        if (
            width <= 0 or left < -1e-6 or left + width > page.width + 1e-6
            or field.y < field.font_size * 0.25 or field.y + field.font_size > page.height
        ):
            raise TemplateError(f"Mapping field {index} does not fit within the visible page.")


def prepare_template(pdf: bytes, mapping: TemplateMapping) -> tuple[bytes, int]:
    try:
        reader, layouts, _ = read_template(pdf, check_static=True)
        validate_fields(mapping, layouts)
        writer = PdfWriter()
        for page in reader.pages:
            writer.add_page(page, excluded_keys=set(page.keys()) - STATIC_PAGE_KEYS)
        buffer = BoundedPdfBuffer(MAX_TEMPLATE_BYTES)
        writer.write(buffer)
    except TemplateError:
        raise
    except PdfBudgetExceeded:
        raise TemplateError("The processed PDF exceeds 5 MiB. Re-export a smaller blank PDF.") from None
    except PDF_ERRORS:
        raise TemplateError("The PDF could not be read. Re-export a valid blank PDF.") from None
    return buffer.getvalue(), len(layouts)


def lookup(data: Mapping, path: str):
    value = data
    for part in path.split("."):
        if isinstance(value, Mapping) and part in value:
            value = value[part]
        elif isinstance(value, (list, tuple)) and part.isascii() and part.isdecimal() and len(part) <= 6:
            index = int(part)
            if index >= len(value):
                return None
            value = value[index]
        else:
            return None
        if value is AMBIGUOUS_SUBJECT:
            return value
    return value


def field_text(data: Mapping, field: OverlayField, index: int, font: TTFont) -> str:
    value = lookup(data, field.path)
    if value is AMBIGUOUS_SUBJECT:
        raise FieldRenderError(f"Mapping field {index} matches multiple subjects. Use an indexed grade path or resolve the subject names.")
    if value is None:
        return ""
    if isinstance(value, bool):
        return "Yes" if value else "No"
    if not isinstance(value, (str, int, float, Decimal)):
        raise FieldRenderError(f"Mapping field {index} must point to a single value.")
    if isinstance(value, (float, Decimal)):
        raw = format(Decimal(str(value)).normalize(), "f")
    else:
        raw = unicodedata.normalize("NFC", str(value))
    if len(raw) > MAX_FIELD_TEXT:
        raise FieldRenderError(f"The value for mapping field {index} is too long to print.")
    text = " ".join(raw.split())
    if any(ord(character) not in font.face.charToGlyph for character in text):
        raise FieldRenderError(f"The value for mapping field {index} contains characters the PDF font cannot print.")
    return text


def subject_key(subject: str) -> str:
    ascii_name = unicodedata.normalize("NFKD", subject).encode("ascii", "ignore").decode("ascii")
    return re.sub(r"[^a-z0-9]+", "_", ascii_name.lower()).strip("_")


def record_view(detail: dict) -> dict:
    # Keep academic paths available while providing stable named paths for fixed PDF rows.
    student = {"name": detail["full_name"], **detail["student"]}
    enrollment = {
        key: detail[key] for key in (
            "id", "status", "locked", "start_term", "grade_level", "school_year", "section_name",
            "general_average", "promotion_eligible",
        )
    }

    subject_rows: dict[str, dict] = {}
    for row in detail["grades"]:
        name = row["subject"]
        subject = subject_rows.setdefault(name.casefold(), {"subject": name, "term_grades": {}})
        subject["term_grades"][str(row["term"])] = row["grade"]
    for row in detail["finals"]:
        name = row["subject"]
        subject = subject_rows.setdefault(name.casefold(), {"subject": name, "term_grades": {}})
        subject["final_grade"] = row["grade"]
    subjects: dict = {}
    for subject in subject_rows.values():
        key = subject_key(subject["subject"])
        if key:
            subjects[key] = AMBIGUOUS_SUBJECT if key in subjects else subject

    attendance_keys = ("school_days", "days_present", "days_absent")
    attendance_by_month = {str(row["month"]): row for row in detail.get("monthly_attendance", [])}
    attendance_by_term: dict[str, dict] = {}
    for row in attendance_by_month.values():
        term = str(row["term"])
        totals = attendance_by_term.setdefault(term, {"term": row["term"], **dict.fromkeys(attendance_keys, 0)})
        for key in attendance_keys:
            totals[key] += row[key]
    attendance_by_term.update((str(row["term"]), row) for row in detail["attendance"])
    attendance_totals = {
        key: sum(row[key] for row in attendance_by_term.values()) for key in attendance_keys
    } if attendance_by_term else {}

    return {
        **detail,
        "student": student,
        "enrollment": enrollment,
        "subjects_by_key": subjects,
        "attendance_by_month": attendance_by_month,
        "attendance_by_term": attendance_by_term,
        "attendance_totals": attendance_totals,
    }


def subject_remarks(record: dict) -> dict[str, str]:
    return {
        key: "Passed" if subject["final_grade"] >= 75 else "Failed"
        for key, subject in record["subjects_by_key"].items()
        if subject is not AMBIGUOUS_SUBJECT and "final_grade" in subject
    }


def history_view(db: Session, history: list[dict], template: FormTemplate | BuiltInTemplate) -> dict:
    if isinstance(template, BuiltInTemplate) and len(history) > SF10_HISTORY_SLOTS:
        raise HTTPException(409, "This learner has more than five locked school years. Use an SF10 template with additional scholastic record sections.")

    # Academic history is ordered oldest to newest; the last entry is the current print context.
    records = []
    for detail in history:
        record = record_view(detail)
        eligible, status = detail["promotion_eligible"], detail["status"]
        promotion = {"completed": "Completed", "promoted": "Promoted", "retained": "Retained"}.get(status)
        if promotion is None and eligible is not None:
            promotion = "Promoted" if eligible else "Retained"
        record["sf10"] = {
            "school": SF10_SCHOOL,
            **_section_signatories(db, detail["section_id"], detail["section"]["adviser_id"]),
            "subject_remarks": subject_remarks(record),
            "promotion_remark": promotion,
        }
        records.append(record)

    latest = records[-1]
    birth_date = latest["student"]["birth_date"]
    grade = latest["grade_level"]
    return {
        **latest,
        "sf10": {
            **latest["sf10"],
            "birth_date": date.fromisoformat(birth_date).strftime("%m/%d/%Y") if birth_date else None,
            "next_grade": grade + 1 if latest["sf10"]["promotion_remark"] == "Promoted" and grade < 10 else None,
            "page_count": template.page_count,
        },
        "history": records,
        "history_by_grade_level": {str(record["grade_level"]): record for record in records},
    }


def sf9_record_view(detail: dict, signatories: dict[str, str | None]) -> dict:
    record = record_view(detail)
    average = detail["general_average"]
    record["sf9"] = {
        "school_year_label": f"School Year {detail['school_year']}",
        **signatories,
        "subject_remarks": subject_remarks(record),
        "average_remark": None if average is None else "Passed" if average >= 75 else "Failed",
    }
    return record


def overlay_page(
    layout: PrintPage, fields: list[tuple[int, OverlayField]], record: Mapping, form_type: FormType | None,
):
    if not fields:
        return None
    stream = BytesIO()
    canvas = Canvas(stream, pagesize=(layout.width, layout.height), pageCompression=1)
    for index, field in fields:
        font = overlay_font(form_type, field.path)
        text = field_text(record, field, index, font)
        if not text:
            continue
        size = float(field.font_size)
        width = pdfmetrics.stringWidth(text, font.fontName, size)
        available = field_width(field, layout)
        if width > available:
            size *= available / width
            if size < MIN_FONT_SIZE:
                raise FieldRenderError(f"The value for mapping field {index} does not fit. Widen its mapping box.")
        canvas.setFont(font.fontName, size)
        draw_text = {
            "left": canvas.drawString,
            "center": canvas.drawCentredString,
            "right": canvas.drawRightString,
        }[field.align]
        draw_text(field.x, field.y, text)
    canvas.showPage()
    canvas.save()
    return PdfReader(stream, strict=True).pages[0]


def render_pdf(
    pdf: bytes, mapping: TemplateMapping, records: Sequence[Mapping], *, form_type: FormType | None = None,
) -> bytes:
    reader, layouts, decoded_content = read_template(pdf)
    validate_fields(mapping, layouts)
    if (
        len(records) > MAX_RECORDS
        or len(records) * len(layouts) > MAX_OUTPUT_PAGES
        or len(records) * decoded_content > MAX_RENDER_CONTENT
    ):
        raise PdfBudgetExceeded
    fields_by_page: dict[int, list[tuple[int, OverlayField]]] = {}
    for index, field in enumerate(mapping.fields, 1):
        fields_by_page.setdefault(field.page, []).append((index, field))
    writer = PdfWriter()
    writer.pdf_header = reader.pdf_header
    if form_type == "sf10":
        writer.page_layout = "/OneColumn"
    for record in records:
        for index, original_page in enumerate(reader.pages):
            layout = layouts[index]
            overlay = overlay_page(layout, fields_by_page.get(index + 1, []), record, form_type)
            if overlay is None:
                writer.add_page(original_page)
                continue
            # Use a detached page so merging cannot overwrite content shared by other copies.
            page = PageObject()
            page.update(original_page)
            page.merge_transformed_page(overlay, layout.overlay_transform, expand=False)
            writer.add_page(page).compress_content_streams()
    buffer = BoundedPdfBuffer(MAX_OUTPUT_BYTES)
    writer.write(buffer)
    return buffer.getvalue()


@cache
def built_in_template(form_type: FormType) -> BuiltInTemplate:
    pdf = (FORM_ASSETS / f"{form_type}.pdf").read_bytes()
    mapping = TemplateMapping.model_validate_json((FORM_ASSETS / f"{form_type}.json").read_bytes())
    _, layouts, _ = read_template(pdf)
    validate_fields(mapping, layouts)
    return BuiltInTemplate(pdf, mapping, len(layouts))


def get_template(db: Session, form_type: FormType) -> FormTemplate | BuiltInTemplate:
    template = db.get(FormTemplate, form_type)
    return template if template is not None else built_in_template(form_type)


def pdf_download(
    template: FormTemplate | BuiltInTemplate, records: Sequence[Mapping], filename: str, *, form_type: FormType | None = None,
) -> Response:
    try:
        mapping = template.mapping if isinstance(template, BuiltInTemplate) else TemplateMapping.model_validate(template.mapping)
        result = render_pdf(template.pdf, mapping, records, form_type=form_type)
    except FieldRenderError as exc:
        raise HTTPException(422, str(exc)) from None
    except PdfBudgetExceeded:
        raise HTTPException(413, "This download exceeds the PDF size or page budget. Download smaller groups or individual forms.") from None
    except PDF_ERRORS:
        raise HTTPException(409, "The configured template could not be rendered. Ask an administrator to re-upload it.") from None
    return PdfResponse(
        result,
        headers={
            "Content-Disposition": f'attachment; filename="{filename}"',
            "Cache-Control": "no-store",
            "X-Content-Type-Options": "nosniff",
        },
    )


@router.get("/templates", response_model=dict[FormType, TemplateStatus])
def template_status(db: Database, _user: Staff):
    status = {
        form_type: TemplateStatus(configured=True, page_count=built_in_template(form_type).page_count)
        for form_type in FORM_LABELS
    }
    for form_type, page_count, updated_at in db.execute(
        select(FormTemplate.form_type, FormTemplate.page_count, FormTemplate.updated_at)
    ):
        if form_type in status:
            status[form_type] = TemplateStatus(configured=True, page_count=page_count, updated_at=updated_at)
    return status


@router.post("/templates/{form_type}", response_model=TemplateStatus)
def upload_template(
    form_type: FormType,
    db: Database,
    _user: Registrar,
    template: Annotated[UploadFile, File()],
    mapping: Annotated[str, Form()],
):
    if len(mapping.encode("utf-8")) > MAX_MAPPING_BYTES:
        raise HTTPException(413, "The JSON mapping must not exceed 128 KiB.")
    try:
        layout = TemplateMapping.model_validate_json(mapping)
    except ValidationError as exc:
        first = exc.errors(include_url=False, include_context=False, include_input=False)[0]
        known_keys = {"fields", *OverlayField.model_fields}
        location = ".".join(str(item) for item in first["loc"] if isinstance(item, int) or item in known_keys)
        message = first["msg"] if first["type"] != "json_invalid" else "Expected a JSON object with a fields array."
        raise HTTPException(422, f"Invalid mapping{f' ({location})' if location else ''}: {message}") from None

    pdf = template.file.read(MAX_TEMPLATE_BYTES + 1)
    if len(pdf) > MAX_TEMPLATE_BYTES:
        raise HTTPException(413, "The PDF template must not exceed 5 MiB.")
    try:
        printable_pdf, page_count = prepare_template(pdf, layout)
    except TemplateError as exc:
        raise HTTPException(422, str(exc)) from None

    updated_at = datetime.now(timezone.utc).isoformat(timespec="seconds")
    insert = postgresql_insert if db.get_bind().dialect.name == "postgresql" else sqlite_insert
    values = {
        "pdf": printable_pdf, "mapping": layout.model_dump(), "page_count": page_count, "updated_at": updated_at,
    }
    db.execute(insert(FormTemplate).values(form_type=form_type, **values).on_conflict_do_update(
        index_elements=[FormTemplate.form_type], set_=values,
    ))
    db.commit()
    return TemplateStatus(configured=True, page_count=page_count, updated_at=updated_at)


@router.get("/sf9/{enrollment_id}", response_class=PdfResponse, response_model=None)
def download_sf9(enrollment_id: RecordId, db: Database, user: Staff):
    enrollment = academic.get_enrollment_for_user(db, user, enrollment_id)
    template = get_template(db, "sf9")
    detail = academic.enrollment_detail(db, enrollment)
    signatories = _section_signatories(db, enrollment.section_id, detail["section"]["adviser_id"])
    record = sf9_record_view(detail, signatories)
    return pdf_download(template, [record], "RAPID-SF9.pdf", form_type="sf9")


def _section_signatories(db: Session, section_id: int, adviser_id: int | None) -> dict[str, str | None]:
    stored = db.get(academic.SectionSf9Signatories, section_id)
    adviser_name = stored.adviser_name if stored is not None else None
    if not adviser_name and adviser_id is not None:
        adviser = db.get(User, adviser_id)
        adviser_name = adviser.name if adviser else None
    return {
        "school_head_name": stored.school_head_name if stored is not None else None,
        "adviser_name": adviser_name,
    }


@router.get("/sf10/{lrn}", response_class=PdfResponse, response_model=None)
def download_sf10(lrn: LearnerReference, db: Database, _user: Registrar):
    return sf10_document(db, lrn)


def sf10_document(db: Session, lrn: str, *, review_year: str | None = None) -> Response:
    history = academic.student_history(db, lrn)
    if not history:
        enrollment, year = academic.Enrollment, academic.SchoolYear
        review = select(enrollment.id).join(year, year.id == enrollment.year_id).where(
            enrollment.lrn == lrn, enrollment.locked.is_(False),
        )
        if review_year:
            review = review.order_by((year.name == review_year).desc())
        enrollment_id = db.scalar(review.order_by(year.start_year.desc()).limit(1))
        raise HTTPException(404, {
            "code": "sf10_no_locked_history",
            "message": "No locked academic history is available for this learner.",
            "enrollment_id": enrollment_id,
        })
    template = get_template(db, "sf10")
    return pdf_download(template, [history_view(db, history, template)], "RAPID-SF10-JHS.pdf", form_type="sf10")


@router.get("/{form_type}/sections/{section_id}", response_class=PdfResponse, response_model=None)
def download_section(form_type: FormType, section_id: RecordId, db: Database, user: Staff):
    if form_type == "sf10":
        require_registrar(user)
    section = academic._section_for_user(db, user, section_id)
    template = get_template(db, form_type)
    enrollment = academic.Enrollment
    student = academic.Student
    rows = db.scalars(
        select(enrollment).join(student, enrollment.lrn == student.lrn)
        .where(enrollment.section_id == section_id)
        .order_by(student.full_name, enrollment.id)
        .limit(MAX_RECORDS + 1)
    ).all()
    if not rows:
        raise HTTPException(404, "This section has no learners to print.")
    if len(rows) > MAX_RECORDS or len(rows) * template.page_count > MAX_OUTPUT_PAGES:
        raise HTTPException(413, "This section exceeds the PDF size or page budget. Download individual forms.")
    if form_type == "sf9":
        signatories = _section_signatories(db, section_id, section.adviser_id)
        records = [sf9_record_view(academic.enrollment_detail(db, row), signatories) for row in rows]
    else:
        histories = [academic.student_history(db, row.lrn) for row in rows]
        missing = sum(not history for history in histories)
        if missing:
            raise HTTPException(409, f"{missing} section learner(s) have no locked academic history. Lock their records before downloading the batch.")
        records = [history_view(db, history, template) for history in histories]
    return pdf_download(template, records, f"RAPID-{FORM_LABELS[form_type]}-section-{section_id}.pdf", form_type=form_type)
