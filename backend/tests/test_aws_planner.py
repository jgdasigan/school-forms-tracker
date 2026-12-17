import json
import sys
from datetime import datetime
from subprocess import run
from urllib.parse import parse_qs, urlsplit

import pytest
import requests
from botocore.exceptions import ClientError
from fastapi import FastAPI, Request
from fastapi.testclient import TestClient

boto3 = pytest.importorskip("boto3")
moto = pytest.importorskip("moto")

from app import aws_files, aws_planner, aws_planner_lessons, aws_transfers
from app.lesson_files import MAX_FILE_BYTES

SCHEDULE = {
    "title": "Mathematics",
    "class_name": "Grade 7",
    "weekday": 0,
    "start_time": "08:00",
    "end_time": "09:00",
    "effective_start": "2026-12-07",
    "effective_end": "2026-12-21",
}
EVENT = {"title": "Faculty meeting", "event_date": "2026-12-14"}
TASK = {"title": "Submit grades", "due_date": "2026-12-14"}
REGISTRAR = {"x-test-identity": "registrar"}
PDF = b"%PDF-1.7\nsynthetic lesson attachment"


@pytest.fixture
def table(monkeypatch):
    with moto.mock_aws():
        dynamodb = boto3.resource("dynamodb", region_name="us-east-1")
        records = dynamodb.create_table(
            TableName="records",
            KeySchema=[
                {"AttributeName": "pk", "KeyType": "HASH"},
                {"AttributeName": "sk", "KeyType": "RANGE"},
            ],
            AttributeDefinitions=[
                {"AttributeName": "pk", "AttributeType": "S"},
                {"AttributeName": "sk", "AttributeType": "S"},
            ],
            BillingMode="PAY_PER_REQUEST",
        )
        monkeypatch.setattr(aws_planner, "records_table", lambda: records)
        monkeypatch.setattr(aws_transfers, "records_table", lambda: records)
        monkeypatch.setattr("app.aws_workspace.records_table", lambda: records)
        yield records


@pytest.fixture
def files(table, monkeypatch):
    monkeypatch.setenv("AWS_DEFAULT_REGION", "us-east-1")
    monkeypatch.setenv("SMART_FILES_BUCKET", "planner-test-files")
    aws_files.file_store.cache_clear()
    files = aws_files.file_store()
    files.client.create_bucket(Bucket=files.bucket)
    yield files
    aws_files.file_store.cache_clear()


@pytest.fixture
def client(table):
    app = FastAPI()

    @app.middleware("http")
    async def simulate_gateway(request: Request, call_next):
        test_identity = request.headers.get("x-test-identity", "adviser")
        claims = {
            "adviser": {"sub": "teacher-1", "cognito:groups": "[adviser]", "token_use": "access"},
            "registrar": {"sub": "teacher-2", "cognito:groups": '["admin"]', "token_use": "access"},
            "outsider": {"sub": "teacher-1", "token_use": "access"},
            "id-token": {"sub": "teacher-1", "cognito:groups": ["adviser"], "token_use": "id"},
            "missing-sub": {"cognito:groups": ["adviser"], "token_use": "access"},
            "anonymous": {},
        }[test_identity]
        request.scope["aws.event"] = {"requestContext": {"authorizer": {"jwt": {"claims": claims}}}}
        return await call_next(request)

    app.include_router(aws_planner.router, prefix="/api")
    app.include_router(aws_planner_lessons.router, prefix="/api")
    app.include_router(aws_transfers.router, prefix="/api")
    with TestClient(app, base_url="http://testserver/api/planner/") as test_client:
        yield test_client


def create(client, collection, payload, **options):
    response = client.post(collection, json=payload, **options)
    assert response.status_code == 201, response.text
    return response.json()


def calendar(client, start="2026-12-01", end="2026-12-31", **options):
    response = client.get("calendar", params={"start": start, "end": end}, **options)
    assert response.status_code == 200, response.text
    return response.json()


def start_upload(client, data=PDF, filename="Lesson plan.PDF", purpose="lesson", **options):
    response = client.post("http://testserver/api/transfers", json={
        "purpose": purpose, "filename": filename, "content_type": "", "size": len(data),
    }, **options)
    assert response.status_code == 201, response.text
    return response.json()


def upload(client, data=PDF, filename="Lesson plan.PDF", purpose="lesson", **options):
    form = start_upload(client, data, filename, purpose, **options)
    response = requests.post(form["url"], data=form["fields"], files={"file": (filename, data)}, timeout=5)
    assert response.status_code == 204, response.text
    return form["upload_id"]


