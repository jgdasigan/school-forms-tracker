import logging
import secrets
from datetime import date, datetime, timezone
from itertools import islice
from typing import Annotated, Literal

from botocore.exceptions import BotoCoreError, ClientError
from fastapi import APIRouter, Depends, HTTPException, Query

from . import aws_workspace
from .aws_academic import Store as Academics
from .aws_academic_storage import student_year_key
from .aws_files import file_store
from .aws_forms import PDF_TYPE, sf10_bytes, temporary_pdf
from .aws_release_storage import AUDIT, QUEUE, ReleaseConflict, ReleaseStore, request_key, timeline_key, timeline_partition
from .aws_workspace import Registrar, StaffProfile
from .release_domain import (
    AUDIT_SEARCH_FIELDS, DownloadLookup, EventView, HistoryDescription, Intake, IntakeOptions, LearnerMatch, LearnerReference, PublicIntake,
    PublicRequestDetails, Receipt, ReleaseAuditView, ReleaseDelivery, RequestView, StaffIntake, Status, StatusLookup,
    StatusUpdate, audit_date_bounds, mask_person_name, new_reference, transitions,
)

router = APIRouter(tags=["SF10 releases"])
logger = logging.getLogger(__name__)
Offset = Annotated[int, Query(ge=0)]
Limit = Annotated[int, Query(ge=1, le=100)]
Actor = Annotated[StaffProfile, Depends(aws_workspace.profile)]


def release_store() -> ReleaseStore:
    return ReleaseStore(aws_workspace.records_table())


Store = Annotated[ReleaseStore, Depends(release_store)]


def now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="microseconds")


def timeline_event(request_id: int, event_id: int, status: Status, timestamp: str, actor: StaffProfile | None = None,
                   description: str | None = None) -> dict:
    return timeline_key(request_id, event_id) | {
        "id": event_id, "status": status, "created_at": timestamp,
        "staff_id": actor.id if actor else None, "staff_name": actor.name if actor else None,
        "description": description,
    }


def record_intake(data: Intake, source: str, store: Store, academics: Academics, actor: StaffProfile | None = None):
    student = academics.student(data.lrn)
    if student is None:
        raise HTTPException(422, {
            "code": "sf10_lrn_not_found",
            "message": "No learner record matches this LRN. Check the number and try again.",
        })
    start, end = map(int, data.last_school_year.split("-"))
    if start < 1900 or end != start + 1:
        raise HTTPException(422, "Last school year must contain consecutive years, such as 2025-2026.")
    request_id = store.next_request_id()
    timestamp = now()
    entry = request_key(request_id) | data.model_dump(exclude={"source", "email"}) | {
        "id": request_id, "revision": 0, "last_event_id": 1,
        "full_name": student["full_name"], "source": source, "status": "Pending",
        "created_at": timestamp, "released_at": None, "last_updated_at": timestamp,
        "releasing_staff": None, "recipient": None,
    }
    event = timeline_event(request_id, 1, "Pending", timestamp, actor)
    for _ in range(5):
        entry["ticket"] = new_reference()
        try:
            store.intake(entry, event)
        except ReleaseConflict:
            continue
        return entry
    raise HTTPException(503, "Could not assign a reference number. Please try again.")


def conflict() -> HTTPException:
    return HTTPException(409, "This request was updated by another staff member. Refresh the queue.")


def filename(entry: dict) -> str:
    return f"SF10-{entry['ticket']}.pdf"


def saved_pdf(entry: dict) -> dict[str, str]:
    return {"url": file_store().download_url(entry["document_key"], filename(entry))}


def draft_pdf(academics: Academics, entry: dict) -> bytes:
    if not entry.get("requester_name"):
        student = academics.student(entry["lrn"])
        if student and entry["full_name"].casefold().split() != student["full_name"].casefold().split():
            raise HTTPException(409, "The request name does not match the learner record. Verify the request before printing.")
    return sf10_bytes(academics, entry["lrn"], review_year=entry["last_school_year"])


def require_locked_release_grades(academics: Academics, entry: dict) -> None:
    year = int(entry["last_school_year"].split("-")[0])
    pointer = academics.get(student_year_key(entry["lrn"], year))
    record = academics.enrollment(int(pointer["id"])) if pointer else None
    if not record or not record["locked"]:
        message = (
            f"No enrollment was found for school year {entry['last_school_year']}. Import the learner’s record before releasing."
            if not record else f"Lock final grades for school year {entry['last_school_year']} before releasing the SF10."
        )
        raise HTTPException(409, {
            "code": "sf10_request_grades_not_locked", "message": message,
            "enrollment_id": record["id"] if record else None,
        })


def prepare_released_document(academics: Academics, entry: dict) -> dict:
    require_locked_release_grades(academics, entry)
    pdf = draft_pdf(academics, entry)
    return {
        "document_key": file_store().store_generated(pdf, PDF_TYPE),
        "access_code": secrets.token_urlsafe(16),
    }


