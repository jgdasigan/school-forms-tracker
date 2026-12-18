from __future__ import annotations

from collections.abc import Mapping, Sequence
from datetime import datetime, timezone
from typing import Annotated

from fastapi import APIRouter, Depends, File, Form, HTTPException, Response, UploadFile
from sqlalchemy import JSON, LargeBinary, String, select
from sqlalchemy.dialects.postgresql import insert as postgresql_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.orm import Mapped, Session, mapped_column

from . import academic
from .auth import User, current_user, require_registrar
from .db import Base, get_db
from .form_documents import (
    FORM_LABELS, MAX_OUTPUT_PAGES, MAX_RECORDS, MAX_TEMPLATE_BYTES, PDF_ERRORS, TEMPLATE_TYPES,
    BuiltInTemplate, CustomTemplate, FieldRenderError, FormType, FormUploadBudgetRoute, LearnerReference, OverlayField,
    PdfBudgetExceeded, PdfResponse, RecordId, TemplateError, TemplateMapping, TemplateStatus, TemplateType,
    built_in_template, built_in_template_preview, history_record_view, prepare_template, record_view, render_pdf,
    sf9_record_view, upload_template_mapping,
)

Database = Annotated[Session, Depends(get_db)]
Staff = Annotated[User, Depends(current_user)]
Registrar = Annotated[User, Depends(require_registrar)]


def history_view(db: Session, history: list[dict], template: FormTemplate | BuiltInTemplate) -> dict:
    if isinstance(template, FormTemplate):
        template = CustomTemplate(template.pdf, TemplateMapping.model_validate(template.mapping), template.page_count)
    return history_record_view(
        history, template,
        lambda detail: _section_signatories(db, detail["section_id"], detail["section"]["adviser_id"]),
    )


router = APIRouter(prefix="/forms", tags=["forms"], route_class=FormUploadBudgetRoute)


class FormTemplate(Base):
    __tablename__ = "form_templates"

    form_type: Mapped[str] = mapped_column(String(4), primary_key=True)
    pdf: Mapped[bytes] = mapped_column(LargeBinary)
    mapping: Mapped[dict] = mapped_column(JSON)
    page_count: Mapped[int]
    updated_at: Mapped[str] = mapped_column(String(32))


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


@router.get("/templates", response_model=dict[TemplateType, TemplateStatus])
def template_status(db: Database, _user: Staff):
    status = {
        form_type: TemplateStatus(configured=True, page_count=built_in_template_preview(form_type)[1])
        for form_type in TEMPLATE_TYPES
    }
    for form_type, page_count, updated_at in db.execute(
        select(FormTemplate.form_type, FormTemplate.page_count, FormTemplate.updated_at)
    ):
        if form_type in status:
            status[form_type] = TemplateStatus(configured=True, page_count=page_count, updated_at=updated_at)
    return status


@router.get("/templates/{form_type}/preview", response_class=PdfResponse, response_model=None)
def preview_template(form_type: TemplateType, db: Database, _user: Staff):
    template = db.get(FormTemplate, form_type)
    return PdfResponse(
        template.pdf if template else built_in_template_preview(form_type)[0],
        headers={"Cache-Control": "no-store", "X-Content-Type-Options": "nosniff"},
    )


@router.post("/templates/{form_type}", response_model=TemplateStatus)
def upload_template(
    form_type: TemplateType,
    db: Database,
    _user: Registrar,
    template: Annotated[UploadFile, File()],
    mapping: Annotated[str | None, Form()] = None,
):
    layout = upload_template_mapping(form_type, mapping)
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
        "pdf": printable_pdf, "mapping": layout.model_dump() if layout else {}, "page_count": page_count,
        "updated_at": updated_at,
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
    return pdf_download(template, [record], "SMART-SF9.pdf", form_type="sf9")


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
def download_sf10(lrn: LearnerReference, db: Database, user: Staff):
    return sf10_document(db, lrn, adviser_id=user.id if user.role == "adviser" else None)


def sf10_document(db: Session, lrn: str, *, review_year: str | None = None, adviser_id: int | None = None) -> Response:
    history = academic.student_history(db, lrn, adviser_id=adviser_id)
    if not history:
        if adviser_id is not None:
            raise HTTPException(404, "No locked academic history is available in your assigned sections.")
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
    return pdf_download(template, [history_view(db, history, template)], "SMART-SF10-JHS.pdf", form_type="sf10")


@router.get("/{form_type}/sections/{section_id}", response_class=PdfResponse, response_model=None)
def download_section(form_type: FormType, section_id: RecordId, db: Database, user: Staff):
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
        adviser_id = user.id if user.role == "adviser" else None
        histories = [academic.student_history(db, row.lrn, adviser_id=adviser_id) for row in rows]
        missing = sum(not history for history in histories)
        if missing:
            if adviser_id is not None:
                raise HTTPException(409, f"{missing} section learner(s) have no locked history in your assigned sections. Ask a registrar to review their records.")
            raise HTTPException(409, f"{missing} section learner(s) have no locked academic history. Lock their records before downloading the batch.")
        records = [history_view(db, history, template) for history in histories]
    return pdf_download(template, records, f"SMART-{FORM_LABELS[form_type]}-section-{section_id}.pdf", form_type=form_type)