def save_lesson(client, path, details, *, upload_id=None, **options):
    body = {"details": json.dumps(details)}
    if upload_id is not None:
        # A string part has no filename, matching the browser's rewritten FormData.
        return client.put(path, files={key: (None, value) for key, value in (body | {"file": upload_id}).items()}, **options)
    return client.put(path, data=body, **options)


def final_keys(files):
    return {
        item["Key"]
        for item in files.client.list_objects_v2(Bucket=files.bucket, Prefix="files/").get("Contents", [])
    }


def test_calendar_and_lists_follow_date_moves_visibility_and_deletes(client):
    days_payload = {key: value for key, value in SCHEDULE.items() if key != "weekday"}
    schedule = create(client, "schedules", days_payload | {"weekdays": [4, 0, 2]})
    assert schedule["weekdays"] == [0, 2, 4]
    assert schedule["weekday"] == 0
    assert schedule["start_time"] == "08:00:00"
    assert client.get("schedules").json() == [schedule]

    event = create(client, "events", EVENT)
    task = create(client, "tasks", TASK)
    create(client, "tasks", TASK | {"show_on_calendar": False})
    create(client, "tasks", {"title": "No deadline"})
    assert [(entry["day"], entry["kind"]) for entry in calendar(client, "2026-12-12", "2026-12-19")] == [
        ("2026-12-14", "event"), ("2026-12-14", "task"), ("2026-12-14", "schedule"),
        ("2026-12-16", "schedule"), ("2026-12-18", "schedule"),
    ]

    schedule_path, event_path, task_path = (
        f"schedules/{schedule['id']}", f"events/{event['id']}", f"tasks/{task['id']}",
    )
    updated = client.put(schedule_path, json=SCHEDULE | {"weekday": 1, "effective_end": "2026-12-22"})
    assert updated.status_code == 200
    assert updated.json()["weekdays"] == [1]
    assert client.get("schedules").json() == [updated.json()]
    assert client.put(event_path, json=EVENT | {"event_date": "2026-12-15"}).status_code == 200
    assert client.put(task_path, json=TASK | {"due_date": None}).status_code == 200
    assert calendar(client, "2026-12-14", "2026-12-14") == []
    assert [entry["kind"] for entry in calendar(client, "2026-12-15", "2026-12-15")] == ["event", "schedule"]
    assert client.put(task_path, json=TASK | {"due_date": "2026-12-15"}).status_code == 200
    assert [entry["kind"] for entry in calendar(client, "2026-12-15", "2026-12-15")] == ["event", "task", "schedule"]

    for path in (task_path, event_path, schedule_path):
        deleted = client.delete(path)
        assert deleted.status_code == 204 and deleted.content == b""
        assert client.delete(path).status_code == 404
    assert calendar(client) == []
    assert client.get("schedules").json() == []
    assert create(client, "schedules", SCHEDULE)["id"] > schedule["id"]


def test_cognito_staff_roles_share_no_records_and_request_data_cannot_choose_owner(client):
    other_staff = {"x-test-identity": "registrar"}
    for collection, payload in (("schedules", SCHEDULE), ("events", EVENT), ("tasks", TASK)):
        record = create(client, collection, payload)
        assert client.post(collection, json=payload | {"owner_id": "teacher-2"}).status_code == 422
        path = f"{collection}/{record['id']}"
        assert client.put(path, json=payload, headers=other_staff).status_code == 404
        assert client.delete(path, headers=other_staff).status_code == 404
        if collection == "tasks":
            assert client.patch(f"{path}/completion", json={"completed": True}, headers=other_staff).status_code == 404
            assert client.patch(f"{path}/status", json={"status": "in_progress"}, headers=other_staff).status_code == 404

    assert calendar(client, headers=other_staff) == []
    assert client.get("schedules", headers=other_staff).json() == []
    assert client.get("tasks", headers=other_staff).json() == []
    assert client.get("overview", headers=other_staff).json() == {"upcoming": [], "tasks": []}
    create(client, "tasks", {"title": "Registrar only"}, headers=other_staff)
    assert [task["title"] for task in client.get("tasks").json()] == ["Submit grades"]
    for identity, expected in (("outsider", 403), ("id-token", 401), ("anonymous", 401), ("missing-sub", 401)):
        response = client.get("tasks", headers={"x-test-identity": identity, "Authorization": "Bearer unverified"})
        assert response.status_code == expected


