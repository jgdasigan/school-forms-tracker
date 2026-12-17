from collections.abc import Iterator
from datetime import date, datetime, timedelta
from typing import Annotated, Literal

from botocore.exceptions import BotoCoreError, ClientError
from fastapi import APIRouter, Depends, HTTPException, Response, status

from .aws_files import file_store, require_key
from .aws_workspace import Staff, records_table
from .planner_domain import (
    MANILA,
    EventInput,
    EventOccurrence,
    EventOut,
    Occurrence,
    PlannerOverview,
    ScheduleInput,
    ScheduleOut,
    TaskCompletion,
    TaskInput,
    TaskOccurrence,
    TaskOut,
    TaskStatus,
    TaskStatusChange,
    schedule_occurrences,
    sort_occurrences,
    upcoming_occurrences,
)

router = APIRouter(prefix="/planner", tags=["Planner"])
RecordKind = Literal["SCHEDULE", "EVENT", "TASK"]

SCHEDULE_END_PREFIX = "SCHEDULE_END#"
EVENT_DAY_PREFIX = "EVENT_DAY#"
TASK_DAY_PREFIX = "TASK_DAY#"
TASK_BOARD_PREFIX = "TASK_BOARD#"
OPEN_TASKS_PREFIX = f"{TASK_BOARD_PREFIX}0#"
MAX_RECORD_ID = 2**53 - 1
WRITE_ATTEMPTS = 5


def projection_keys(kind: RecordKind, data: dict) -> set[str]:
    record_id = int(data["id"])
    if kind == "SCHEDULE":
        return {f"{SCHEDULE_END_PREFIX}{data['effective_end']}#{record_id}"}
    if kind == "EVENT":
        return {f"{EVENT_DAY_PREFIX}{data['event_date']}#{record_id}"}

    due_date = data["due_date"]
    # Reverse the ID within a due date so the board and overview put newer tasks first.
    reverse_id = MAX_RECORD_ID - record_id
    keys = {f"{TASK_BOARD_PREFIX}{int(data['completed'])}#{due_date or 'UNDATED'}#{reverse_id:016d}"}
    if due_date is not None and data["show_on_calendar"]:
        keys.add(f"{TASK_DAY_PREFIX}{due_date}#{record_id}")
    return keys


def revision_matches(item: dict) -> dict:
    return {
        "ConditionExpression": "revision = :revision",
        "ExpressionAttributeValues": {":revision": item["revision"]},
    }


def lesson_prefix(kind: RecordKind, record_id: int) -> str:
    return f"LESSON#{kind}#{record_id}#"


def delete_lesson_attachment(key: str) -> None:
    require_key(key, "files")
    files = file_store()
    files.client.delete_object(Bucket=files.bucket, Key=key)


