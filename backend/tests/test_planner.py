import json
from datetime import datetime, timezone

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, event, inspect
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

from app import planner, planner_lessons
from app.auth import StaffSession, User, epoch, token_digest
from app.db import Base, get_db

SCHEDULE = {
    "title": "Mathematics",
    "class_name": "Grade 7 – Mabini",
    "weekday": 0,
    "start_time": "08:00",
    "end_time": "09:00",
    "effective_start": "2026-12-07",
    "effective_end": "2026-12-21",
}
EVENT = {"title": "Faculty meeting", "event_date": "2026-12-14"}
TASK = {"title": "Submit grades", "due_date": "2026-12-14"}
OTHER_STAFF = {"Authorization": "Bearer planner-test-2"}


@pytest.fixture
def client():
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)

    @event.listens_for(engine, "connect")
    def foreign_keys(connection, _):
        connection.execute("PRAGMA foreign_keys=ON")

    Base.metadata.create_all(engine)
    with Session(engine) as db:
        db.add_all(
            User(id=id, name=f"Staff {id}", email=f"staff{id}@example.test", role=role, password_hash="unused")
            for id, role in [(1, "adviser"), (2, "registrar")]
        )
        db.flush()
        db.add_all(
            StaffSession(token_digest=token_digest(f"planner-test-{id}"), user_id=id, expires_at=epoch() + 3600)
            for id in (1, 2)
        )
        db.commit()

    def test_db():
        with Session(engine) as db:
            yield db

    app = FastAPI()
    app.dependency_overrides[get_db] = test_db
    app.include_router(planner.router, prefix="/api")
    app.include_router(planner_lessons.router, prefix="/api")
    with TestClient(
        app, base_url="http://testserver/api/planner/", headers={"Authorization": "Bearer planner-test-1"}
    ) as test_client:
        yield test_client
    engine.dispose()


def create(client, collection, payload):
    response = client.post(collection, json=payload)
    assert response.status_code == 201, response.text
    return response.json()["id"]


def calendar(client, start="2026-12-01", end="2026-12-31", **options):
    return client.get("calendar", params={"start": start, "end": end}, **options)


def test_calendar_expands_inclusive_school_dates_and_respects_deadline_visibility(client):
    schedule_id = create(client, "schedules", SCHEDULE)
    event_id = create(client, "events", EVENT)
    task_id = create(client, "tasks", TASK)
    create(client, "tasks", TASK | {"show_on_calendar": False})
    create(client, "tasks", {"title": "No deadline"})

    occurrences = calendar(client).json()
    assert [(entry["day"], entry["item"]["id"]) for entry in occurrences if entry["kind"] == "schedule"] == [
        ("2026-12-07", schedule_id), ("2026-12-14", schedule_id), ("2026-12-21", schedule_id),
    ]
    assert [(entry["kind"], entry["item"]["id"]) for entry in occurrences if entry["day"] == "2026-12-14"] == [
        ("event", event_id), ("task", task_id), ("schedule", schedule_id),
    ]
    assert client.put(f"events/{event_id}", json=EVENT | {
        "event_date": "2026-12-15", "start_time": "14:00", "end_time": "15:00",
    }).status_code == 200
    assert client.put(f"schedules/{schedule_id}", json=SCHEDULE | {"weekday": 1}).status_code == 200
    assert client.patch(f"tasks/{task_id}/completion", json={"completed": True}).json()["completed"] is True
    assert [entry["kind"] for entry in calendar(client, "2026-12-15", "2026-12-15").json()] == ["schedule", "event"]
    assert client.put(f"tasks/{task_id}", json=TASK | {"due_date": None, "completed": True}).status_code == 200
    assert calendar(client, "2026-12-14", "2026-12-14").json() == []
    for collection, item_id in (("tasks", task_id), ("events", event_id), ("schedules", schedule_id)):
        assert client.delete(f"{collection}/{item_id}").status_code == 204
    assert calendar(client).json() == []


