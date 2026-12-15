import secrets
from datetime import datetime, timezone
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, ConfigDict, StringConstraints, field_serializer
from sqlalchemy import DateTime, ForeignKey, String, select, update
from sqlalchemy.orm import Mapped, Session, mapped_column

from . import academic, forms
from .auth import User, require_registrar
from .db import Base, get_db

router = APIRouter(tags=["SF10 releases"])
Status = Literal["Pending", "Processing", "Ready for Release", "Released", "On Hold"]
Text = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=160)]
transitions: dict[str, set[str]] = {
    "Pending": {"Processing", "On Hold"},
    "Processing": {"Ready for Release", "On Hold"},
    "Ready for Release": {"Released", "On Hold"},
    "On Hold": {"Processing"},
    "Released": set(),
}


class ReleaseRequest(Base):
    __tablename__ = "release_requests"

    id: Mapped[int] = mapped_column(primary_key=True)
    ticket: Mapped[str] = mapped_column(String(24), unique=True)
    lrn: Mapped[str] = mapped_column(String(12))
    full_name: Mapped[str] = mapped_column(String(160))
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


class ReleaseEvent(Base):
    __tablename__ = "release_events"

    id: Mapped[int] = mapped_column(primary_key=True)
    request_id: Mapped[int] = mapped_column(ForeignKey("release_requests.id"), index=True)
    staff_id: Mapped[int | None] = mapped_column(ForeignKey("users.id"))
    staff_name: Mapped[str | None] = mapped_column(String(120))
    status: Mapped[str] = mapped_column(String(24))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class Intake(BaseModel):
    lrn: Annotated[str, StringConstraints(pattern=r"^[0-9]{12}$")]
    full_name: Text
    last_school_year: Annotated[str, StringConstraints(strip_whitespace=True, pattern=r"^[0-9]{4}-[0-9]{4}$")]
    purpose: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=500)]
    receiving_school: Text
    level_requested: Literal["JHS"] = "JHS"


class StaffIntake(Intake):
    source: Literal["Walk-in", "Letter"]


class StatusUpdate(BaseModel):
    status: Status
    recipient: Text | None = None


class Receipt(BaseModel):
    ticket: str
    status: Status


def utc_timestamp(value: datetime | None) -> str | None:
    if value is None:
        return None
    return (value if value.tzinfo else value.replace(tzinfo=timezone.utc)).isoformat()


class RequestView(Intake, Receipt):
    model_config = ConfigDict(from_attributes=True)

    id: int
    source: str
    created_at: datetime
    released_at: datetime | None
    releasing_staff: str | None
    recipient: str | None

    @field_serializer("created_at", "released_at")
    def serialize_time(self, value: datetime | None):
        return utc_timestamp(value)


class EventView(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    status: Status
    created_at: datetime
    staff_name: str | None

    @field_serializer("created_at")
    def serialize_time(self, value: datetime):
        return utc_timestamp(value)


class ReleaseAuditView(BaseModel):
    id: int
    released_at: datetime
    releasing_staff: str | None
    recipient: str | None

    @field_serializer("released_at")
    def serialize_time(self, value: datetime):
        return utc_timestamp(value)


def record_intake(db: Session, data: Intake, source: str, user: User | None = None) -> ReleaseRequest:
    start, end = map(int, data.last_school_year.split("-"))
    if start < 1900 or end != start + 1:
        raise HTTPException(422, "Last school year must contain consecutive years, such as 2025-2026.")
    now = datetime.now(timezone.utc)
    entry = ReleaseRequest(
        **data.model_dump(exclude={"source"}), ticket=f"RPD-{secrets.token_hex(7).upper()}",
        source=source, status="Pending", created_at=now,
    )
    db.add(entry)
    db.flush()
    db.add(ReleaseEvent(
        request_id=entry.id, status="Pending", created_at=now,
        staff_id=user.id if user else None, staff_name=user.name if user else None,
    ))
    db.commit()
    db.refresh(entry)
    return entry


@router.post("/public/requests", response_model=Receipt, status_code=201)
def public_intake(data: Intake, db: Annotated[Session, Depends(get_db)]):
    entry = record_intake(db, data, "Online")
    return {"ticket": entry.ticket, "status": entry.status}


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
):
    query = select(ReleaseRequest)
    if status:
        query = query.where(ReleaseRequest.status == status)
    if q.strip():
        term = q.strip()
        query = query.where(
            ReleaseRequest.full_name.icontains(term, autoescape=True)
            | ReleaseRequest.lrn.contains(term, autoescape=True)
            | ReleaseRequest.ticket.icontains(term, autoescape=True)
        )
    return db.scalars(
        query.order_by(ReleaseRequest.created_at.desc(), ReleaseRequest.id.desc()).offset(offset).limit(limit)
    ).all()


@router.get("/release-audit", response_model=list[ReleaseAuditView])
def release_audit(
    db: Annotated[Session, Depends(get_db)],
    _user: Annotated[User, Depends(require_registrar)],
    offset: Annotated[int, Query(ge=0)] = 0,
    limit: Annotated[int, Query(ge=1, le=100)] = 25,
):
    return db.execute(
        select(ReleaseRequest.id, ReleaseRequest.released_at, ReleaseRequest.releasing_staff, ReleaseRequest.recipient)
        .where(ReleaseRequest.status == "Released", ReleaseRequest.released_at.is_not(None))
        .order_by(ReleaseRequest.released_at.desc(), ReleaseRequest.id.desc())
        .offset(offset).limit(limit)
    ).mappings().all()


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


@router.get("/requests/{request_id}/pdf", response_class=forms.PdfResponse, response_model=None)
def request_pdf(
    request_id: int,
    db: Annotated[Session, Depends(get_db)],
    _user: Annotated[User, Depends(require_registrar)],
):
    entry = db.get(ReleaseRequest, request_id)
    if entry is None:
        raise HTTPException(404, "Request not found.")
    student = db.get(academic.Student, entry.lrn)
    if student and " ".join(entry.full_name.casefold().split()) != student.full_name.casefold():
        raise HTTPException(409, "The request name does not match the learner record. Verify the request before printing.")
    return forms.sf10_document(db, entry.lrn, review_year=entry.last_school_year)


@router.patch("/requests/{request_id}", response_model=RequestView)
def change_status(
    request_id: int,
    data: StatusUpdate,
    db: Annotated[Session, Depends(get_db)],
    user: Annotated[User, Depends(require_registrar)],
):
    entry = db.get(ReleaseRequest, request_id)
    if entry is None:
        raise HTTPException(404, "Request not found.")
    if entry.status == data.status and (data.status != "Released" or entry.recipient == data.recipient):
        return entry
    if data.status not in transitions[entry.status]:
        raise HTTPException(409, f"Cannot move from {entry.status} to {data.status}.")
    now = datetime.now(timezone.utc)
    values = {"status": data.status}
    if data.status == "Released":
        if not data.recipient:
            raise HTTPException(422, "Enter the recipient before recording a release.")
        values.update(released_at=now, released_by=user.id, releasing_staff=user.name, recipient=data.recipient)
    changed = db.execute(
        update(ReleaseRequest)
        .where(ReleaseRequest.id == request_id, ReleaseRequest.status == entry.status)
        .values(**values)
    )
    if changed.rowcount != 1:
        db.rollback()
        raise HTTPException(409, "This request was updated by another staff member. Refresh the queue.")
    db.add(ReleaseEvent(request_id=request_id, staff_id=user.id, staff_name=user.name, status=data.status, created_at=now))
    db.commit()
    db.refresh(entry)
    return entry