class PlannerStore:
    def __init__(self, table, subject: str):
        self.table = table
        self.partition = f"PLANNER#{subject}"

    def _key(self, sort_key: str) -> dict[str, str]:
        return {"pk": self.partition, "sk": sort_key}

    def _get(self, sort_key: str) -> dict | None:
        return self.table.get_item(Key=self._key(sort_key), ConsistentRead=True).get("Item")

    def _query_items(self, condition: str, values: dict, *, limit: int | None = None) -> Iterator[dict]:
        query = {
            "KeyConditionExpression": f"pk = :partition AND {condition}",
            "ExpressionAttributeValues": {":partition": self.partition, **values},
            "ConsistentRead": True,
        }
        remaining = limit
        while True:
            if remaining is not None:
                query["Limit"] = remaining
            page = self.table.query(**query)
            yield from page["Items"]
            if remaining is not None:
                remaining -= len(page["Items"])
                if remaining <= 0:
                    return
            if not (cursor := page.get("LastEvaluatedKey")):
                return
            query["ExclusiveStartKey"] = cursor

    def _query(self, condition: str, values: dict, *, limit: int | None = None) -> Iterator[dict]:
        for item in self._query_items(condition, values, limit=limit):
            yield item["data"]

    def _by_prefix(self, prefix: str, *, limit: int | None = None) -> Iterator[dict]:
        return self._query("begins_with(sk, :prefix)", {":prefix": prefix}, limit=limit)

    def _by_date(self, prefix: str, start: date, end: date) -> Iterator[dict]:
        # A dollar sign sorts immediately after the hash that separates the date and ID.
        return self._query("sk BETWEEN :first AND :last", {":first": f"{prefix}{start}#", ":last": f"{prefix}{end}$"})

    def list_schedules(self) -> list[ScheduleOut]:
        return sorted(
            map(schedule_out, self._by_prefix(SCHEDULE_END_PREFIX)),
            key=lambda item: (-item.effective_end.toordinal(), item.weekday, item.start_time, item.id),
        )

    def list_tasks(self) -> list[TaskOut]:
        return list(map(task_out, self._by_prefix(TASK_BOARD_PREFIX)))

    def next_open_tasks(self) -> list[TaskOut]:
        return list(map(task_out, self._by_prefix(OPEN_TASKS_PREFIX, limit=4)))

    def calendar(self, start: date, end: date, *, include_tasks: bool = True) -> list[Occurrence]:
        occurrences: list[Occurrence] = [
            occurrence
            # Recurrences are indexed by their last date to skip expired schedules without materializing every day.
            for data in self._by_date(SCHEDULE_END_PREFIX, start, date.max)
            if data["effective_start"] <= end.isoformat()
            for occurrence in schedule_occurrences(schedule_out(data), start, end)
        ]
        for data in self._by_date(EVENT_DAY_PREFIX, start, end):
            event = EventOut.model_validate(data)
            occurrences.append(EventOccurrence(day=event.event_date, item=event))
        if include_tasks:
            for data in self._by_date(TASK_DAY_PREFIX, start, end):
                task = task_out(data)
                if task.due_date is not None:
                    occurrences.append(TaskOccurrence(day=task.due_date, item=task))
        return sort_occurrences(occurrences)

    def _put(self, sort_key: str, attributes: dict, **condition) -> dict:
        return {"Put": {"TableName": self.table.name, "Item": {**self._key(sort_key), **attributes}, **condition}}

    def _delete(self, sort_key: str, **condition) -> dict:
        return {"Delete": {"TableName": self.table.name, "Key": self._key(sort_key), **condition}}

    def _check(self, sort_key: str, **condition) -> dict:
        return {"ConditionCheck": {"TableName": self.table.name, "Key": self._key(sort_key), **condition}}

    def _write(self, operations: list[dict]) -> bool:
        try:
            # The table resource client serializes native Python values even for transaction operations.
            self.table.meta.client.transact_write_items(TransactItems=operations)
        except ClientError as error:
            if error.response["Error"]["Code"] != "TransactionCanceledException":
                raise
            reasons = {reason["Code"] for reason in error.response.get("CancellationReasons", [])} - {"None"}
            if reasons and reasons <= {"ConditionalCheckFailed", "TransactionConflict"}:
                return False
            raise
        return True

    def create(self, kind: RecordKind, fields: dict) -> dict:
        counter_key = f"COUNTER#{kind}"
        absent = {"ConditionExpression": "attribute_not_exists(pk)"}
        for _ in range(WRITE_ATTEMPTS):
            counter = self._get(counter_key)
            previous_id = int(counter["last_id"]) if counter is not None else 0
            record_id = previous_id + 1
            if record_id > MAX_RECORD_ID:
                raise HTTPException(status.HTTP_409_CONFLICT, "No more planner item IDs are available.")
            counter_condition = absent if counter is None else {
                "ConditionExpression": "last_id = :previous",
                "ExpressionAttributeValues": {":previous": previous_id},
            }
            data = {**fields, "id": record_id}
            operations = [
                self._put(counter_key, {"last_id": record_id}, **counter_condition),
                self._put(f"{kind}#{record_id}", {"data": data, "revision": 1}, **absent),
                *(self._put(key, {"data": data}, **absent) for key in sorted(projection_keys(kind, data))),
            ]
            if self._write(operations):
                return data
        raise concurrent_write()

    def _record_key(self, kind: RecordKind, record_id: int) -> str:
        if not 1 <= record_id <= MAX_RECORD_ID:
            raise not_found()
        return f"{kind}#{record_id}"

    def _lesson_target(self, kind: RecordKind, record_id: int, day: date | None) -> tuple[dict, str]:
        record = self._get(self._record_key(kind, record_id))
        if record is None or record.get("deleted"):
            raise not_found()
        prefix = lesson_prefix(kind, record_id)
        if kind != "SCHEDULE":
            return record, prefix
        data = record["data"]
        if (
            day is None
            or not data["effective_start"] <= day.isoformat() <= data["effective_end"]
            or day.weekday() not in data["weekdays"]
        ):
            raise HTTPException(404, "Class occurrence not found.")
        return record, f"{prefix}{day}"

    def get_lesson(self, kind: RecordKind, record_id: int, day: date | None) -> dict:
        _, lesson_key = self._lesson_target(kind, record_id, day)
        item = self._get(lesson_key)
        return item["data"] if item else {}

    def check_lesson_target(self, kind: RecordKind, record_id: int, day: date | None) -> None:
        self._lesson_target(kind, record_id, day)

    def save_lesson(self, kind: RecordKind, record_id: int, day: date | None, changes: dict) -> tuple[dict, str | None]:
        for _ in range(WRITE_ATTEMPTS):
            record, lesson_key = self._lesson_target(kind, record_id, day)
            lesson = self._get(lesson_key)
            previous = lesson["data"] if lesson else {}
            data = previous | changes
            condition = revision_matches(lesson) if lesson else {"ConditionExpression": "attribute_not_exists(pk)"}
            operations = [
                self._check(record["sk"], **revision_matches(record)),
                self._put(lesson_key, {"data": data, "revision": int(lesson["revision"]) + 1 if lesson else 1}, **condition),
            ]
            if self._write(operations):
                old_attachment = previous.get("attachment")
                obsolete = old_attachment["key"] if old_attachment and old_attachment != data.get("attachment") else None
                return data, obsolete
        raise concurrent_write()

    def _purge_lessons(self, kind: RecordKind, record_id: int) -> None:
        prefix = lesson_prefix(kind, record_id)
        for item in self._query_items("begins_with(sk, :prefix)", {":prefix": prefix}):
            if attachment := item["data"].get("attachment"):
                delete_lesson_attachment(attachment["key"])
            self.table.delete_item(Key=self._key(item["sk"]))

    def _finish_delete(self, kind: RecordKind, record_id: int, record: dict) -> dict:
        # Keep the tombstone until cleanup succeeds so retrying DELETE can resume it.
        try:
            self._purge_lessons(kind, record_id)
            self.table.delete_item(Key=self._key(record["sk"]))
        except (BotoCoreError, ClientError) as error:
            raise HTTPException(503, "Planner item cleanup did not finish. Retry the deletion.") from error
        return record["data"]

    def mutate(self, kind: RecordKind, record_id: int, changes: dict | None) -> dict:
        record_key = self._record_key(kind, record_id)
        for _ in range(WRITE_ATTEMPTS):
            current = self._get(record_key)
            if current is None:
                raise not_found()
            if current.get("deleted"):
                if changes is None:
                    return self._finish_delete(kind, record_id, current)
                raise not_found()
            revision = int(current["revision"])
            condition = revision_matches(current)
            data = current["data"]
            old_keys = projection_keys(kind, data)
            if changes is None:
                new_keys = set()
                tombstone = {**current, "deleted": True, "revision": revision + 1}
                operations = [self._put(record_key, tombstone, **condition)]
            else:
                data = data | changes
                new_keys = projection_keys(kind, data)
                operations = [
                    self._put(record_key, {"data": data, "revision": revision + 1}, **condition),
                    *(self._put(key, {"data": data}) for key in sorted(new_keys)),
                ]
            operations.extend(self._delete(key) for key in sorted(old_keys - new_keys))
            if self._write(operations):
                if changes is None:
                    return self._finish_delete(kind, record_id, tombstone)
                return data
        raise concurrent_write()