def test_shared_validation_and_inclusive_range_edges(client):
    for changes in (
        {"weekday": 7}, {"effective_end": "2026-12-06"}, {"end_time": "08:00"},
        {"start_time": "08:00+08:00"}, {"start_time": "08:00:30"},
    ):
        assert client.post("schedules", json=SCHEDULE | changes).status_code == 422
    days_payload = {key: value for key, value in SCHEDULE.items() if key != "weekday"}
    for days in ([], [1, 1], [1, True], [0, 6]):
        assert client.post(
            "schedules", json=days_payload | {"weekdays": days, "effective_end": "2026-12-09"},
        ).status_code == 422
    assert client.post("events", json=EVENT | {"start_time": "09:00"}).status_code == 422
    assert client.post("tasks", json=TASK | {"status": "completed", "completed": False}).status_code == 422
    assert client.post("tasks", json=TASK | {"priority": "invalid"}).status_code == 422
    assert client.get("calendar", params={"start": "2026-12-02", "end": "2026-12-01"}).status_code == 422
    assert client.get("calendar", params={"start": "2026-01-01", "end": "2026-04-04"}).status_code == 422
    create(client, "events", EVENT | {"event_date": "9999-12-31"})
    assert calendar(client, "9999-09-30", "9999-12-31")[0]["day"] == "9999-12-31"


def test_task_status_reopens_to_last_stage_and_preserves_omitted_board_fields(client):
    task = create(client, "tasks", TASK | {"status": "in_progress", "priority": "high", "color": "mint"})
    path = f"tasks/{task['id']}"
    assert (task["status"], task["completed"]) == ("in_progress", False)
    assert client.patch(f"{path}/status", json={"status": "invalid"}).status_code == 422
    reviewed = client.put(path, json=TASK | {"status": "in_review", "priority": "urgent"}).json()
    assert (reviewed["status"], reviewed["priority"], reviewed["color"]) == ("in_review", "urgent", "mint")
    completed = client.patch(f"{path}/status", json={"status": "completed"}).json()
    assert (completed["status"], completed["completed"]) == ("completed", True)
    assert calendar(client)[0]["item"] == completed
    assert client.patch(f"{path}/completion", json={"completed": False}).json() == reviewed
    assert client.put(path, json=TASK | {"completed": True}).json() == completed
    assert client.patch(f"{path}/completion", json={"completed": False}).json() == reviewed


def test_overview_uses_manila_time_and_task_order_across_query_pages(client, table, monkeypatch):
    class FrozenDateTime(datetime):
        @classmethod
        def now(cls, tz):
            assert tz.key == "Asia/Manila"
            return cls(2026, 12, 14, 9, 0, tzinfo=tz)

    monkeypatch.setattr(aws_planner, "datetime", FrozenDateTime)
    create(client, "schedules", SCHEDULE)
    create(client, "events", EVENT | {"title": "All day"})
    create(client, "events", EVENT | {"title": "Ends now", "start_time": "08:00", "end_time": "09:00"})
    create(client, "events", EVENT | {"title": "In progress", "start_time": "08:30", "end_time": "10:00"})
    for day in ("2026-12-15", "2026-12-16", "2026-12-17"):
        create(client, "events", EVENT | {"title": day, "event_date": day})
    for title, due, completed in (
        ("Undated", None, False), ("Same date, older", "2026-12-14", False),
        ("Same date, newer", "2026-12-14", False), ("Earliest", "2026-12-13", False),
        ("Later", "2026-12-15", False), ("Completed", "2026-12-12", True),
    ):
        create(client, "tasks", {"title": title, "due_date": due, "completed": completed})

    query = table.query
    query_calls = []

    def one_per_page(**kwargs):
        assert kwargs["ConsistentRead"] is True
        assert "FilterExpression" not in kwargs
        query_calls.append(kwargs)
        return query(**(kwargs | {"Limit": 1}))

    monkeypatch.setattr(table, "query", one_per_page)
    expected_tasks = ["Earliest", "Same date, newer", "Same date, older", "Later"]
    overview = client.get("overview").json()
    assert [row["item"]["title"] for row in overview["upcoming"]] == ["All day", "In progress", "2026-12-15", "2026-12-16"]
    assert [item["title"] for item in overview["tasks"]] == expected_tasks
    open_task_calls = [call for call in query_calls if call["ExpressionAttributeValues"].get(":prefix") == "TASK_BOARD#0#"]
    assert [call["Limit"] for call in open_task_calls] == [4, 3, 2, 1]
    query_calls.clear()
    assert [item["title"] for item in client.get("tasks?open_only=true").json()] == expected_tasks
    assert [call["Limit"] for call in query_calls] == [4, 3, 2, 1]
    assert all(call["ExpressionAttributeValues"].get(":prefix") == "TASK_BOARD#0#" for call in query_calls)
    assert [item["title"] for item in client.get("tasks").json()] == expected_tasks + ["Undated", "Completed"]


