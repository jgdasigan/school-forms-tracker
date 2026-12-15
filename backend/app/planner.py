from datetime import date, datetime, time, timedelta
from typing import Annotated, Literal, Self, TypeVar
from zoneinfo import ZoneInfo

from fastapi import APIRouter, Depends, HTTPException, Response, status
from pydantic import BaseModel, ConfigDict, Field, StringConstraints, field_validator, model_validator
from sqlalchemy import Boolean, CheckConstraint, Date, ForeignKey, Index, Integer, String, Table, Time, inspect, select
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Mapped, Session, mapped_column
from sqlalchemy.schema import CreateColumn

from .auth import User, current_user
from .db import Base, get_db

router = APIRouter(prefix="/planner", tags=["Planner"])
MANILA = ZoneInfo("Asia/Manila")
PlannerColor = Literal["lavender", "mint", "peach", "blue", "rose"]
TaskStage = Literal["not_started", "in_progress", "in_review"]
TaskStatus = Literal["not_started", "in_progress", "in_review", "completed"]
TaskPriority = Literal["low", "normal", "high", "urgent"]
PlannerName = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=120)]
Notes = Annotated[str, StringConstraints(strip_whitespace=True, max_length=1000)]


class OwnedPlannerRecord:
    id: Mapped[int] = mapped_column(primary_key=True)
    owner_id: Mapped[int] = mapped_column(ForeignKey(f"{User.__tablename__}.id", ondelete="CASCADE"))
    title: Mapped[str] = mapped_column(String(120))
    notes: Mapped[str] = mapped_column(String(1000), default="")


class PlannerSchedule(OwnedPlannerRecord, Base):
    __tablename__ = "planner_schedules"
    __table_args__ = (
        CheckConstraint("weekday >= 0 AND weekday <= 6", name="planner_schedule_valid_weekday"),
        CheckConstraint("effective_end >= effective_start", name="planner_schedule_valid_dates"),
        CheckConstraint("end_time > start_time", name="planner_schedule_valid_times"),
        Index("ix_planner_schedules_owner_dates", "owner_id", "effective_start", "effective_end"),
    )

    class_name: Mapped[str] = mapped_column(String(120))
    color: Mapped[str] = mapped_column(String(12))
    weekday: Mapped[int] = mapped_column(Integer)
    weekday_mask: Mapped[int | None] = mapped_column(Integer, CheckConstraint("weekday_mask BETWEEN 1 AND 127"))
    start_time: Mapped[time] = mapped_column(Time)
    end_time: Mapped[time] = mapped_column(Time)
    effective_start: Mapped[date] = mapped_column(Date)
    effective_end: Mapped[date] = mapped_column(Date)

    @property
    def weekdays(self) -> list[int]:
        # Older schedules only store one weekday; keep those occurrences and their lesson IDs.
        if self.weekday_mask is None:
            return [self.weekday]
        return [day for day in range(7) if self.weekday_mask & (1 << day)]

    @weekdays.setter
    def weekdays(self, days: list[int]) -> None:
        self.weekday = days[0]
        self.weekday_mask = sum(1 << day for day in days) if len(days) > 1 else None


class PlannerEvent(OwnedPlannerRecord, Base):
    __tablename__ = "planner_events"
    __table_args__ = (
        CheckConstraint(
            "(start_time IS NULL AND end_time IS NULL) OR "
            "(start_time IS NOT NULL AND end_time IS NOT NULL AND end_time > start_time)",
            name="planner_event_valid_times",
        ),
        Index("ix_planner_events_owner_date", "owner_id", "event_date"),
    )

    color: Mapped[str] = mapped_column(String(12))
    event_date: Mapped[date] = mapped_column(Date)
    start_time: Mapped[time | None] = mapped_column(Time)
    end_time: Mapped[time | None] = mapped_column(Time)


