from datetime import date, datetime, time, timedelta
from typing import Annotated, TypeVar

from fastapi import APIRouter, Depends, HTTPException, Response, status
from pydantic import BaseModel
from sqlalchemy import Boolean, CheckConstraint, Date, ForeignKey, Index, Integer, String, Time, select
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Mapped, Session, mapped_column

from .auth import User, current_user
from .db import Base, ensure_columns, get_db
from .planner_domain import (
    MANILA,
    EventInput,
    EventOccurrence,
    EventOut,
    Occurrence,
    PlannerColor,
    PlannerOverview,
    ScheduleInput,
    ScheduleOut,
    TaskCompletion,
    TaskInput,
    TaskOccurrence,
    TaskOut,
    TaskPriority,
    TaskStage,
    TaskStatus,
    TaskStatusChange,
    schedule_occurrences,
    sort_occurrences,
    upcoming_occurrences,
)

router = APIRouter(prefix="/planner", tags=["Planner"])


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


def ensure_task_board_columns(engine: Engine) -> None:
    ensure_columns(engine, PlannerTask.__table__, ("stage", "priority", "color"))


def ensure_schedule_columns(engine: Engine) -> None:
    ensure_columns(engine, PlannerSchedule.__table__, ("weekday_mask",))


DbSession = Annotated[Session, Depends(get_db)]
PlannerUser = Annotated[User, Depends(current_user)]
Record = TypeVar("Record", PlannerSchedule, PlannerEvent, PlannerTask)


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
    occurrences: list[Occurrence] = [
        occurrence
        for schedule in schedules
        for occurrence in schedule_occurrences(ScheduleOut.model_validate(schedule), start, end)
    ]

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

    return sort_occurrences(occurrences)


@router.get("/calendar", response_model=list[Occurrence])
def get_calendar(start: date, end: date, db: DbSession, user: PlannerUser):
    if not 0 <= (end - start).days < 93:
        raise HTTPException(422, "Choose a range of up to 93 days.")
    return calendar_occurrences(db, user.id, start, end)


@router.get("/overview", response_model=PlannerOverview)
def get_overview(db: DbSession, user: PlannerUser):
    now = datetime.now(MANILA)
    occurrences = calendar_occurrences(db, user.id, now.date(), now.date() + timedelta(days=60), include_tasks=False)
    return PlannerOverview(upcoming=upcoming_occurrences(occurrences, now), tasks=open_tasks(db, user.id))


def open_tasks(db: Session, owner_id: int) -> list[TaskOut]:
    tasks = db.scalars(
        select(PlannerTask)
        .where(PlannerTask.owner_id == owner_id, PlannerTask.completed.is_(False))
        .order_by(PlannerTask.due_date.is_(None), PlannerTask.due_date, PlannerTask.id.desc())
        .limit(4)
    )
    return [TaskOut.model_validate(task) for task in tasks]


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
def list_tasks(db: DbSession, user: PlannerUser, open_only: bool = False):
    if open_only:
        return open_tasks(db, user.id)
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
