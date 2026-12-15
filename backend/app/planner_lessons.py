from datetime import date
from io import BytesIO
from pathlib import PurePath
from typing import Annotated, Literal
from urllib.parse import quote
from zipfile import BadZipFile, ZipFile

from fastapi import APIRouter, File, Form, HTTPException, Request, Response, UploadFile
from fastapi.routing import APIRoute
from pydantic import BaseModel, ConfigDict, Field, StringConstraints, ValidationError
from sqlalchemy import JSON, CheckConstraint, Date, ForeignKey, LargeBinary, String, UniqueConstraint, func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Mapped, column_property, mapped_column

from .db import Base
from .planner import DbSession, PlannerEvent, PlannerSchedule, PlannerTask, PlannerUser, owned_record

MAX_FILE_BYTES = 10 * 1024 * 1024
MAX_REQUEST_BYTES = MAX_FILE_BYTES + 128 * 1024
EntryKind = Literal["schedule", "event", "task"]
Assignment = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=300)]

MIME_TYPES = {
    ".pdf": "application/pdf",
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
}


class LessonUploadRoute(APIRoute):
    def get_route_handler(self):
        handler = super().get_route_handler()
        if "PUT" not in self.methods:
            return handler

        async def bounded_upload(request: Request):
            length = request.headers.get("content-length", "")
            if length.isascii() and length.isdecimal() and (len(length) > 10 or int(length) > MAX_REQUEST_BYTES):
                raise HTTPException(413, "The lesson plan upload is too large.")
            received = 0

            async def receive():
                nonlocal received
                message = await request.receive()
                received += len(message.get("body", b""))
                if received > MAX_REQUEST_BYTES:
                    raise HTTPException(413, "The lesson plan upload is too large.")
                return message

            return await handler(Request(request.scope, receive))

        return bounded_upload


router = APIRouter(prefix="/planner/lessons", tags=["Planner"], route_class=LessonUploadRoute)