def not_found() -> HTTPException:
    return HTTPException(status.HTTP_404_NOT_FOUND, "Planner item not found.")


def concurrent_write() -> HTTPException:
    return HTTPException(status.HTTP_409_CONFLICT, "Planner item changed. Please try again.")


def schedule_out(data: dict) -> ScheduleOut:
    # DynamoDB returns numbers as Decimal, but API weekday input deliberately requires strict integers.
    return ScheduleOut.model_validate(data | {"weekdays": [int(day) for day in data["weekdays"]]})


def schedule_fields(payload: ScheduleInput) -> dict:
    return payload.model_dump(mode="json") | {"weekday": payload.weekdays[0]}


def task_out(data: dict) -> TaskOut:
    fields = {key: value for key, value in data.items() if key != "stage"}
    return TaskOut.model_validate(fields | {"status": "completed" if data["completed"] else data["stage"]})


def task_status_changes(task_status: TaskStatus) -> dict:
    if task_status == "completed":
        return {"completed": True}
    return {"completed": False, "stage": task_status}


def task_fields(payload: TaskInput) -> dict:
    fields = payload.model_dump(
        mode="json",
        exclude={"status", *({"priority", "color"} - payload.model_fields_set)},
    )
    if payload.status is not None:
        fields.update(task_status_changes(payload.status))
    return fields


