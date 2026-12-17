from collections.abc import Iterable, Iterator
from datetime import date, datetime, time, timedelta
from typing import Annotated, Literal, Self
from zoneinfo import ZoneInfo

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, field_validator, model_validator

MANILA = ZoneInfo("Asia/Manila")
PlannerColor = Literal["lavender", "mint", "peach", "blue", "rose"]
TaskStage = Literal["not_started", "in_progress", "in_review"]
TaskStatus = Literal["not_started", "in_progress", "in_review", "completed"]
TaskPriority = Literal["low", "normal", "high", "urgent"]
PlannerName = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=120)]
Notes = Annotated[str, StringConstraints(strip_whitespace=True, max_length=1000)]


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


class PlannerOverview(BaseModel):
    upcoming: list[Occurrence]
    tasks: list[TaskOut]


def schedule_occurrences(item: ScheduleOut, start: date, end: date) -> Iterator[ScheduleOccurrence]:
    first = max(start, item.effective_start)
    last = min(end, item.effective_end)
    for weekday in item.weekdays:
        weekday_offset = (weekday - first.weekday()) % 7
        for days in range(weekday_offset, (last - first).days + 1, 7):
            yield ScheduleOccurrence(day=first + timedelta(days=days), item=item)


def sort_occurrences(occurrences: Iterable[Occurrence]) -> list[Occurrence]:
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


def upcoming_occurrences(occurrences: Iterable[Occurrence], now: datetime) -> list[Occurrence]:
    upcoming = []
    today = now.date()
    for occurrence in occurrences:
        end_time = getattr(occurrence.item, "end_time", None)
        if occurrence.day != today or end_time is None or end_time > now.time():
            upcoming.append(occurrence)
            if len(upcoming) == 4:
                break
    return upcoming