def test_recurring_class_uses_one_record_for_all_selected_weekdays(client):
    payload = {key: value for key, value in SCHEDULE.items() if key != "weekday"}
    for bad_days in ([], [1, 1], [1, 7], [True]):
        assert client.post("schedules", json=payload | {"weekdays": bad_days}).status_code == 422
    assert client.post("schedules", json=payload | {
        "weekdays": [0, 4], "effective_end": "2026-12-09",
    }).status_code == 422

    schedule_id = create(client, "schedules", payload | {"weekdays": [4, 0, 2]})
    [schedule] = client.get("schedules").json()
    assert schedule["weekdays"] == [0, 2, 4]
    assert schedule["weekday"] == 0
    entries = calendar(client, "2026-12-07", "2026-12-13").json()
    assert [(entry["day"], entry["item"]["id"]) for entry in entries] == [
        ("2026-12-07", schedule_id), ("2026-12-09", schedule_id), ("2026-12-11", schedule_id),
    ]

    lesson_path = f"lessons/schedule/{schedule_id}"
    for day, title in [("2026-12-07", "Monday lesson"), ("2026-12-09", "Wednesday lesson")]:
        assert client.put(lesson_path, params={"day": day}, data={"details": json.dumps({"title": title})}).status_code == 200
    assert client.get(lesson_path, params={"day": "2026-12-09"}).json()["title"] == "Wednesday lesson"
    assert client.get(lesson_path, params={"day": "2026-12-07"}).json()["title"] == "Monday lesson"
    assert client.get(lesson_path, params={"day": "2026-12-08"}).status_code == 404

    updated = client.put(f"schedules/{schedule_id}", json=payload | {"weekdays": [4, 2]}).json()
    assert updated["weekdays"] == [2, 4]
    assert client.get(lesson_path, params={"day": "2026-12-07"}).status_code == 404
    assert client.get(lesson_path, params={"day": "2026-12-09"}).json()["title"] == "Wednesday lesson"
    legacy = client.put(f"schedules/{schedule_id}", json=SCHEDULE).json()
    assert legacy["weekdays"] == [0]
    assert client.get(lesson_path, params={"day": "2026-12-07"}).json()["title"] == "Monday lesson"


def test_every_planner_query_and_mutation_is_owner_scoped(client):
    for collection, payload in (("schedules", SCHEDULE), ("events", EVENT), ("tasks", TASK)):
        item_id = create(client, collection, payload)
        path = f"{collection}/{item_id}"
        assert client.put(path, json=payload, headers=OTHER_STAFF).status_code == 404
        assert client.delete(path, headers=OTHER_STAFF).status_code == 404
        if collection == "tasks":
            assert client.patch(f"{path}/completion", json={"completed": True}, headers=OTHER_STAFF).status_code == 404
            assert client.patch(f"{path}/status", json={"status": "in_progress"}, headers=OTHER_STAFF).status_code == 404
    assert calendar(client, headers=OTHER_STAFF).json() == []
    assert client.get("schedules", headers=OTHER_STAFF).json() == []
    assert client.get("tasks", headers=OTHER_STAFF).json() == []
    assert client.get("overview", headers=OTHER_STAFF).json() == {"upcoming": [], "tasks": []}
    assert client.get("tasks", headers={"Authorization": ""}).status_code == 401


def test_invalid_ranges_and_non_local_times_are_rejected(client):
    for patch in (
        {"weekday": 7},
        {"effective_end": "2026-12-06"},
        {"effective_start": "2026-12-08", "effective_end": "2026-12-09"},
        {"end_time": "08:00"},
        {"start_time": "08:00+08:00"},
        {"start_time": "08:00:30"},
    ):
        assert client.post("schedules", json=SCHEDULE | patch).status_code == 422
    assert client.post("events", json=EVENT | {"start_time": "09:00"}).status_code == 422
    assert client.post("tasks", json=TASK | {"owner_id": 2}).status_code == 422
    assert calendar(client, "2026-12-02", "2026-12-01").status_code == 422
    assert calendar(client, "2026-01-01", "2027-01-01").status_code == 422