def get_planner_store(staff: Staff) -> PlannerStore:
    return PlannerStore(records_table(), staff.subject)


Store = Annotated[PlannerStore, Depends(get_planner_store)]


@router.get("/calendar", response_model=list[Occurrence])
def get_calendar(start: date, end: date, store: Store):
    if not 0 <= (end - start).days < 93:
        raise HTTPException(422, "Choose a range of up to 93 days.")
    return store.calendar(start, end)


@router.get("/overview", response_model=PlannerOverview)
def get_overview(store: Store):
    now = datetime.now(MANILA)
    today = now.date()
    occurrences = store.calendar(today, today + timedelta(days=60), include_tasks=False)
    return PlannerOverview(upcoming=upcoming_occurrences(occurrences, now), tasks=store.next_open_tasks())


@router.get("/schedules", response_model=list[ScheduleOut])
def list_schedules(store: Store):
    return store.list_schedules()


@router.post("/schedules", response_model=ScheduleOut, status_code=status.HTTP_201_CREATED)
def create_schedule(payload: ScheduleInput, store: Store):
    return schedule_out(store.create("SCHEDULE", schedule_fields(payload)))


@router.put("/schedules/{record_id}", response_model=ScheduleOut)
def update_schedule(record_id: int, payload: ScheduleInput, store: Store):
    return schedule_out(store.mutate("SCHEDULE", record_id, schedule_fields(payload)))


@router.delete("/schedules/{record_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_schedule(record_id: int, store: Store):
    store.mutate("SCHEDULE", record_id, None)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.post("/events", response_model=EventOut, status_code=status.HTTP_201_CREATED)
def create_event(payload: EventInput, store: Store):
    return store.create("EVENT", payload.model_dump(mode="json"))


@router.put("/events/{record_id}", response_model=EventOut)
def update_event(record_id: int, payload: EventInput, store: Store):
    return store.mutate("EVENT", record_id, payload.model_dump(mode="json"))


@router.delete("/events/{record_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_event(record_id: int, store: Store):
    store.mutate("EVENT", record_id, None)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.get("/tasks", response_model=list[TaskOut])
def list_tasks(store: Store, open_only: bool = False):
    return store.next_open_tasks() if open_only else store.list_tasks()


@router.post("/tasks", response_model=TaskOut, status_code=status.HTTP_201_CREATED)
def create_task(payload: TaskInput, store: Store):
    fields = {"stage": "not_started", "priority": payload.priority, "color": payload.color} | task_fields(payload)
    return task_out(store.create("TASK", fields))


@router.put("/tasks/{record_id}", response_model=TaskOut)
def update_task(record_id: int, payload: TaskInput, store: Store):
    return task_out(store.mutate("TASK", record_id, task_fields(payload)))


@router.patch("/tasks/{record_id}/completion", response_model=TaskOut)
def update_task_completion(record_id: int, payload: TaskCompletion, store: Store):
    return task_out(store.mutate("TASK", record_id, {"completed": payload.completed}))


@router.patch("/tasks/{record_id}/status", response_model=TaskOut)
def update_task_status(record_id: int, payload: TaskStatusChange, store: Store):
    return task_out(store.mutate("TASK", record_id, task_status_changes(payload.status)))


@router.delete("/tasks/{record_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_task(record_id: int, store: Store):
    store.mutate("TASK", record_id, None)
    return Response(status_code=status.HTTP_204_NO_CONTENT)