def discard_unpublished_document(document: dict) -> None:
    if key := document.get("document_key"):
        files = file_store()
        try:
            files.client.delete_object(Bucket=files.bucket, Key=key)
        except (BotoCoreError, ClientError):
            logger.warning("Could not remove an unpublished SF10 document.")


@router.get("/public/requests/options", response_model=IntakeOptions)
def public_intake_options():
    return {"email_updates": False}


@router.post("/public/requests", response_model=Receipt, status_code=201)
def public_intake(data: PublicIntake, store: Store, academics: Academics):
    if data.email:
        raise HTTPException(422, "Email updates are unavailable. Remove the email address to submit your request.")
    return record_intake(data, "Online", store, academics)


@router.post("/public/requests/lrn-check", response_model=LearnerMatch)
def check_intake_lrn(data: LearnerReference, academics: Academics):
    return {"matched": academics.student(data.lrn) is not None}


@router.post("/public/requests/status", response_model=PublicRequestDetails)
def public_request_status(data: StatusLookup, store: Store):
    entry = store.with_reference(data.ticket)
    if entry is None:
        raise HTTPException(404, "No request matches that reference number. Check it and try again.")
    requester = entry.get("requester_name")
    return {
        **entry,
        "lrn_last_four": entry["lrn"][-4:],
        "masked_student_name": mask_person_name(entry["full_name"]) if requester is None else None,
        "masked_requester_name": mask_person_name(requester),
        "pdf_available": entry["status"] == "Released" and bool(entry.get("document_key")),
    }


@router.post("/public/requests/pdf")
def public_request_pdf(data: DownloadLookup, store: Store):
    entry = store.with_reference(data.ticket)
    if (
        not entry or entry["status"] != "Released" or not entry.get("document_key")
        or not secrets.compare_digest(entry.get("access_code", "").encode(), data.access_code.encode())
    ):
        raise HTTPException(404, "No released SF10 matches that reference and download code. Check the code and try again.")
    return saved_pdf(entry)


@router.post("/requests", response_model=RequestView, status_code=201)
def staff_intake(data: StaffIntake, _user: Registrar, actor: Actor, store: Store, academics: Academics):
    return record_intake(data, data.source, store, academics, actor)


@router.get("/requests", response_model=list[RequestView])
def queue(_user: Registrar, store: Store, status: Status | None = None, offset: Offset = 0, limit: Limit = 25,
          q: Annotated[str, Query(max_length=160)] = "", order: Literal["oldest", "newest"] = "newest",
          include_released: bool = True):
    if not include_released and status == "Released":
        return []
    needle = q.strip().casefold()
    entries = store.query(
        QUEUE, ascending=order == "oldest", status=status, include_released=include_released,
        max_items=offset + limit if include_released and status is None and not needle else None,
    )
    matches = (
        entry for entry in entries
        if not needle or any(needle in entry[field].casefold() for field in ("full_name", "lrn", "ticket"))
    )
    return list(islice(matches, offset, offset + limit))


@router.get("/requests/{request_id}", response_model=RequestView)
def request_details(request_id: int, _user: Registrar, store: Store):
    return store.request(request_id)


@router.get("/release-audit", response_model=list[ReleaseAuditView])
def release_audit(
    _user: Registrar, store: Store, offset: Offset = 0, limit: Limit = 25,
    q: Annotated[str, Query(max_length=160)] = "", start: date | None = None, end: date | None = None,
):
    first, last = audit_date_bounds(start, end)
    needle = q.strip().casefold()
    # Sort keys include fractional seconds and an ID, so a bare midnight boundary excludes that next day.
    entries = store.query(
        AUDIT, ascending=False, max_items=None if needle else offset + limit,
        start_key=first.isoformat(timespec="seconds").removesuffix("+00:00") if first else None,
        end_key=last.isoformat(timespec="seconds").removesuffix("+00:00") if last else None,
    )
    matches = (
        entry for entry in entries
        if not needle or any(needle in (entry.get(field) or "").casefold() for field in AUDIT_SEARCH_FIELDS)
    )
    return list(islice(matches, offset, offset + limit))


@router.get("/release-audit/{request_id}/pdf")
def audit_pdf(request_id: int, _user: Registrar, store: Store):
    entry = store.request(request_id)
    if entry["status"] != "Released" or not entry.get("document_key"):
        raise HTTPException(404, "No released PDF is available for this request.")
    return saved_pdf(entry)


@router.get("/requests/{request_id}/history", response_model=list[EventView])
def request_history(request_id: int, _user: Registrar, store: Store):
    store.request(request_id)
    return list(store.query(timeline_partition(request_id)))