def test_stale_create_and_mutation_retry_without_reusing_ids_or_leaving_projections(client, table, monkeypatch):
    transact = table.meta.client.transact_write_items
    store = aws_planner.PlannerStore(table, "teacher-1")

    def interleave_once(competing_write):
        def run_with_competing_write(**request):
            monkeypatch.setattr(table.meta.client, "transact_write_items", transact)
            competing_write()
            return transact(**request)

        monkeypatch.setattr(table.meta.client, "transact_write_items", run_with_competing_write)

    interleave_once(lambda: store.create("TASK", {
        "title": "Competing task", "due_date": None, "completed": False, "stage": "not_started",
        "show_on_calendar": True, "priority": "normal", "color": "lavender", "notes": "",
    }))
    task = create(client, "tasks", TASK)
    assert task["id"] == 2
    assert [item["id"] for item in client.get("tasks").json()] == [2, 1]

    path = f"tasks/{task['id']}"
    interleave_once(lambda: store.mutate("TASK", task["id"], {"due_date": "2026-12-15", "stage": "in_review"}))
    patched = client.patch(f"{path}/completion", json={"completed": True})
    assert patched.status_code == 200
    assert (patched.json()["status"], patched.json()["due_date"]) == ("completed", "2026-12-15")
    assert calendar(client, "2026-12-14", "2026-12-14") == []
    assert calendar(client, "2026-12-15", "2026-12-15")[0]["item"] == patched.json()
    assert client.patch(f"{path}/completion", json={"completed": False}).json()["status"] == "in_review"

    interleave_once(lambda: store.mutate("TASK", task["id"], None))
    assert client.put(path, json=TASK).status_code == 404
    assert calendar(client) == []
    assert [item["id"] for item in client.get("tasks").json()] == [1]


