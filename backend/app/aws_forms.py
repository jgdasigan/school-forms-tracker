from datetime import datetime, timezone
from functools import lru_cache
from typing import Annotated

from fastapi import APIRouter, Form, HTTPException, UploadFile

from . import aws_staff
from .aws_academic import Store
from .aws_files import file_store
from .aws_transfers import read_staff_upload
from .aws_workspace import Registrar, Staff, StaffIdentity, records_table
from .form_documents import (
    FORM_LABELS, MAX_OUTPUT_PAGES, MAX_RECORDS, MAX_TEMPLATE_BYTES, PDF_ERRORS, TEMPLATE_TYPES,
    BuiltInTemplate, CustomTemplate, FieldRenderError, FormType, FormUploadBudgetRoute, LearnerReference,
    PdfBudgetExceeded, RecordId, TemplateError, TemplateMapping, TemplateStatus, TemplateType, built_in_template,
    built_in_template_preview, history_record_view, prepare_template, render_pdf, sf9_record_view, upload_template_mapping,
)

router = APIRouter(prefix="/forms", tags=["forms"], route_class=FormUploadBudgetRoute)
PDF_TYPE = "application/pdf"
TEMPLATE_PARTITION = "FORM_TEMPLATES"


def template_key(form_type: TemplateType) -> dict:
    return {"pk": TEMPLATE_PARTITION, "sk": form_type}


def template_data(form_type: TemplateType) -> dict | None:
    return records_table().get_item(Key=template_key(form_type), ConsistentRead=True).get("Item")


@lru_cache(maxsize=2)
def _template_pdf(bucket: str, key: str) -> bytes:
    # Each upload has a new object key, so cached bytes cannot hide a replacement.
    stream = file_store().client.get_object(Bucket=bucket, Key=key)["Body"]
    try:
        pdf = stream.read(MAX_TEMPLATE_BYTES + 1)
    finally:
        stream.close()
    if len(pdf) > MAX_TEMPLATE_BYTES:
        raise HTTPException(409, "The configured template is too large. Ask an administrator to re-upload it.")
    return pdf


def get_template(form_type: FormType) -> BuiltInTemplate:
    item = template_data(form_type)
    if item is None:
        return built_in_template(form_type)
    pdf = _template_pdf(file_store().bucket, item["pdf_key"])
    return CustomTemplate(pdf, TemplateMapping.model_validate_json(item["mapping_json"]), int(item["page_count"]))


def render_document(template: BuiltInTemplate, records: list[dict], form_type: FormType) -> bytes:
    try:
        return render_pdf(template.pdf, template.mapping, records, form_type=form_type)
    except FieldRenderError as error:
        raise HTTPException(422, str(error)) from None
    except PdfBudgetExceeded:
        raise HTTPException(413, "This download exceeds the PDF size or page budget. Download smaller groups or individual forms.") from None
    except PDF_ERRORS:
        raise HTTPException(409, "The configured template could not be rendered. Ask an administrator to re-upload it.") from None


def temporary_pdf(pdf: bytes, filename: str, *, inline: bool = False) -> dict[str, str]:
    files = file_store()
    key = files.store_generated(pdf, PDF_TYPE, temporary=True)
    return {"url": files.download_url(key, filename, inline=inline)}


def section_signatories(store: Store):
    names: dict[str, str] | None = None
    resolved: dict[int, dict] = {}

    def resolve(detail: dict) -> dict:
        nonlocal names
        section_id = detail["section_id"]
        if section_id in resolved:
            return resolved[section_id]
        stored = store.signatories(section_id)
        adviser_name = stored.get("adviser_name")
        adviser_id = detail["section"].get("adviser_id")
        if not adviser_name and adviser_id is not None:
            if names is None:
                names = {staff.id: staff.name for staff in aws_staff.directory()}
            adviser_name = names.get(adviser_id)
        resolved[section_id] = {"adviser_name": adviser_name, "school_head_name": stored.get("school_head_name")}
        return resolved[section_id]

    return resolve


def sf10_bytes(
    store: Store, lrn: str, *, review_year: str | None = None, staff: StaffIdentity | None = None,
) -> bytes:
    history = store.student_history(lrn, staff=staff)
    if not history:
        if staff is not None and staff.role == "adviser":
            raise HTTPException(404, "No locked academic history is available in your assigned sections.")
        candidates = [entry for entry in store.enrollments_for_lrn(lrn) if not entry["locked"]]
        preferred = None
        if review_year and (start := review_year.split("-", 1)[0]).isdigit():
            preferred = int(start)
        newest = max(candidates, key=lambda entry: (entry["year_id"] == preferred, entry["year_id"]), default=None)
        raise HTTPException(404, {
            "code": "sf10_no_locked_history",
            "message": "No locked academic history is available for this learner.",
            "enrollment_id": newest["id"] if newest else None,
        })
    template = get_template("sf10")
    record = history_record_view(history, template, section_signatories(store))
    return render_document(template, [record], "sf10")