class PlannerTask(OwnedPlannerRecord, Base):
    __tablename__ = "planner_tasks"
    __table_args__ = (Index("ix_planner_tasks_owner_due_date", "owner_id", "due_date"),)

    due_date: Mapped[date | None] = mapped_column(Date)
    completed: Mapped[bool] = mapped_column(Boolean, default=False)
    show_on_calendar: Mapped[bool] = mapped_column(Boolean, default=True)
    stage: Mapped[TaskStage] = mapped_column(
        String(16), CheckConstraint("stage IN ('not_started', 'in_progress', 'in_review')"),
        server_default="not_started",
    )
    priority: Mapped[TaskPriority] = mapped_column(
        String(8), CheckConstraint("priority IN ('low', 'normal', 'high', 'urgent')"),
        server_default="normal",
    )
    color: Mapped[PlannerColor] = mapped_column(String(12), server_default="lavender")

    @property
    def status(self) -> TaskStatus:
        return "completed" if self.completed else self.stage

    @status.setter
    def status(self, value: TaskStatus) -> None:
        self.completed = value == "completed"
        # Keep the last open stage so the calendar can reopen a completed task.
        if value != "completed":
            self.stage = value


def _ensure_columns(engine: Engine, table: Table, fields: tuple[str, ...]) -> None:
    # create_all does not upgrade existing databases.
    with engine.begin() as connection:
        if connection.dialect.name == "sqlite":
            # Lock before checking columns so concurrent startups cannot apply the same change.
            connection.exec_driver_sql("BEGIN IMMEDIATE")
        columns = {column["name"] for column in inspect(connection).get_columns(table.name)}
        guard = " IF NOT EXISTS" if connection.dialect.name == "postgresql" else ""
        for field in fields:
            if field not in columns:
                ddl = CreateColumn(table.c[field]).compile(dialect=connection.dialect)
                connection.exec_driver_sql(f"ALTER TABLE {table.name} ADD COLUMN{guard} {ddl}")


def ensure_task_board_columns(engine: Engine) -> None:
    _ensure_columns(engine, PlannerTask.__table__, ("stage", "priority", "color"))


def ensure_schedule_columns(engine: Engine) -> None:
    _ensure_columns(engine, PlannerSchedule.__table__, ("weekday_mask",))


class PlannerFields(BaseModel):
    model_config = ConfigDict(from_attributes=True, extra="forbid")

    title: PlannerName
    notes: Notes = ""


class TimedFields(PlannerFields):
    color: PlannerColor = "lavender"
    start_time: time | None = None
    end_time: time | None = None

    @field_validator("start_time", "end_time")
    @classmethod
    def validate_school_time(cls, value: time | None) -> time | None:
        if value is not None and (value.tzinfo is not None or value.second or value.microsecond):
            raise ValueError("Use a local school time in HH:MM format.")
        return value

    @model_validator(mode="after")
    def validate_time_range(self) -> Self:
        if (self.start_time is None) != (self.end_time is None):
            raise ValueError("Enter both a start and end time, or leave both blank for an all-day event.")
        if self.start_time is not None and self.end_time is not None and self.end_time <= self.start_time:
            raise ValueError("End time must be after start time.")
        return self


class ScheduleInput(TimedFields):
    class_name: PlannerName
    weekdays: list[Annotated[int, Field(ge=0, le=6, strict=True)]] = Field(min_length=1, max_length=7)
    start_time: time
    end_time: time
    effective_start: date
    effective_end: date

    @model_validator(mode="before")
    @classmethod
    def accept_legacy_weekday(cls, value):
        if isinstance(value, dict) and "weekday" in value and "weekdays" not in value:
            value = value.copy()
            value["weekdays"] = [value.pop("weekday")]
        return value

    @field_validator("weekdays")
    @classmethod
    def sort_weekdays(cls, days: list[int]) -> list[int]:
        if len(set(days)) != len(days):
            raise ValueError("Select each weekday only once.")
        return sorted(days)

    @model_validator(mode="after")
    def validate_effective_dates(self) -> Self:
        if self.effective_end < self.effective_start:
            raise ValueError("Last date must be on or after the first date.")
        span = (self.effective_end - self.effective_start).days
        if any((day - self.effective_start.weekday()) % 7 > span for day in self.weekdays):
            raise ValueError("The dates must include at least one occurrence of every selected weekday.")
        return self


class ScheduleOut(ScheduleInput):
    id: int
    weekday: int


class EventInput(TimedFields):
    event_date: date


class EventOut(EventInput):
    id: int


class TaskFields(PlannerFields):
    due_date: date | None = None
    show_on_calendar: bool = True
    priority: TaskPriority = "normal"
    color: PlannerColor = "lavender"


class TaskInput(TaskFields):
    completed: bool = False
    status: TaskStatus | None = None

    @model_validator(mode="after")
    def validate_status(self) -> Self:
        if self.status is not None and "completed" in self.model_fields_set and self.completed != (self.status == "completed"):
            raise ValueError("Completion and task status must agree.")
        return self


