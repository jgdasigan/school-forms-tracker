import logging
from datetime import date
from typing import Annotated, Literal

from botocore.exceptions import BotoCoreError, ClientError
from fastapi import APIRouter, Form, HTTPException, Response
from pydantic import BaseModel, ConfigDict, Field, StringConstraints, ValidationError

from .aws_files import file_store
from .aws_planner import RecordKind, Store, delete_lesson_attachment
from .aws_transfers import read_staff_upload
from .aws_workspace import Staff, StaffIdentity
from .lesson_files import validate_attachment

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/planner/lessons", tags=["Planner"])
EntryKind = Literal["schedule", "event", "task"]
RECORD_KINDS: dict[EntryKind, RecordKind] = {"schedule": "SCHEDULE", "event": "EVENT", "task": "TASK"}
Assignment = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=300)]


class LessonFields(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    assignments: list[Assignment] = Field(default_factory=list, max_length=30)
    title: str = Field("", max_length=120)
    description: str = Field("", max_length=4000)


class LessonInput(LessonFields):
    remove_attachment: bool = False


class LessonOut(LessonFields):
    attachment_name: str | None = None
    attachment_type: str | None = None
    attachment_size: int | None = None


def lesson_out(data: dict) -> LessonOut:
    attachment = data.get("attachment") or {}
    return LessonOut(
        **data.get("details", {}),
        attachment_name=attachment.get("name"),
        attachment_type=attachment.get("content_type"),
        attachment_size=attachment.get("size"),
    )


def promote_attachment(staff: StaffIdentity, upload_id: str) -> dict:
    upload = read_staff_upload(staff, upload_id, "lesson")
    name, content_type, data = validate_attachment(upload.filename, upload.checked.data)
    key = file_store().promote_upload(upload.pending, upload.checked)
    return {"key": key, "name": name, "content_type": content_type, "size": len(data)}


def discard_attachment(key: str | None) -> None:
    if key is not None:
        try:
            delete_lesson_attachment(key)
        except (BotoCoreError, ClientError):
            # Cleanup cannot undo a lesson save or make a committed save look unsuccessful.
            logger.warning("Could not remove an unreferenced lesson attachment.", exc_info=True)


@router.get("/{kind}/{entry_id}", response_model=LessonOut)
def get_lesson(kind: EntryKind, entry_id: int, store: Store, day: date | None = None):
    return lesson_out(store.get_lesson(RECORD_KINDS[kind], entry_id, day))


@router.put("/{kind}/{entry_id}", response_model=LessonOut)
def put_lesson(
    kind: EntryKind, entry_id: int, store: Store, staff: Staff,
    details: Annotated[str, Form(max_length=40000)],
    file: Annotated[str | None, Form()] = None,
    day: date | None = None,
):
    record_kind = RECORD_KINDS[kind]
    store.check_lesson_target(record_kind, entry_id, day)
    try:
        payload = LessonInput.model_validate_json(details)
    except ValidationError as error:
        raise HTTPException(422, detail=error.errors(include_url=False, include_context=False, include_input=False)) from error
    if file is not None and payload.remove_attachment:
        raise HTTPException(422, "Choose either to replace or remove the attachment.")
    changes = {"details": payload.model_dump(exclude={"remove_attachment"})}
    new_attachment = promote_attachment(staff, file) if file is not None else None
    if new_attachment or payload.remove_attachment:
        changes["attachment"] = new_attachment
    try:
        data, obsolete_key = store.save_lesson(record_kind, entry_id, day, changes)
    except HTTPException:
        # If the conditional save was rejected, the copy never became a lesson attachment.
        if new_attachment:
            discard_attachment(new_attachment["key"])
        raise
    discard_attachment(obsolete_key)
    return lesson_out(data)


@router.get("/{kind}/{entry_id}/attachment")
def get_lesson_attachment(kind: EntryKind, entry_id: int, store: Store, response: Response, day: date | None = None):
    data = store.get_lesson(RECORD_KINDS[kind], entry_id, day)
    if not (attachment := data.get("attachment")):
        raise HTTPException(404, "Lesson plan attachment not found.")
    response.headers["Cache-Control"] = "no-store"
    response.headers["X-Content-Type-Options"] = "nosniff"
    return {"url": file_store().download_url(attachment["key"], attachment["name"])}