def test_aws_routers_import_without_sqlalchemy():
    result = run(
        [
            sys.executable, "-c",
            "import sys; sys.modules['sqlalchemy'] = None; import app.aws_planner, app.aws_planner_lessons",
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, result.stderr


def test_recurring_lessons_keep_assignments_and_attachment_per_occurrence(client, files):
    schedule = create(client, "schedules", SCHEDULE | {"weekday": 0})
    path = f"lessons/schedule/{schedule['id']}"
    params = {"day": "2026-12-14"}
    empty = {
        "assignments": [], "title": "", "description": "",
        "attachment_name": None, "attachment_type": None, "attachment_size": None,
    }
    assert client.get(path, params=params).json() == empty
    assert client.get(path).status_code == 404
    assert client.get(path, params={"day": "2026-12-08"}).status_code == 404
    assert client.get(path, params={"day": "2026-12-28"}).status_code == 404

    upload_id = upload(client)
    old_details = {"title": " Fractions ", "description": "Use visual models", "assignments": ["Warm-up", " Practice "]}
    expected = old_details | {
        "title": "Fractions", "assignments": ["Warm-up", "Practice"],
        "attachment_name": "Lesson plan.pdf", "attachment_type": "application/pdf", "attachment_size": len(PDF),
    }
    saved = save_lesson(client, path, old_details, upload_id=upload_id, params=params)
    assert saved.status_code == 200, saved.text
    assert saved.json() == expected

    download = client.get(f"{path}/attachment", params=params)
    assert download.status_code == 200, download.text
    assert download.headers["cache-control"] == "no-store"
    [original_key] = final_keys(files)
    url = download.json()["url"]
    signed_url = urlsplit(url)
    assert signed_url.path.endswith(original_key)
    assert parse_qs(signed_url.query)["response-content-disposition"] == ["attachment; filename*=UTF-8''Lesson%20plan.pdf"]
    assert parse_qs(signed_url.query)["X-Amz-Expires"] == ["300"]
    blob = requests.get(url, timeout=5)
    assert (blob.status_code, blob.content, blob.headers["Content-Type"]) == (200, PDF, "application/pdf")

    other_day = {"day": "2026-12-21"}
    assert client.get(path, params=other_day).json() == empty
    assert save_lesson(client, path, {"assignments": ["Quiz"]}, params=other_day).status_code == 200
    assert save_lesson(client, path, old_details | {"title": "Equivalent fractions"}, params=params).json() == (
        expected | {"title": "Equivalent fractions"}
    )
    schedule_path = f"schedules/{schedule['id']}"
    assert client.put(schedule_path, json=SCHEDULE | {"weekday": 1}).status_code == 200
    assert client.get(path, params=params).status_code == 404
    assert client.get(f"{path}/attachment", params=params).status_code == 404
    assert client.put(schedule_path, json=SCHEDULE).status_code == 200
    assert client.get(path, params=params).json()["title"] == "Equivalent fractions"
    assert client.get(path, params=other_day).json()["assignments"] == ["Quiz"]

    replacement = b"%PDF-1.7\nnew lesson"
    replaced = save_lesson(client, path, old_details, upload_id=upload(client, replacement, "Replacement.pdf"), params=params)
    assert replaced.json()["attachment_size"] == len(replacement)
    [replacement_key] = final_keys(files)
    assert replacement_key != original_key
    removed = save_lesson(client, path, old_details | {"remove_attachment": True}, params=params)
    assert removed.json()["attachment_name"] is None
    assert client.get(f"{path}/attachment", params=params).status_code == 404
    assert final_keys(files) == set()


@pytest.mark.parametrize(("kind", "collection", "payload", "move"), [
    ("event", "events", EVENT, {"event_date": "2026-12-15"}),
    ("task", "tasks", TASK, {"due_date": None, "show_on_calendar": False}),
])
def test_entry_lesson_follows_moves_and_cascades_on_delete(client, table, files, kind, collection, payload, move):
    entry = create(client, collection, payload)
    entry_path = f"{collection}/{entry['id']}"
    lesson_path = f"lessons/{kind}/{entry['id']}"
    assert save_lesson(client, lesson_path, {"title": "Activity"}, upload_id=upload(client)).status_code == 200
    assert client.put(entry_path, json=payload | move).status_code == 200
    assert client.get(lesson_path, params={"day": "2026-12-15"}).json()["title"] == "Activity"
    assert client.get(lesson_path, headers=REGISTRAR).status_code == 404
    assert client.get(f"{lesson_path}/attachment", headers=REGISTRAR).status_code == 404
    assert save_lesson(client, lesson_path, {}, headers=REGISTRAR).status_code == 404

    same_id = create(client, collection, payload, headers=REGISTRAR)
    assert same_id["id"] == entry["id"]
    assert client.get(lesson_path, headers=REGISTRAR).json()["title"] == ""
    assert client.get(f"{lesson_path}/attachment", headers=REGISTRAR).status_code == 404
    assert save_lesson(client, lesson_path, {"title": "Registrar activity"}, headers=REGISTRAR).status_code == 200
    for identity, expected in (("outsider", 403), ("id-token", 401), ("anonymous", 401)):
        assert client.get(lesson_path, headers={"x-test-identity": identity}).status_code == expected

    assert client.delete(entry_path).status_code == 204
    assert client.get(lesson_path).status_code == 404
    assert client.get(lesson_path, headers=REGISTRAR).json()["title"] == "Registrar activity"
    adviser_rows = [item["sk"] for item in table.scan()["Items"] if item["pk"] == "PLANNER#teacher-1"]
    assert adviser_rows == [f"COUNTER#{kind.upper()}"]
    assert final_keys(files) == set()


def test_attaching_requires_a_valid_staff_upload_for_the_lesson(client, files):
    task = create(client, "tasks", TASK)
    path = f"lessons/task/{task['id']}"
    saved = save_lesson(client, path, {"title": "Keep me"}).json()
    for details in ({"assignments": [" "]}, {"assignments": ["Valid"] * 31}, {"owner_id": "teacher-2"}):
        response = save_lesson(client, path, details)
        assert response.status_code == 422
        assert "input" not in response.json()["detail"][0]
    assert save_lesson(client, path, {}, upload_id="not-an-upload-id").status_code == 422
    assert save_lesson(client, path, {}, upload_id=start_upload(client)["upload_id"]).status_code == 409
    assert save_lesson(client, path, {}, upload_id=upload(client, headers=REGISTRAR)).status_code == 409
    spreadsheet = upload(client, data=b"not a lesson", filename="other.xlsx", purpose="spreadsheet")
    assert save_lesson(client, path, {}, upload_id=spreadsheet).status_code == 409
    bad_pdf = upload(client, data=b"<html>not a PDF</html>")
    assert save_lesson(client, path, {}, upload_id=bad_pdf).status_code == 422
    assert save_lesson(client, path, {"remove_attachment": True}, upload_id=upload(client)).status_code == 422
    assert client.put(path, data={"details": "{}"}, files={"file": ("untransferred.pdf", PDF)}).status_code == 422
    assert client.get(path).json() == saved
    assert final_keys(files) == set()


def test_lesson_upload_enforces_exact_ten_mib_limit(client, files):
    event = create(client, "events", EVENT)
    path = f"lessons/event/{event['id']}"
    assert client.post("http://testserver/api/transfers", json={
        "filename": "lesson.pdf", "purpose": "lesson", "size": MAX_FILE_BYTES + 1,
    }).status_code == 413
    largest_pdf = PDF + b"x" * (MAX_FILE_BYTES - len(PDF))
    form = start_upload(client, largest_pdf)
    files.client.put_object(
        Bucket=files.bucket, Key=form["fields"]["key"], Body=largest_pdf + b"x", ContentType="application/pdf",
    )
    assert save_lesson(client, path, {}, upload_id=form["upload_id"]).status_code == 413
    files.client.put_object(
        Bucket=files.bucket, Key=form["fields"]["key"], Body=largest_pdf, ContentType="application/pdf",
    )
    saved = save_lesson(client, path, {}, upload_id=form["upload_id"])
    assert saved.status_code == 200, saved.text
    assert saved.json()["attachment_size"] == MAX_FILE_BYTES


def test_concurrent_schedule_change_rejects_lesson_save_and_discards_copy(client, table, files, monkeypatch):
    schedule = create(client, "schedules", SCHEDULE)
    path = f"lessons/schedule/{schedule['id']}"
    upload_id = upload(client)
    store = aws_planner.PlannerStore(table, "teacher-1")
    transact = table.meta.client.transact_write_items

    def move_schedule_before_lesson_save(**request):
        monkeypatch.setattr(table.meta.client, "transact_write_items", transact)
        store.mutate("SCHEDULE", schedule["id"], {"weekdays": [1], "weekday": 1})
        return transact(**request)

    monkeypatch.setattr(table.meta.client, "transact_write_items", move_schedule_before_lesson_save)
    assert save_lesson(client, path, {}, upload_id=upload_id, params={"day": "2026-12-14"}).status_code == 404
    assert final_keys(files) == set()
    assert not any(item["sk"].startswith("LESSON#") for item in table.scan()["Items"])


def test_schedule_deletion_hides_occurrences_and_can_retry_attachment_cleanup(client, table, files, monkeypatch):
    schedule = create(client, "schedules", SCHEDULE)
    path = f"lessons/schedule/{schedule['id']}"
    for day in ("2026-12-14", "2026-12-21"):
        assert save_lesson(client, path, {}, upload_id=upload(client), params={"day": day}).status_code == 200
    assert client.put(f"schedules/{schedule['id']}", json=SCHEDULE | {"effective_end": "2026-12-14"}).status_code == 200
    original_delete = files.client.delete_object

    def unavailable(**_request):
        raise ClientError({"Error": {"Code": "ServiceUnavailable", "Message": "Retry later"}}, "DeleteObject")

    monkeypatch.setattr(files.client, "delete_object", unavailable)
    assert client.delete(f"schedules/{schedule['id']}").status_code == 503
    assert calendar(client) == []
    assert client.get("schedules").json() == []
    assert save_lesson(client, path, {}, params={"day": "2026-12-14"}).status_code == 404
    assert len(final_keys(files)) == 2
    monkeypatch.setattr(files.client, "delete_object", original_delete)
    assert client.delete(f"schedules/{schedule['id']}").status_code == 204
    assert client.delete(f"schedules/{schedule['id']}").status_code == 404
    assert {item["sk"] for item in table.scan()["Items"] if item["pk"] == "PLANNER#teacher-1"} == {"COUNTER#SCHEDULE"}
    assert final_keys(files) == set()