@router.patch("/requests/{request_id}/history/{event_id}", response_model=EventView)
def edit_history_description(request_id: int, event_id: int, data: HistoryDescription, _user: Registrar, store: Store):
    entry = store.request(request_id)
    event = store.get(timeline_key(request_id, event_id))
    if not event:
        raise HTTPException(404, "Timeline entry not found.")
    updated = event | {"description": data.description or None}
    try:
        store.commit(entry, {}, store.put(updated))
    except ReleaseConflict:
        raise conflict() from None
    return updated


@router.delete("/requests/{request_id}/history/{event_id}", response_model=RequestView)
def delete_history_entry(request_id: int, event_id: int, _user: Registrar, store: Store):
    entry = store.request(request_id)
    events = list(store.query(timeline_partition(request_id), ascending=False))
    removed = next((event for event in events if event["id"] == event_id), None)
    if not removed:
        raise HTTPException(404, "Timeline entry not found.")
    if removed["status"] in {"Pending", "Released"}:
        raise HTTPException(409, "The original submission and official release cannot be deleted.")
    remaining = [event for event in events if event["id"] != event_id]
    changes = {"last_updated_at": max((event["created_at"] for event in remaining),
                                      default=entry.get("released_at") or entry["created_at"])}
    if events[0]["id"] == event_id and entry["status"] != "Released":
        changes["status"] = remaining[0]["status"] if remaining else "Pending"
    try:
        return store.commit(entry, changes, store.delete(timeline_key(request_id, event_id)))
    except ReleaseConflict:
        raise conflict() from None


@router.get("/requests/{request_id}/pdf")
def request_pdf(request_id: int, _user: Registrar, store: Store, academics: Academics):
    entry = store.request(request_id)
    if entry["status"] == "Released" and entry.get("document_key"):
        return saved_pdf(entry)
    return temporary_pdf(draft_pdf(academics, entry), "SMART-SF10-JHS.pdf")


@router.get("/requests/{request_id}/release-readiness", status_code=204)
def check_release_readiness(request_id: int, _user: Registrar, store: Store, academics: Academics):
    entry = store.request(request_id)
    if entry["status"] != "Ready for Release":
        raise HTTPException(409, "This request is not ready for release. Refresh the queue.")
    require_locked_release_grades(academics, entry)


@router.get("/requests/{request_id}/delivery", response_model=ReleaseDelivery | None)
def get_release_delivery(request_id: int, _user: Registrar, store: Store):
    entry = store.request(request_id)
    if entry["status"] == "Released" and entry.get("document_key"):
        return {"access_code": entry["access_code"]}
    return None


@router.post("/requests/{request_id}/delivery", response_model=ReleaseDelivery)
def publish_legacy_release(request_id: int, _user: Registrar, store: Store, academics: Academics):
    entry = store.request(request_id)
    if entry["status"] != "Released":
        raise HTTPException(409, "Release the request before publishing its SF10.")
    if entry.get("document_key"):
        return {"access_code": entry["access_code"]}
    document = prepare_released_document(academics, entry)
    try:
        audit = (store.audit_entry(entry | document),) if entry.get("released_at") else ()
        saved = store.commit(entry, document, *audit)
    except ReleaseConflict:
        discard_unpublished_document(document)
        saved = store.request(request_id)
        if not saved.get("document_key"):
            raise conflict() from None
    return {"access_code": saved["access_code"]}


@router.patch("/requests/{request_id}", response_model=RequestView)
def change_status(request_id: int, data: StatusUpdate, _user: Registrar, actor: Actor, store: Store, academics: Academics):
    entry = store.request(request_id)
    if entry["status"] == data.status and (
        data.status != "Released" or (entry.get("recipient"), entry.get("recipient_contact")) == (data.recipient, data.recipient_contact)
    ):
        return entry
    if data.status not in transitions[entry["status"]]:
        raise HTTPException(409, f"Cannot move from {entry['status']} to {data.status}.")
    timestamp = now()
    event_id = int(entry["last_event_id"]) + 1
    changes = {"status": data.status, "last_updated_at": timestamp, "last_event_id": event_id}
    event = timeline_event(request_id, event_id, data.status, timestamp, actor, data.description or None)
    actions = [store.put(event, ConditionExpression="attribute_not_exists(pk)")]
    document = {}
    if data.status == "Released":
        if not data.recipient:
            raise HTTPException(422, "Enter the recipient before recording a release.")
        if not data.recipient_contact:
            raise HTTPException(422, "Enter the recipient’s phone number or email address before releasing.")
        document = prepare_released_document(academics, entry)
        changes.update(document, released_at=timestamp, released_by=actor.id, releasing_staff=actor.name,
                       recipient=data.recipient, recipient_contact=data.recipient_contact)
        actions.append(store.audit_entry(entry | changes))
    try:
        return store.commit(entry, changes, *actions)
    except ReleaseConflict:
        discard_unpublished_document(document)
        raise conflict() from None
