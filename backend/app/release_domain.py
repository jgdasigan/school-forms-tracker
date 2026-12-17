import re
import secrets
from datetime import date, datetime, time, timedelta, timezone
from typing import Annotated, Literal

from email_validator import EmailNotValidError, validate_email
from fastapi import HTTPException
from pydantic import BaseModel, ConfigDict, StringConstraints, computed_field, field_serializer, field_validator


Status = Literal["Pending", "Processing", "Ready for Release", "Released", "On Hold", "Rejected"]
AUDIT_SEARCH_FIELDS = ("ticket", "releasing_staff", "recipient", "recipient_contact")


def audit_date_bounds(start: date | None, end: date | None) -> tuple[datetime | None, datetime | None]:
    if start is not None and end is not None and start > end:
        raise HTTPException(422, "The end date must be on or after the start date.")
    manila = timezone(timedelta(hours=8))
    try:
        first = datetime.combine(start, time.min, manila).astimezone(timezone.utc) if start else None
        last = datetime.combine(end, time.min, manila).astimezone(timezone.utc) + timedelta(days=1) if end else None
    except OverflowError as error:
        raise HTTPException(422, "Choose dates within the supported calendar range.") from error
    return first, last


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


def mask_person_name(full_name: str | None) -> str | None:
    if not full_name:
        return None
    masked_parts = []
    for part in full_name.split():
        letters = [character for character in part if character.isalpha()]
        initial = letters[0] if len(letters) > 1 else ""
        masked_parts.append(f"{initial}•••")
    return " ".join(masked_parts)