@router.get("/templates", response_model=dict[TemplateType, TemplateStatus])
def template_status(_staff: Staff):
    rows = records_table().query(
        KeyConditionExpression="pk = :partition", ExpressionAttributeValues={":partition": TEMPLATE_PARTITION},
        ConsistentRead=True,
    )
    templates = {row["sk"]: row for row in rows["Items"]}
    statuses = {}
    for form_type in TEMPLATE_TYPES:
        item = templates.get(form_type)
        statuses[form_type] = TemplateStatus(
            configured=True,
            page_count=int(item["page_count"]) if item else built_in_template_preview(form_type)[1],
            updated_at=item["updated_at"] if item else None,
        )
    return statuses


@router.get("/templates/{form_type}/preview")
def preview_template(form_type: TemplateType, _staff: Staff):
    files = file_store()
    if item := template_data(form_type):
        return {"url": files.download_url(item["pdf_key"], f"{form_type}.pdf", inline=True)}
    return temporary_pdf(built_in_template_preview(form_type)[0], f"{form_type}.pdf", inline=True)


@router.post("/templates/{form_type}", response_model=TemplateStatus)
def upload_template(
    form_type: TemplateType,
    staff: Registrar,
    template: Annotated[str | UploadFile, Form()],
    mapping: Annotated[str | None, Form()] = None,
):
    layout = upload_template_mapping(form_type, mapping)
    if isinstance(template, str):
        pdf = read_staff_upload(staff, template, "template").checked.data
    else:
        pdf = template.file.read(MAX_TEMPLATE_BYTES + 1)
    if len(pdf) > MAX_TEMPLATE_BYTES:
        raise HTTPException(413, "The PDF template must not exceed 5 MiB.")
    try:
        printable_pdf, page_count = prepare_template(pdf, layout)
    except TemplateError as error:
        raise HTTPException(422, str(error)) from None
    updated_at = datetime.now(timezone.utc).isoformat(timespec="seconds")
    pdf_key = file_store().store_generated(printable_pdf, PDF_TYPE)
    records_table().put_item(Item=template_key(form_type) | {
        "pdf_key": pdf_key, "mapping_json": layout.model_dump_json() if layout else "{}",
        "page_count": page_count, "updated_at": updated_at,
    })
    return TemplateStatus(configured=True, page_count=page_count, updated_at=updated_at)


@router.get("/sf9/{enrollment_id}")
def download_sf9(enrollment_id: RecordId, staff: Staff, store: Store):
    enrollment = store.enrollment_for(staff, enrollment_id)
    detail = store.enrollment_detail(enrollment, include_next_enrollment=False)
    record = sf9_record_view(detail, section_signatories(store)(detail))
    return temporary_pdf(render_document(get_template("sf9"), [record], "sf9"), "SMART-SF9.pdf")


@router.get("/sf10/{lrn}")
def download_sf10(lrn: LearnerReference, staff: Staff, store: Store):
    return temporary_pdf(sf10_bytes(store, lrn, staff=staff), "SMART-SF10-JHS.pdf")


@router.get("/{form_type}/sections/{section_id}")
def download_section(form_type: FormType, section_id: RecordId, staff: Staff, store: Store):
    section = store.section_for(staff, section_id)
    template = get_template(form_type)
    rows = store.class_records(section_id)
    if not rows:
        raise HTTPException(404, "This section has no learners to print.")
    if len(rows) > MAX_RECORDS or len(rows) * template.page_count > MAX_OUTPUT_PAGES:
        raise HTTPException(413, "This section exceeds the PDF size or page budget. Download individual forms.")
    signatories = section_signatories(store)
    if form_type == "sf9":
        year = store.year(section["year_id"])
        records = []
        for enrollment, student in rows:
            detail = store.enrollment_detail(
                enrollment, student=student, section=section, year=year, include_next_enrollment=False,
            )
            records.append(sf9_record_view(detail, signatories(detail)))
    else:
        histories = store.class_form_histories((student for _, student in rows), staff)
        missing = sum(not history for history in histories)
        if missing:
            if staff.role == "adviser":
                raise HTTPException(409, f"{missing} section learner(s) have no locked history in your assigned sections. Ask a registrar to review their records.")
            raise HTTPException(409, f"{missing} section learner(s) have no locked academic history. Lock their records before downloading the batch.")
        records = [history_record_view(history, template, signatories) for history in histories]
    return temporary_pdf(render_document(template, records, form_type), f"SMART-{FORM_LABELS[form_type]}-section-{section_id}.pdf")