def test_task_board_tracks_status_priority_and_calendar_completion(client):
    task_id = create(client, "tasks", TASK | {"status": "in_progress", "priority": "high", "color": "mint"})
    path = f"tasks/{task_id}"
    task = client.get("tasks").json()[0]
    assert (task["status"], task["priority"], task["completed"]) == ("in_progress", "high", False)
    assert task["color"] == "mint"

    reviewed = client.put(path, json=TASK | {"status": "in_review", "priority": "urgent"}).json()
    assert (reviewed["status"], reviewed["priority"]) == ("in_review", "urgent")
    completed = client.patch(f"{path}/status", json={"status": "completed"}).json()
    assert (completed["status"], completed["completed"]) == ("completed", True)
    assert calendar(client).json()[0]["item"] == completed

    reopened = client.patch(f"{path}/completion", json={"completed": False}).json()
    assert (reopened["status"], reopened["priority"], reopened["completed"]) == ("in_review", "urgent", False)
    legacy_update = client.put(path, json=TASK | {"completed": True}).json()
    assert (legacy_update["status"], legacy_update["priority"]) == ("completed", "urgent")
    assert legacy_update["color"] == "mint"
    assert client.patch(f"{path}/completion", json={"completed": False}).json()["status"] == "in_review"


def test_task_board_rejects_invalid_status_and_priority(client):
    assert client.post("tasks", json=TASK | {"priority": "invalid"}).status_code == 422
    assert client.post("tasks", json=TASK | {"status": "completed", "completed": False}).status_code == 422
    task_id = create(client, "tasks", TASK)
    assert client.patch(f"tasks/{task_id}/status", json={"status": "invalid"}).status_code == 422


def test_task_board_upgrades_existing_tasks_without_losing_completion():
    engine = create_engine("sqlite://")
    try:
        with engine.begin() as connection:
            connection.exec_driver_sql("CREATE TABLE planner_tasks (id INTEGER PRIMARY KEY, completed BOOLEAN NOT NULL)")
            connection.exec_driver_sql("INSERT INTO planner_tasks (id, completed) VALUES (1, 0), (2, 1)")
        planner.ensure_task_board_columns(engine)
        planner.ensure_task_board_columns(engine)
        assert {column["name"] for column in inspect(engine).get_columns("planner_tasks")} == {
            "id", "completed", "stage", "priority", "color",
        }
        with engine.begin() as connection:
            assert connection.exec_driver_sql("SELECT completed, stage, priority, color FROM planner_tasks ORDER BY id").all() == [
                (0, "not_started", "normal", "lavender"), (1, "not_started", "normal", "lavender"),
            ]
            for field in ("stage", "priority"):
                with pytest.raises(IntegrityError):
                    connection.exec_driver_sql(f"UPDATE planner_tasks SET {field} = 'invalid' WHERE id = 1")
    finally:
        engine.dispose()


def test_schedule_upgrade_preserves_legacy_weekday():
    engine = create_engine("sqlite://")
    try:
        with engine.begin() as connection:
            connection.exec_driver_sql("CREATE TABLE planner_schedules (id INTEGER PRIMARY KEY, weekday INTEGER NOT NULL)")
            connection.exec_driver_sql("INSERT INTO planner_schedules (id, weekday) VALUES (10, 4)")

        planner.ensure_schedule_columns(engine)
        planner.ensure_schedule_columns(engine)
        with engine.begin() as connection:
            weekday, mask = connection.exec_driver_sql("SELECT weekday, weekday_mask FROM planner_schedules WHERE id = 10").one()
            assert planner.PlannerSchedule(weekday=weekday, weekday_mask=mask).weekdays == [4]
            with pytest.raises(IntegrityError):
                connection.exec_driver_sql("UPDATE planner_schedules SET weekday_mask = 128")
    finally:
        engine.dispose()