class TaskOut(TaskFields):
    id: int
    completed: bool
    status: TaskStatus


class TaskCompletion(BaseModel):
    model_config = ConfigDict(extra="forbid")
    completed: bool


class TaskStatusChange(BaseModel):
    model_config = ConfigDict(extra="forbid")
    status: TaskStatus


class ScheduleOccurrence(BaseModel):
    kind: Literal["schedule"] = "schedule"
    day: date
    item: ScheduleOut


class EventOccurrence(BaseModel):
    kind: Literal["event"] = "event"
    day: date
    item: EventOut


class TaskOccurrence(BaseModel):
    kind: Literal["task"] = "task"
    day: date
    item: TaskOut


Occurrence = Annotated[ScheduleOccurrence | EventOccurrence | TaskOccurrence, Field(discriminator="kind")]
DbSession = Annotated[Session, Depends(get_db)]
PlannerUser = Annotated[User, Depends(current_user)]
Record = TypeVar("Record", PlannerSchedule, PlannerEvent, PlannerTask)


class PlannerOverview(BaseModel):
    upcoming: list[Occurrence]
    tasks: list[TaskOut]


def owned_record(db: Session, model: type[Record], owner_id: int, record_id: int) -> Record:
    record = db.scalar(select(model).where(model.id == record_id, model.owner_id == owner_id))
    if record is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Planner item not found.")
    return record


def save_record(db: Session, record: Record, changes: BaseModel | None = None) -> Record:
    if changes is not None:
        for field, value in changes.model_dump().items():
            setattr(record, field, value)
    db.add(record)
    db.commit()
    db.refresh(record)
    return record


def delete_record(db: Session, record: OwnedPlannerRecord) -> Response:
    db.delete(record)
    db.commit()
    return Response(status_code=status.HTTP_204_NO_CONTENT)


def calendar_occurrences(
    db: Session, owner_id: int, start: date, end: date, *, include_tasks: bool = True
) -> list[Occurrence]:
    schedules = db.scalars(
        select(PlannerSchedule).where(
            PlannerSchedule.owner_id == owner_id,
            PlannerSchedule.effective_start <= end,
            PlannerSchedule.effective_end >= start,
        )
    )
    occurrences: list[Occurrence] = []
    for schedule in schedules:
        first = max(start, schedule.effective_start)
        last = min(end, schedule.effective_end)
        item = ScheduleOut.model_validate(schedule)
        for weekday in item.weekdays:
            weekday_offset = (weekday - first.weekday()) % 7
            for days in range(weekday_offset, (last - first).days + 1, 7):
                occurrences.append(ScheduleOccurrence(day=first + timedelta(days=days), item=item))

    events = db.scalars(
        select(PlannerEvent).where(PlannerEvent.owner_id == owner_id, PlannerEvent.event_date.between(start, end))
    )
    occurrences.extend(
        EventOccurrence(day=event.event_date, item=EventOut.model_validate(event)) for event in events
    )

    if include_tasks:
        tasks = db.scalars(
            select(PlannerTask).where(
                PlannerTask.owner_id == owner_id, PlannerTask.show_on_calendar, PlannerTask.due_date.between(start, end)
            )
        )
        for task in tasks:
            if task.due_date is not None:
                occurrences.append(TaskOccurrence(day=task.due_date, item=TaskOut.model_validate(task)))

    return sorted(
        occurrences,
        key=lambda occurrence: (
            occurrence.day,
            getattr(occurrence.item, "start_time", None) or time.min,
            occurrence.item.title.casefold(),
            occurrence.kind,
            occurrence.item.id,
        ),
    )


@router.get("/calendar", response_model=list[Occurrence])
def get_calendar(start: date, end: date, db: DbSession, user: PlannerUser):
    if not 0 <= (end - start).days < 93:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, "Choose a range of up to 93 days.")
    return calendar_occurrences(db, user.id, start, end)