class PlannerLesson(Base):
    __tablename__ = "planner_lessons"
    __table_args__ = (
        UniqueConstraint("schedule_id", "occurrence_day"),
        CheckConstraint(
            "(schedule_id IS NOT NULL AND occurrence_day IS NOT NULL AND event_id IS NULL AND task_id IS NULL) OR "
            "(event_id IS NOT NULL AND schedule_id IS NULL AND task_id IS NULL AND occurrence_day IS NULL) OR "
            "(task_id IS NOT NULL AND schedule_id IS NULL AND event_id IS NULL AND occurrence_day IS NULL)",
        ),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    schedule_id: Mapped[int | None] = mapped_column(ForeignKey("planner_schedules.id", ondelete="CASCADE"))
    event_id: Mapped[int | None] = mapped_column(ForeignKey("planner_events.id", ondelete="CASCADE"), unique=True)
    task_id: Mapped[int | None] = mapped_column(ForeignKey("planner_tasks.id", ondelete="CASCADE"), unique=True)
    occurrence_day: Mapped[date | None] = mapped_column(Date)
    assignments: Mapped[list[str]] = mapped_column(JSON)
    title: Mapped[str] = mapped_column(String(120))
    description: Mapped[str] = mapped_column(String(4000))
    attachment_name: Mapped[str | None] = mapped_column(String(255))
    attachment_type: Mapped[str | None] = mapped_column(String(80))
    attachment: Mapped[bytes | None] = mapped_column(LargeBinary, deferred=True)
    attachment_size = column_property(func.length(attachment))


class LessonFields(BaseModel):
    model_config = ConfigDict(from_attributes=True, extra="forbid", str_strip_whitespace=True)
    assignments: list[Assignment] = Field(default_factory=list, max_length=30)
    title: str = Field("", max_length=120)
    description: str = Field("", max_length=4000)


class LessonInput(LessonFields):
    remove_attachment: bool = False


class LessonOut(LessonFields):
    attachment_name: str | None = None
    attachment_type: str | None = None
    attachment_size: int | None = None


def lesson_key(db: DbSession, user: PlannerUser, kind: EntryKind, entry_id: int, day: date | None) -> dict:
    if kind == "schedule":
        entry = owned_record(db, PlannerSchedule, user.id, entry_id)
        if not day or not entry.effective_start <= day <= entry.effective_end or day.weekday() not in entry.weekdays:
            raise HTTPException(404, "Class occurrence not found.")
        return {"schedule_id": entry_id, "occurrence_day": day}
    if kind == "event":
        owned_record(db, PlannerEvent, user.id, entry_id)
        return {"event_id": entry_id}
    owned_record(db, PlannerTask, user.id, entry_id)
    return {"task_id": entry_id}


def find_lesson(db: DbSession, key: dict) -> PlannerLesson | None:
    return db.scalar(select(PlannerLesson).filter_by(**key))


def read_attachment(file: UploadFile) -> tuple[str, str, bytes]:
    name = "".join(char for char in PurePath((file.filename or "").replace("\\", "/")).name if char.isprintable())
    extension = PurePath(name).suffix.lower()
    data = file.file.read(MAX_FILE_BYTES + 1)
    if len(data) > MAX_FILE_BYTES:
        raise HTTPException(413, "Lesson plan files must be 10 MB or smaller.")
    valid = {
        ".pdf": data.startswith(b"%PDF-"),
        ".png": data.startswith(b"\x89PNG\r\n\x1a\n"),
        ".jpg": data.startswith(b"\xff\xd8\xff"),
        ".jpeg": data.startswith(b"\xff\xd8\xff"),
    }.get(extension, False)
    if extension == ".docx" and data.startswith(b"PK\x03\x04"):
        try:
            with ZipFile(BytesIO(data)) as archive:
                valid = {"[Content_Types].xml", "word/document.xml"}.issubset(archive.namelist())
        except BadZipFile:
            pass
    if not valid:
        raise HTTPException(422, "Choose a valid PDF, PNG, JPEG, or Word (.docx) file.")
    return f"{name[:-len(extension)][:240]}{extension}", MIME_TYPES[extension], data


@router.get("/{kind}/{entry_id}", response_model=LessonOut)
def get_lesson(kind: EntryKind, entry_id: int, db: DbSession, user: PlannerUser, day: date | None = None):
    return find_lesson(db, lesson_key(db, user, kind, entry_id, day)) or LessonOut()


@router.put("/{kind}/{entry_id}", response_model=LessonOut)
def put_lesson(
    kind: EntryKind, entry_id: int, db: DbSession, user: PlannerUser,
    details: Annotated[str, Form(max_length=40000)],
    file: Annotated[UploadFile | None, File()] = None,
    day: date | None = None,
):
    key = lesson_key(db, user, kind, entry_id, day)
    try:
        payload = LessonInput.model_validate_json(details)
    except ValidationError as error:
        raise HTTPException(422, detail=error.errors(include_url=False, include_context=False, include_input=False)) from error
    if file is not None and payload.remove_attachment:
        raise HTTPException(422, "Choose either to replace or remove the attachment.")
    lesson = find_lesson(db, key) or PlannerLesson(**key)
    if file is not None:
        lesson.attachment_name, lesson.attachment_type, lesson.attachment = read_attachment(file)
    elif payload.remove_attachment:
        lesson.attachment_name = lesson.attachment_type = lesson.attachment = None
    lesson.title = payload.title
    lesson.description = payload.description
    lesson.assignments = payload.assignments
    db.add(lesson)
    try:
        db.commit()
    except IntegrityError as error:
        db.rollback()
        raise HTTPException(409, "The calendar entry changed. Reopen it and try again.") from error
    return lesson


@router.get("/{kind}/{entry_id}/attachment")
def get_lesson_attachment(kind: EntryKind, entry_id: int, db: DbSession, user: PlannerUser, day: date | None = None):
    lesson = find_lesson(db, lesson_key(db, user, kind, entry_id, day))
    if lesson is None or lesson.attachment is None:
        raise HTTPException(404, "Lesson plan attachment not found.")
    return Response(
        lesson.attachment, media_type=lesson.attachment_type,
        headers={
            "Content-Disposition": f"attachment; filename*=UTF-8''{quote(lesson.attachment_name or 'lesson-plan', safe='')}",
            "Cache-Control": "no-store",
            "X-Content-Type-Options": "nosniff",
        },
    )
