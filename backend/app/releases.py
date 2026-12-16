import re
import secrets
from datetime import datetime, timezone
from typing import Annotated, Literal

from email_validator import EmailNotValidError, validate_email
from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Query
from pydantic import BaseModel, ConfigDict, StringConstraints, computed_field, field_serializer, field_validator
from sqlalchemy import DateTime, ForeignKey, LargeBinary, String, case, func, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Mapped, Session, column_property, mapped_column, undefer

from . import academic, forms
from .auth import User, require_registrar
from .db import Base, get_db
from .release_mail import send_status_email, smtp_settings

router = APIRouter(tags=["SF10 releases"])
Status = Literal["Pending", "Processing", "Ready for Release", "Released", "On Hold", "Rejected"]
Text = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=160)]
REFERENCE_ALPHABET = "0123456789ABCDEFGHJKMNPQRSTVWXYZ"
LEGACY_REFERENCE_PREFIX = "RPD"
transitions: dict[Status, set[Status]] = {
    "Pending": {"Processing", "On Hold"},
    "Processing": {"Ready for Release", "On Hold", "Rejected"},
    "Ready for Release": {"Released", "On Hold"},
    "On Hold": {"Processing"},
    "Released": set(),
    "Rejected": set(),
}


class ReleaseEvent(Base):
    __tablename__ = "release_events"

    id: Mapped[int] = mapped_column(primary_key=True)
    request_id: Mapped[int] = mapped_column(ForeignKey("release_requests.id"), index=True)
    staff_id: Mapped[int | None] = mapped_column(ForeignKey("users.id"))
    staff_name: Mapped[str | None] = mapped_column(String(120))
    status: Mapped[str] = mapped_column(String(24))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    description: Mapped[str | None] = mapped_column(String(1000))


class ReleaseRequest(Base):
    __tablename__ = "release_requests"

    id: Mapped[int] = mapped_column(primary_key=True)
    ticket: Mapped[str] = mapped_column(String(24), unique=True)
    lrn: Mapped[str] = mapped_column(String(12))
    full_name: Mapped[str] = mapped_column(String(160))
    requester_name: Mapped[str | None] = mapped_column(String(160))
    level_requested: Mapped[str] = mapped_column(String(3))
    last_school_year: Mapped[str] = mapped_column(String(9))
    purpose: Mapped[str] = mapped_column(String(500))
    receiving_school: Mapped[str] = mapped_column(String(160))
    source: Mapped[str] = mapped_column(String(16))
    status: Mapped[str] = mapped_column(String(24), index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)
    released_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    released_by: Mapped[int | None] = mapped_column(ForeignKey("users.id"))
    releasing_staff: Mapped[str | None] = mapped_column(String(120))
    recipient: Mapped[str | None] = mapped_column(String(160))
    recipient_contact: Mapped[str | None] = mapped_column(String(254))
    last_updated_at: Mapped[datetime] = column_property(
        func.coalesce(
            select(func.max(ReleaseEvent.created_at))
            .where(ReleaseEvent.request_id == id)
            .correlate_except(ReleaseEvent)
            .scalar_subquery(),
            released_at,
            created_at,
        ),
        deferred=True,
    )


class ReleaseEmailSubscription(Base):
    __tablename__ = "release_email_subscriptions"

    request_id: Mapped[int] = mapped_column(ForeignKey("release_requests.id", ondelete="CASCADE"), primary_key=True)
    email: Mapped[str] = mapped_column(String(254))


class ReleasedDocument(Base):
    __tablename__ = "released_sf10_documents"

    request_id: Mapped[int] = mapped_column(ForeignKey("release_requests.id", ondelete="CASCADE"), primary_key=True)
    access_code: Mapped[str] = mapped_column(String(22))
    pdf: Mapped[bytes] = mapped_column(LargeBinary)


class LearnerReference(BaseModel):
    lrn: Annotated[str, StringConstraints(pattern=r"^[0-9]{12}$")]


class RequestFields(LearnerReference):
    last_school_year: Annotated[str, StringConstraints(strip_whitespace=True, pattern=r"^[0-9]{4}-[0-9]{4}$")]
    purpose: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=500)]
    receiving_school: Text
    level_requested: Literal["JHS"] = "JHS"