@router.get("/overview", response_model=PlannerOverview)
def get_overview(db: DbSession, user: PlannerUser):
    now = datetime.now(MANILA)
    occurrences = calendar_occurrences(db, user.id, now.date(), now.date() + timedelta(days=60), include_tasks=False)
    upcoming = []
    for occurrence in occurrences:
        end_time = getattr(occurrence.item, "end_time", None)
        if occurrence.day != now.date() or end_time is None or end_time > now.time():
            upcoming.append(occurrence)
            if len(upcoming) == 4:
                break

    tasks = db.scalars(
        select(PlannerTask)
        .where(PlannerTask.owner_id == user.id, PlannerTask.completed.is_(False))
        .order_by(PlannerTask.due_date.is_(None), PlannerTask.due_date, PlannerTask.id.desc())
        .limit(4)
    )
    return PlannerOverview(upcoming=upcoming, tasks=[TaskOut.model_validate(task) for task in tasks])


@router.get("/schedules", response_model=list[ScheduleOut])
def list_schedules(db: DbSession, user: PlannerUser):
    return list(
        db.scalars(
            select(PlannerSchedule)
            .where(PlannerSchedule.owner_id == user.id)
            .order_by(PlannerSchedule.effective_end.desc(), PlannerSchedule.weekday, PlannerSchedule.start_time)
        )
    )


@router.post("/schedules", response_model=ScheduleOut, status_code=status.HTTP_201_CREATED)
def create_schedule(payload: ScheduleInput, db: DbSession, user: PlannerUser):
    return save_record(db, PlannerSchedule(owner_id=user.id), payload)


@router.put("/schedules/{record_id}", response_model=ScheduleOut)
def update_schedule(record_id: int, payload: ScheduleInput, db: DbSession, user: PlannerUser):
    return save_record(db, owned_record(db, PlannerSchedule, user.id, record_id), payload)


@router.delete("/schedules/{record_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_schedule(record_id: int, db: DbSession, user: PlannerUser):
    return delete_record(db, owned_record(db, PlannerSchedule, user.id, record_id))


@router.post("/events", response_model=EventOut, status_code=status.HTTP_201_CREATED)
def create_event(payload: EventInput, db: DbSession, user: PlannerUser):
    return save_record(db, PlannerEvent(owner_id=user.id), payload)


@router.put("/events/{record_id}", response_model=EventOut)
def update_event(record_id: int, payload: EventInput, db: DbSession, user: PlannerUser):
    return save_record(db, owned_record(db, PlannerEvent, user.id, record_id), payload)


@router.delete("/events/{record_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_event(record_id: int, db: DbSession, user: PlannerUser):
    return delete_record(db, owned_record(db, PlannerEvent, user.id, record_id))


@router.get("/tasks", response_model=list[TaskOut])
def list_tasks(db: DbSession, user: PlannerUser):
    return list(
        db.scalars(
            select(PlannerTask)
            .where(PlannerTask.owner_id == user.id)
            .order_by(PlannerTask.completed, PlannerTask.due_date.is_(None), PlannerTask.due_date, PlannerTask.id.desc())
        )
    )


@router.post("/tasks", response_model=TaskOut, status_code=status.HTTP_201_CREATED)
def create_task(payload: TaskInput, db: DbSession, user: PlannerUser):
    return save_task(db, PlannerTask(owner_id=user.id), payload)


@router.put("/tasks/{record_id}", response_model=TaskOut)
def update_task(record_id: int, payload: TaskInput, db: DbSession, user: PlannerUser):
    return save_task(db, owned_record(db, PlannerTask, user.id, record_id), payload)


def save_task(db: Session, task: PlannerTask, payload: TaskInput) -> PlannerTask:
    for field in ("title", "notes", "due_date", "show_on_calendar", "completed"):
        setattr(task, field, getattr(payload, field))
    for field in ("priority", "color"):
        if field in payload.model_fields_set:
            setattr(task, field, getattr(payload, field))
    if payload.status is not None:
        task.status = payload.status
    return save_record(db, task)


@router.patch("/tasks/{record_id}/completion", response_model=TaskOut)
def update_task_completion(record_id: int, payload: TaskCompletion, db: DbSession, user: PlannerUser):
    return save_record(db, owned_record(db, PlannerTask, user.id, record_id), payload)


@router.patch("/tasks/{record_id}/status", response_model=TaskOut)
def update_task_status(record_id: int, payload: TaskStatusChange, db: DbSession, user: PlannerUser):
    return save_record(db, owned_record(db, PlannerTask, user.id, record_id), payload)


@router.delete("/tasks/{record_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_task(record_id: int, db: DbSession, user: PlannerUser):
    return delete_record(db, owned_record(db, PlannerTask, user.id, record_id))
