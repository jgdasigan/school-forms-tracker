from datetime import date
from io import BytesIO

import pytest

boto3 = pytest.importorskip("boto3")
moto = pytest.importorskip("moto")

from botocore.exceptions import ClientError
from fastapi import HTTPException
from fastapi.testclient import TestClient
from openpyxl import Workbook

from app import aws_academic, aws_transfers, aws_workspace, ecr
from app import aws_academic_storage as storage
from app.aws_academic_imports import save_term_imports
from app.aws_files import S3Files
from app.ecr import ParsedTerm
from app.spreadsheets import SheetRow
from lambda_handler import workspace


@pytest.fixture
def store(monkeypatch):
    with moto.mock_aws():
        table = boto3.resource("dynamodb", region_name="us-east-1").create_table(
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
        monkeypatch.setattr(storage, "_backoff", lambda _: None)
        yield storage.AcademicStore(table)


def _throttled():
    return ClientError({
        "Error": {"Code": "TransactionCanceledException"},
        "CancellationReasons": [{"Code": "None"}, {"Code": "ProvisionedThroughputExceeded"}],
    }, "TransactWriteItems")


def test_transaction_retries_capacity_cancellation_with_same_token(store, monkeypatch):
    client = store.table.meta.client
    transact = client.transact_write_items
    requests = []

    def throttle_once(**request):
        requests.append(request)
        if len(requests) == 1:
            raise _throttled()
        return transact(**request)

    monkeypatch.setattr(client, "transact_write_items", throttle_once)
    mutation = store.begin()
    key = storage.term_grade_key(1, 1, "english")
    mutation.put(key, {"grade": 90})
    mutation.commit()

    assert len(requests) == 2
    assert requests[0] == requests[1]
    assert store.get(key) == {"grade": 90}


def test_failed_bulk_import_keeps_previous_records_visible_and_can_retry_immediately(store, monkeypatch):
    client = store.table.meta.client
    transact = client.transact_write_items
    prior = store.begin()
    key = storage.term_grade_key(1, 1, "english")
    prior.put(key, {"grade": 80})
    prior.commit()

    changes = {storage.term_grade_key(index, 1, "english"): {"grade": 90}
               for index in range(1, storage.TRANSACTION_PAGE + 3)}
    mutation = store.begin()
    for grade_key, grade in changes.items():
        mutation.put(grade_key, grade)

    def throttle_second_page(**request):
        actions = request["TransactItems"]
        if "ConditionCheck" in actions[0] and len(actions) < storage.TRANSACTION_PAGE:
            raise _throttled()
        return transact(**request)

    with monkeypatch.context() as patch:
        patch.setattr(client, "transact_write_items", throttle_second_page)
        with pytest.raises(ClientError, match="TransactionCanceledException"):
            mutation.commit()
    assert store.many(changes) == {key: {"grade": 80}}
    assert store._raw(storage.CONTROL).get("writer") is None

    retry = store.begin()
    for grade_key, grade in changes.items():
        retry.put(grade_key, grade)
    retry.commit()
    assert store.many(changes) == changes


def test_stale_writes_still_conflict(store):
    stale = store.begin()
    current = store.begin()
    key = storage.term_grade_key(1, 1, "english")
    current.put(key, {"grade": 90})
    current.commit()

    stale.put(key, {"grade": 80})
    with pytest.raises(HTTPException) as rejection:
        stale.commit()
    assert rejection.value.status_code == 409
    assert store.get(key) == {"grade": 90}


def test_import_checks_only_submitted_months_and_rejects_cross_term_conflicts(store, monkeypatch):
    lrn = "012345678901"
    enrollment_id, section_id = 1, 2
    setup = store.begin()
    setup.put(storage.roster_key(section_id, enrollment_id), {
        "id": enrollment_id, "lrn": lrn, "full_name": "Sample Learner", "locked": False, "start_term": 1,
    })
    setup.commit()
    month_key = storage.monthly_attendance_key(enrollment_id, 8)
    row = SheetRow(2, {"lrn": lrn, "attendance_month": 8, "school_days": 20, "days_present": 18})
    term = ParsedTerm([row], [])
    for existing in (False, True):
        batches = []
        batch_get = store.many

        def capture(keys):
            batch = list(keys)
            if batch:
                batches.append(set(batch))
            return batch_get(batch)

        with monkeypatch.context() as patch:
            patch.setattr(store, "many", capture)
            with pytest.raises(HTTPException) as rejection:
                save_term_imports(store, store.begin(), section_id, {2: term} if existing else {1: term, 2: term}, {}, [])
        assert rejection.value.status_code == 422
        assert "already reported in Term 1" in str(rejection.value.detail)
        assert batches == [{month_key}]
        assert bool(store.get(month_key)) == existing
        if not existing:
            save_term_imports(store, store.begin(), section_id, {1: term}, {}, [])


def _class_workbook(learner_count):
    workbook = Workbook()
    roster = workbook.active
    roster.title = "INPUT DATA"
    for cell, value in {
        "C18": "SCHOOL YEAR", "F18": "2026-2027", "F19": "Sample School Head",
        "F26": "Sample Adviser", "C27": "GRADE LEVEL", "F27": 7, "C28": "SECTION", "F28": "Courage",
        "K10": "MALE", "P10": "FEMALE", "M10": "LRN", "R10": "LRN", "N10": "BIRTHDATE", "S10": "BIRTHDATE",
    }.items():
        roster[cell] = value
    attendance = workbook.create_sheet("ATTENDANCE RECORD SUMMARY")
    attendance["B116"] = "TOTAL NUMBER OF SCHOOL DAYS"
    for column, month in enumerate("JUN JUL AUG SEP OCT NOV DEC JAN FEB MAR APR".split(), 6):
        attendance.cell(12, column, month)
        attendance.cell(116, column, month)
        attendance.cell(117, column, 20)
    for index in range(learner_count):
        row = index + 11
        roster[f"L{row}"] = f"Learner {index + 1:02d}"
        roster[f"M{row}"] = f"{index + 1:012d}"
        roster[f"N{row}"] = date(2013, 5, 6)
        attendance[f"C{index + 14}"] = f"='INPUT DATA'!L{row}"
        for column in range(6, 17):
            attendance.cell(index + 14, column, 18)
    for term in (1, 2, 3):
        grades = workbook.create_sheet(f"TERM {term} SUMMARY")
        grades["F11"] = "LRN"
        for column, subject in enumerate(("Filipino", "English", "Mathematics", "Science", "AP", "GMRC/VE", "EPP/TLE", "MAPEH"), 11):
            grades.cell(12, column, subject)
        grades["R13"], grades["S13"] = "MA", "PEH"
        for index in range(learner_count):
            grades[f"C{index + 15}"] = f"='INPUT DATA'!L{index + 11}"
            grades[f"F{index + 15}"] = f"='INPUT DATA'!M{index + 11}"
            for column in range(11, 20):
                grades.cell(index + 15, column, 85 + term)
    buffer = BytesIO()
    workbook.save(buffer)
    return buffer.getvalue()


def test_full_class_import_reuses_staged_workbook_and_preserves_legacy_and_manual_grades(store, monkeypatch):
    table = store.table
    s3 = boto3.client("s3", region_name="us-east-1")
    s3.create_bucket(Bucket="test-workbooks")
    files = S3Files(s3, "test-workbooks")
    monkeypatch.setattr(aws_transfers, "file_store", lambda: files)
    monkeypatch.setattr(aws_transfers, "records_table", lambda: table)
    monkeypatch.setitem(workspace.dependency_overrides, aws_academic.get_academic_store, lambda: storage.AcademicStore(table))
    monkeypatch.setitem(workspace.dependency_overrides, aws_workspace.staff_identity,
                        lambda: aws_workspace.StaffIdentity(subject="registrar", role="registrar"))
    table.put_item(Item={**aws_workspace.year_key(2026), "id": 2026, "name": "2026-2027"})

    content = _class_workbook(40)
    with TestClient(workspace) as client:
        transfer = client.post("/api/transfers", json={"purpose": "spreadsheet", "filename": "class.xlsx", "size": len(content)})
        assert transfer.status_code == 201
        upload = transfer.json()
        fields = upload["fields"]
        s3.put_object(Bucket=files.bucket, Key=fields["key"], Body=content, ContentType=fields["Content-Type"])
        workbook = {"file": (None, upload["upload_id"])}
        masterlist = client.post("/api/years/2026/masterlist?detect_grades=true", files=workbook)
        assert masterlist.status_code == 200
        roster = masterlist.json()
        assert roster["created"] == 40 and roster["grade_terms"] == [1, 2, 3] and roster["attendance_available"]
        section_path = f"/api/sections/{roster['section']['id']}"
        dynamodb = table.meta.client
        query = dynamodb.query
        roster_queries = []

        def count_queries(**request):
            roster_queries.append(request["ExpressionAttributeValues"])
            return query(**request)

        def unexpected_batch_read(**request):
            pytest.fail(f"Roster summaries should not hydrate records: {request}")

        with monkeypatch.context() as patch:
            patch.setattr(dynamodb, "query", count_queries)
            patch.setattr(dynamodb, "batch_get_item", unexpected_batch_read)
            response = client.get(f"{section_path}/students")
        assert response.status_code == 200
        learners = response.json()
        assert len(learners) == 40
        assert roster_queries == [{
            ":partition": f"ACADEMIC#SECTION#{roster['section']['id']}", ":prefix": storage.ROSTER_PREFIX,
        }]

        enrollment_path = f"/api/enrollments/{learners[0]['id']}"
        assert client.put(f"{enrollment_path}/terms/1", json={
            "grades": [{"subject": "English", "grade": 80}, {"subject": "Elective", "grade": 90}],
        }).status_code == 200

        calls = []
        transact = dynamodb.transact_write_items

        def count_writes(**request):
            calls.append(len(request["TransactItems"]))
            return transact(**request)

        roster_reads = []
        parse_roster = ecr._roster

        def count_roster_reads(workbook, target):
            roster_reads.append(target)
            return parse_roster(workbook, target)

        with monkeypatch.context() as patch:
            patch.setattr(dynamodb, "transact_write_items", count_writes)
            patch.setattr(ecr, "_roster", count_roster_reads)
            first_term = client.post(f"{section_path}/grades/import?term=1&include_attendance=false", files=workbook)
            imported = client.post(f"{section_path}/grades/import-workbook", files=workbook)
            replayed = client.post(f"{section_path}/grades/import-workbook", files=workbook)
            term_with_attendance = client.post(f"{section_path}/grades/import?term=1", files=workbook)
        assert first_term.status_code == 200 and first_term.json()["grades"] == 320
        assert imported.status_code == 200, imported.json()
        assert replayed.status_code == 200 and replayed.json() == imported.json()
        assert term_with_attendance.status_code == 200 and term_with_attendance.json()["workbook_attendance"] == 440
        assert len(roster_reads) == 4  # One parse per upload, even when both worksheet types need it.
        assert calls == [41, 41]  # Each import writes one bundle per learner; the replay writes nothing.
        assert imported.json()["workbook_attendance"] == 440
        assert [term["grades"] for term in imported.json()["terms"].values()] == [320, 320, 320]

        updated = client.put(f"{enrollment_path}/terms/1", json={
            "grades": [{"subject": "English", "grade": None}, {"subject": "Filipino", "grade": 91}],
        })
        assert updated.status_code == 200
        attendance_only = client.post(f"{section_path}/grades/import-workbook?include_grades=false", files=workbook)
        assert attendance_only.json() == {"terms": {}, "workbook_attendance": 440}
        actual = client.get(enrollment_path).json()
        grades = {(row["term"], row["subject"]): row["grade"] for row in actual["grades"]}
        assert (1, "English") not in grades
        assert grades[1, "Filipino"] == 91
        assert grades[1, "Elective"] == 90
        assert grades[2, "English"] == 87
        assert len(actual["workbook_attendance"]) == 11