class Intake(RequestFields):
    requester_name: Text


class PublicIntake(Intake):
    email: Annotated[str, StringConstraints(strip_whitespace=True, max_length=254)] | None = None

    @field_validator("email")
    @classmethod
    def normalize_email(cls, value: str | None) -> str | None:
        if not value:
            return None
        try:
            return validate_email(value, check_deliverability=False).normalized
        except EmailNotValidError:
            raise ValueError("Enter a valid email address.") from None


class StaffIntake(Intake):
    source: Literal["Walk-in", "Letter"]


class HistoryDescription(BaseModel):
    description: Annotated[str, StringConstraints(strip_whitespace=True, max_length=1000)] | None = None


class StatusUpdate(HistoryDescription):
    status: Status
    recipient: Text | None = None
    recipient_contact: Annotated[str, StringConstraints(strip_whitespace=True, max_length=254)] | None = None

    @field_validator("recipient_contact")
    @classmethod
    def validate_contact(cls, value: str | None) -> str | None:
        if not value:
            return None
        if "@" in value:
            try:
                return validate_email(value, check_deliverability=False).normalized
            except EmailNotValidError:
                pass
        elif re.fullmatch(r"\+?[0-9(). -]+", value) and 7 <= sum(char.isdigit() for char in value) <= 15:
            return value
        raise ValueError("Enter a valid phone number or email address.")


class Receipt(BaseModel):
    ticket: str
    status: Status


class StatusLookup(BaseModel):
    ticket: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=24)]


class DownloadLookup(StatusLookup):
    access_code: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=64)]


class ReleaseDelivery(BaseModel):
    access_code: str


class IntakeOptions(BaseModel):
    email_updates: bool


class LearnerMatch(BaseModel):
    matched: bool


def utc_timestamp(value: datetime | None) -> str | None:
    if value is None:
        return None
    return (value if value.tzinfo else value.replace(tzinfo=timezone.utc)).isoformat()


class RequestProgress(Receipt):
    created_at: datetime
    released_at: datetime | None
    last_updated_at: datetime

    @field_serializer("created_at", "released_at", "last_updated_at")
    def serialize_time(self, value: datetime | None):
        return utc_timestamp(value)


class PublicRequestDetails(RequestProgress):
    lrn_last_four: str
    masked_student_name: str | None
    masked_requester_name: str | None
    pdf_available: bool


class RequestView(RequestFields, RequestProgress):
    model_config = ConfigDict(from_attributes=True)

    id: int
    full_name: str
    requester_name: str | None
    source: str
    releasing_staff: str | None
    recipient: str | None

    @computed_field
    @property
    def allowed_statuses(self) -> list[Status]:
        return sorted(transitions[self.status])