def test_recurring_lesson_is_private_and_specific_to_one_occurrence(client):
    schedule_id = create(client, "schedules", SCHEDULE)
    path = f"lessons/schedule/{schedule_id}"
    params = {"day": "2026-12-14"}
    details = {"title": "Fractions", "description": "Use visual models", "assignments": ["Warm-up", "Practice"]}
    pdf = b"%PDF-1.7\nsynthetic lesson attachment"
    empty = client.get(path, params=params).json()
    assert empty["assignments"] == []
    assert empty["attachment_size"] is None
    saved = client.put(path, params=params, data={"details": json.dumps(details)}, files={
        "file": ("Lesson plan.pdf", pdf, "application/pdf"),
    })
    assert saved.status_code == 200, saved.text
    expected = details | {
        "attachment_name": "Lesson plan.pdf", "attachment_type": "application/pdf", "attachment_size": len(pdf),
    }
    assert saved.json() == expected
    assert client.get(path, params=params).json() == expected
    attachment = client.get(f"{path}/attachment", params=params)
    assert attachment.content == pdf
    assert attachment.headers["content-type"] == "application/pdf"
    assert attachment.headers["cache-control"] == "no-store"
    assert client.get(path, params={"day": "2026-12-21"}).json()["title"] == ""
    assert client.get(path, params={"day": "2026-12-15"}).status_code == 404
    assert client.get(path, params=params, headers=OTHER_STAFF).status_code == 404
    assert client.get(f"{path}/attachment", params=params, headers=OTHER_STAFF).status_code == 404
    assert client.put(path, params=params, headers=OTHER_STAFF, data={"details": "{}"}).status_code == 404

    updated = client.put(path, params=params, data={"details": json.dumps(details | {"title": "Equivalent fractions"})})
    assert updated.json() == expected | {"title": "Equivalent fractions"}
    removed = client.put(path, params=params, data={"details": json.dumps(details | {"remove_attachment": True})})
    assert removed.status_code == 200
    assert removed.json()["attachment_size"] is None
    assert client.get(f"{path}/attachment", params=params).status_code == 404


def test_event_and_task_lessons_follow_rescheduled_entries(client, monkeypatch):
    event_id = create(client, "events", EVENT)
    task_id = create(client, "tasks", TASK)
    for kind, entry_id in [("event", event_id), ("task", task_id)]:
        path = f"lessons/{kind}/{entry_id}"
        assert client.put(path, data={"details": '{"title":"Activity"}'}).status_code == 200
        assert client.put(path, data={"details": '{"assignments":[" "]}'}).status_code == 422
        assert client.put(path, data={"details": '{"title":"Rejected"}'}, files={
            "file": ("bad.pdf", b"<html>not a PDF</html>", "application/pdf"),
        }).status_code == 422
        assert client.get(path).json()["title"] == "Activity"
    assert client.put(f"events/{event_id}", json=EVENT | {"event_date": "2026-12-15"}).status_code == 200
    assert client.get(f"lessons/event/{event_id}").json()["title"] == "Activity"
    assert client.put(f"tasks/{task_id}", json=TASK | {"due_date": "2026-12-15", "color": "rose"}).status_code == 200
    assert client.get(f"lessons/task/{task_id}").json()["title"] == "Activity"
    monkeypatch.setattr(planner_lessons, "MAX_REQUEST_BYTES", 400)
    assert client.put(f"lessons/task/{task_id}", data={"details": "{}"}, files={
        "file": ("large.pdf", b"%PDF-" + b"0" * 500, "application/pdf"),
    }).status_code == 413
    assert client.delete(f"tasks/{task_id}").status_code == 204
    assert client.get(f"lessons/task/{task_id}").status_code == 404


def test_preview_uses_manila_today_and_skips_ended_events_and_completed_tasks(client, monkeypatch):
    class FrozenDateTime(datetime):
        @classmethod
        def now(cls, tz=None):
            return cls(2026, 12, 31, 16, 30, tzinfo=timezone.utc).astimezone(tz)

    monkeypatch.setattr(planner, "datetime", FrozenDateTime)
    create(client, "events", {"title": "Yesterday in Manila", "event_date": "2026-12-31"})
    create(client, "events", {
        "title": "Already ended", "event_date": "2027-01-01", "start_time": "00:00", "end_time": "00:15",
    })
    create(client, "events", {"title": "New Year", "event_date": "2027-01-01"})
    create(client, "events", {
        "title": "Later today", "event_date": "2027-01-01", "start_time": "08:00", "end_time": "09:00",
    })
    create(client, "tasks", {"title": "Completed", "due_date": "2026-12-31", "completed": True})
    create(client, "tasks", {"title": "Undated"})
    create(client, "tasks", {"title": "New Year deadline", "due_date": "2027-01-01"})

    overview = client.get("overview").json()
    assert [entry["item"]["title"] for entry in overview["upcoming"]] == ["New Year", "Later today"]
    assert [task["title"] for task in overview["tasks"]] == ["New Year deadline", "Undated"]
    assert overview["tasks"][0]["due_date"] == "2027-01-01"
    assert client.get("tasks?open_only=true").json() == overview["tasks"]
    assert len(client.get("tasks").json()) == 3