class EventView(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    status: Status
    created_at: datetime
    staff_name: str | None
    description: str | None

    @field_serializer("created_at")
    def serialize_time(self, value: datetime):
        return utc_timestamp(value)


class ReleaseAuditView(BaseModel):
    id: int
    ticket: str
    released_at: datetime
    releasing_staff: str | None
    recipient: str | None
    recipient_contact: str | None
    pdf_available: bool

    @field_serializer("released_at")
    def serialize_time(self, value: datetime):
        return utc_timestamp(value)


def new_reference() -> str:
    while True:
        characters = "".join(secrets.choice(REFERENCE_ALPHABET) for _ in range(8))
        prefix = characters[:3]
        # Reserve RPD so older references can still use their original length in the lookup.
        if prefix != LEGACY_REFERENCE_PREFIX:
            return f"{prefix}-{characters[3:]}"


def intake_learner_name(db: Session, lrn: str) -> str | None:
    return db.scalar(select(academic.Student.full_name).where(academic.Student.lrn == lrn))


def record_intake(
    db: Session, data: Intake, source: str, user: User | None = None, *, email: str | None = None,
) -> ReleaseRequest:
    learner_name = intake_learner_name(db, data.lrn)
    if learner_name is None:
        raise HTTPException(422, {
            "code": "sf10_lrn_not_found",
            "message": "No learner record matches this LRN. Check the number and try again.",
        })
    start, end = map(int, data.last_school_year.split("-"))
    if start < 1900 or end != start + 1:
        raise HTTPException(422, "Last school year must contain consecutive years, such as 2025-2026.")
    now = datetime.now(timezone.utc)
    fields = data.model_dump(exclude={"source", "email"})
    for _ in range(5):
        ticket = new_reference()
        entry = ReleaseRequest(
            **fields, full_name=learner_name, ticket=ticket, source=source, status="Pending", created_at=now,
        )
        db.add(entry)
        try:
            db.flush()
        except IntegrityError:
            db.rollback()
            if db.scalar(select(ReleaseRequest.id).where(ReleaseRequest.ticket == ticket)) is None:
                raise
        else:
            break
    else:
        raise HTTPException(503, "Could not assign a reference number. Please try again.")

    db.add(ReleaseEvent(
        request_id=entry.id, status="Pending", created_at=now,
        staff_id=user.id if user else None, staff_name=user.name if user else None,
    ))
    if email:
        db.add(ReleaseEmailSubscription(request_id=entry.id, email=email))
    db.commit()
    db.refresh(entry)
    return entry


@router.post("/public/requests", response_model=Receipt, status_code=201)
def public_intake(data: PublicIntake, db: Annotated[Session, Depends(get_db)]):
    if data.email and smtp_settings() is None:
        raise HTTPException(422, "Email updates are unavailable. Remove the email address to submit your request.")
    entry = record_intake(db, data, "Online", email=data.email)
    return {"ticket": entry.ticket, "status": entry.status}


@router.get("/public/requests/options", response_model=IntakeOptions)
def public_intake_options():
    return {"email_updates": smtp_settings() is not None}


@router.post("/public/requests/lrn-check")
def check_intake_lrn(data: LearnerReference, db: Annotated[Session, Depends(get_db)]) -> LearnerMatch:
    return LearnerMatch(matched=intake_learner_name(db, data.lrn) is not None)


def mask_person_name(full_name: str | None) -> str | None:
    if not full_name:
        return None
    masked_parts = []
    for part in full_name.split():
        letters = [character for character in part if character.isalpha()]
        initial = letters[0] if len(letters) > 1 else ""
        masked_parts.append(f"{initial}•••")
    return " ".join(masked_parts)


@router.post("/public/requests/status", response_model=PublicRequestDetails)
def public_request_status(data: StatusLookup, db: Annotated[Session, Depends(get_db)]):
    has_pdf = select(ReleasedDocument.request_id).where(ReleasedDocument.request_id == ReleaseRequest.id).exists()
    # Older names were supplied by the requester; do not reveal names pulled from the masterlist.
    legacy_name = case((ReleaseRequest.requester_name.is_(None), ReleaseRequest.full_name))
    details = db.execute(select(
        ReleaseRequest.ticket, ReleaseRequest.status, ReleaseRequest.created_at, ReleaseRequest.released_at,
        func.substr(ReleaseRequest.lrn, 9, 4).label("lrn_last_four"), legacy_name.label("legacy_name"),
        ReleaseRequest.requester_name, ReleaseRequest.last_updated_at, has_pdf.label("pdf_available"),
    ).where(ReleaseRequest.ticket == data.ticket.upper())).one_or_none()
    if details is None:
        raise HTTPException(404, "No request matches that reference number. Check it and try again.")
    return PublicRequestDetails(
        ticket=details.ticket,
        status=details.status,
        created_at=details.created_at,
        released_at=details.released_at,
        lrn_last_four=details.lrn_last_four,
        masked_student_name=mask_person_name(details.legacy_name),
        masked_requester_name=mask_person_name(details.requester_name),
        last_updated_at=details.last_updated_at,
        pdf_available=details.status == "Released" and details.pdf_available,
    )


def released_pdf(pdf: bytes, ticket: str) -> forms.PdfResponse:
    return forms.PdfResponse(pdf, headers={"Content-Disposition": f'attachment; filename="SF10-{ticket}.pdf"'})


@router.post("/public/requests/pdf", response_class=forms.PdfResponse, response_model=None)
def public_request_pdf(data: DownloadLookup, db: Annotated[Session, Depends(get_db)]):
    ticket = data.ticket.upper()
    document = db.execute(
        select(ReleasedDocument.request_id, ReleasedDocument.access_code).join(ReleaseRequest)
        .where(ReleaseRequest.ticket == ticket, ReleaseRequest.status == "Released")
    ).one_or_none()
    if document is None or not secrets.compare_digest(document.access_code.encode(), data.access_code.encode()):
        raise HTTPException(404, "No released SF10 matches that reference and download code. Check the code and try again.")
    pdf = db.scalar(select(ReleasedDocument.pdf).where(ReleasedDocument.request_id == document.request_id))
    if pdf is None:
        raise HTTPException(404, "The released SF10 is no longer available.")
    return released_pdf(pdf, ticket)


@router.post("/requests", response_model=RequestView, status_code=201)
def staff_intake(
    data: StaffIntake,
    db: Annotated[Session, Depends(get_db)],
    user: Annotated[User, Depends(require_registrar)],
):
    return record_intake(db, data, data.source, user)


@router.get("/requests", response_model=list[RequestView])
def queue(
    db: Annotated[Session, Depends(get_db)],
    _user: Annotated[User, Depends(require_registrar)],
    status: Status | None = None,
    offset: Annotated[int, Query(ge=0)] = 0,
    limit: Annotated[int, Query(ge=1, le=100)] = 25,
    q: Annotated[str, Query(max_length=160)] = "",
    order: Literal["oldest", "newest"] = "newest",
):
    query = select(ReleaseRequest).options(undefer(ReleaseRequest.last_updated_at))
    if status:
        query = query.where(ReleaseRequest.status == status)
    if q.strip():
        term = q.strip()
        query = query.where(
            ReleaseRequest.full_name.icontains(term, autoescape=True)
            | ReleaseRequest.lrn.contains(term, autoescape=True)
            | ReleaseRequest.ticket.icontains(term, autoescape=True)
        )
    if order == "oldest":
        query = query.order_by(ReleaseRequest.created_at.asc(), ReleaseRequest.id.asc())
    else:
        query = query.order_by(ReleaseRequest.created_at.desc(), ReleaseRequest.id.desc())
    return db.scalars(query.offset(offset).limit(limit)).all()


@router.get("/release-audit", response_model=list[ReleaseAuditView])
def release_audit(
    db: Annotated[Session, Depends(get_db)],
    _user: Annotated[User, Depends(require_registrar)],
    offset: Annotated[int, Query(ge=0)] = 0,
    limit: Annotated[int, Query(ge=1, le=100)] = 25,
):
    return db.execute(
        select(
            ReleaseRequest.id, ReleaseRequest.ticket, ReleaseRequest.released_at, ReleaseRequest.releasing_staff,
            ReleaseRequest.recipient, ReleaseRequest.recipient_contact,
            select(ReleasedDocument.request_id).where(ReleasedDocument.request_id == ReleaseRequest.id)
            .exists().label("pdf_available"),
        )
        .where(ReleaseRequest.status == "Released", ReleaseRequest.released_at.is_not(None))
        .order_by(ReleaseRequest.released_at.desc(), ReleaseRequest.id.desc())
        .offset(offset).limit(limit)
    ).mappings().all()


@router.get("/release-audit/{request_id}/pdf", response_class=forms.PdfResponse, response_model=None)
def audit_pdf(
    request_id: int,
    db: Annotated[Session, Depends(get_db)],
    _user: Annotated[User, Depends(require_registrar)],
):
    document = db.execute(
        select(ReleasedDocument.pdf, ReleaseRequest.ticket)
        .join(ReleaseRequest, ReleaseRequest.id == ReleasedDocument.request_id)
        .where(ReleaseRequest.id == request_id, ReleaseRequest.status == "Released")
    ).one_or_none()
    if document is None:
        raise HTTPException(404, "No released PDF is available for this request.")
    return released_pdf(document.pdf, document.ticket)


@router.get("/requests/{request_id}/history", response_model=list[EventView])
def request_history(
    request_id: int,
    db: Annotated[Session, Depends(get_db)],
    _user: Annotated[User, Depends(require_registrar)],
):
    if db.get(ReleaseRequest, request_id) is None:
        raise HTTPException(404, "Request not found.")
    return db.scalars(
        select(ReleaseEvent).where(ReleaseEvent.request_id == request_id).order_by(ReleaseEvent.id)
    ).all()


@router.patch("/requests/{request_id}/history/{event_id}", response_model=EventView)
def edit_history_description(
    request_id: int,
    event_id: int,
    data: HistoryDescription,
    db: Annotated[Session, Depends(get_db)],
    _user: Annotated[User, Depends(require_registrar)],
):
    event = db.scalar(
        update(ReleaseEvent)
        .where(ReleaseEvent.id == event_id, ReleaseEvent.request_id == request_id)
        .values(description=data.description or None)
        .returning(ReleaseEvent)
    )
    if event is None:
        raise HTTPException(404, "Timeline entry not found.")
    result = EventView.model_validate(event)
    db.commit()
    return result


@router.delete("/requests/{request_id}/history/{event_id}", response_model=RequestView)
def delete_history_entry(
    request_id: int,
    event_id: int,
    db: Annotated[Session, Depends(get_db)],
    _user: Annotated[User, Depends(require_registrar)],
):
    # Lock the request before reading its history so deletion and status advancement cannot race.
    entry = db.scalar(
        update(ReleaseRequest).where(ReleaseRequest.id == request_id)
        .values(status=ReleaseRequest.status).returning(ReleaseRequest)
    )
    if entry is None:
        raise HTTPException(404, "Request not found.")
    event = db.get(ReleaseEvent, event_id)
    if event is None or event.request_id != request_id:
        raise HTTPException(404, "Timeline entry not found.")
    if event.status in {"Pending", "Released"}:
        raise HTTPException(409, "The original submission and official release cannot be deleted.")

    latest = db.scalar(select(ReleaseEvent.id).where(ReleaseEvent.request_id == request_id)
                       .order_by(ReleaseEvent.id.desc()).limit(1))
    if latest == event_id and entry.status != "Released":
        entry.status = db.scalar(
            select(ReleaseEvent.status).where(ReleaseEvent.request_id == request_id, ReleaseEvent.id < event_id)
            .order_by(ReleaseEvent.id.desc()).limit(1)
        ) or "Pending"
    db.delete(event)
    db.commit()
    return entry


@router.get("/requests/{request_id}/pdf", response_class=forms.PdfResponse, response_model=None)
def request_pdf(
    request_id: int,
    db: Annotated[Session, Depends(get_db)],
    _user: Annotated[User, Depends(require_registrar)],
):
    entry = db.get(ReleaseRequest, request_id)
    if entry is None:
        raise HTTPException(404, "Request not found.")
    if entry.status == "Released":
        pdf = db.scalar(select(ReleasedDocument.pdf).where(ReleasedDocument.request_id == request_id))
        if pdf is not None:
            return released_pdf(pdf, entry.ticket)
    return draft_request_pdf(db, entry)


def draft_request_pdf(db: Session, entry: ReleaseRequest):
    if entry.requester_name is None:
        # Older requests were not matched to the masterlist at intake.
        student = db.get(academic.Student, entry.lrn)
        if student and " ".join(entry.full_name.casefold().split()) != " ".join(student.full_name.casefold().split()):
            raise HTTPException(409, "The request name does not match the learner record. Verify the request before printing.")
    return forms.sf10_document(db, entry.lrn, review_year=entry.last_school_year)


def require_locked_release_grades(db: Session, entry: ReleaseRequest) -> None:
    enrollment, year = academic.Enrollment, academic.SchoolYear
    record = db.execute(
        select(enrollment.id, enrollment.locked)
        .join(year, year.id == enrollment.year_id)
        .where(enrollment.lrn == entry.lrn, year.name == entry.last_school_year)
    ).one_or_none()
    if record is None or not record.locked:
        message = (
            f"No enrollment was found for school year {entry.last_school_year}. Import the learner’s record before releasing."
            if record is None else f"Lock final grades for school year {entry.last_school_year} before releasing the SF10."
        )
        raise HTTPException(409, {
            "code": "sf10_request_grades_not_locked",
            "message": message,
            "enrollment_id": record.id if record is not None else None,
        })


@router.get("/requests/{request_id}/release-readiness", status_code=204)
def check_release_readiness(
    request_id: int,
    db: Annotated[Session, Depends(get_db)],
    _user: Annotated[User, Depends(require_registrar)],
) -> None:
    entry = db.get(ReleaseRequest, request_id)
    if entry is None:
        raise HTTPException(404, "Request not found.")
    if entry.status != "Ready for Release":
        raise HTTPException(409, "This request is not ready for release. Refresh the queue.")
    require_locked_release_grades(db, entry)


def new_released_document(db: Session, entry: ReleaseRequest) -> ReleasedDocument:
    require_locked_release_grades(db, entry)
    return ReleasedDocument(
        request_id=entry.id, access_code=secrets.token_urlsafe(16), pdf=bytes(draft_request_pdf(db, entry).body),
    )


@router.get("/requests/{request_id}/delivery", response_model=ReleaseDelivery | None)
def get_release_delivery(
    request_id: int,
    db: Annotated[Session, Depends(get_db)],
    _user: Annotated[User, Depends(require_registrar)],
):
    entry = db.get(ReleaseRequest, request_id)
    if entry is None:
        raise HTTPException(404, "Request not found.")
    if entry.status != "Released":
        return None
    code = db.scalar(select(ReleasedDocument.access_code).where(ReleasedDocument.request_id == request_id))
    return ReleaseDelivery(access_code=code) if code is not None else None


@router.post("/requests/{request_id}/delivery", response_model=ReleaseDelivery)
def publish_legacy_release(
    request_id: int,
    db: Annotated[Session, Depends(get_db)],
    user: Annotated[User, Depends(require_registrar)],
):
    existing = get_release_delivery(request_id, db, user)
    if existing is not None:
        return existing
    entry = db.get(ReleaseRequest, request_id)
    if entry.status != "Released":
        raise HTTPException(409, "Release the request before publishing its SF10.")
    document = new_released_document(db, entry)
    code = document.access_code
    db.add(document)
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        existing = get_release_delivery(request_id, db, user)
        if existing is None:
            raise
        return existing
    return ReleaseDelivery(access_code=code)


@router.patch("/requests/{request_id}", response_model=RequestView)
def change_status(
    request_id: int,
    data: StatusUpdate,
    background_tasks: BackgroundTasks,
    db: Annotated[Session, Depends(get_db)],
    user: Annotated[User, Depends(require_registrar)],
):
    entry = db.get(ReleaseRequest, request_id)
    if entry is None:
        raise HTTPException(404, "Request not found.")
    if entry.status == data.status and (
        data.status != "Released" or (entry.recipient, entry.recipient_contact) == (data.recipient, data.recipient_contact)
    ):
        return entry
    if data.status not in transitions[entry.status]:
        raise HTTPException(409, f"Cannot move from {entry.status} to {data.status}.")
    now = datetime.now(timezone.utc)
    values = {"status": data.status}
    document = None
    if data.status == "Released":
        if not data.recipient:
            raise HTTPException(422, "Enter the recipient before recording a release.")
        if not data.recipient_contact:
            raise HTTPException(422, "Enter the recipient’s phone number or email address before releasing.")
        document = new_released_document(db, entry)
        values.update(
            released_at=now, released_by=user.id, releasing_staff=user.name,
            recipient=data.recipient, recipient_contact=data.recipient_contact,
        )
    changed = db.execute(
        update(ReleaseRequest)
        .where(ReleaseRequest.id == request_id, ReleaseRequest.status == entry.status)
        .values(**values)
    )
    if changed.rowcount != 1:
        db.rollback()
        raise HTTPException(409, "This request was updated by another staff member. Refresh the queue.")
    if document is not None:
        db.add(document)
    db.add(ReleaseEvent(
        request_id=request_id, staff_id=user.id, staff_name=user.name, status=data.status,
        created_at=now, description=data.description or None,
    ))
    settings = smtp_settings()
    subscription = db.get(ReleaseEmailSubscription, request_id) if settings else None
    address = subscription.email if subscription else None
    db.commit()
    db.refresh(entry)
    if settings and address:
        background_tasks.add_task(send_status_email, settings, address, entry.ticket, data.status)
    return entry
