import importlib.util
import sys
from datetime import date, datetime, time, timezone
from pathlib import Path

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import Session

boto3 = pytest.importorskip("boto3")
moto = pytest.importorskip("moto")

from app import academic, forms, planner, planner_lessons, releases
from app.auth import User
from app.db import Base

script = Path(__file__).resolve().parents[2] / "infra" / "aws" / "migrate_records.py"
spec = importlib.util.spec_from_file_location("smart_migrate_records", script)
migration_script = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = migration_script
spec.loader.exec_module(migration_script)

LRN = "012345678901"
PDF = b"%PDF-1.7\nsynthetic private file"


@pytest.fixture
def snapshot():
    sql = create_engine("sqlite://")
    Base.metadata.create_all(sql)
    released_at = datetime(2026, 12, 1, tzinfo=timezone.utc)
    with Session(sql) as db:
        db.add(User(id=1, name="Teacher", email="staff@example.test", password_hash="do-not-copy", role="adviser"))
        db.add(academic.SchoolYear(id=7, name="2026-2027", start_year=2026, active=True))
        db.add(academic.Student(lrn=LRN, full_name="Sample Learner"))
        db.flush()
        db.add(academic.Section(id=3, year_id=7, grade_level=7, name="Sampaguita", name_key="sampaguita", adviser_id=1))
        db.flush()
        db.add(academic.Enrollment(id=10, lrn=LRN, section_id=3, year_id=7, locked=True))
        db.flush()
        db.add(academic.FinalGrade(enrollment_id=10, subject="Mathematics", subject_key="mathematics", grade=91))
        db.add(forms.FormTemplate(
            form_type="sf9", page_count=1, pdf=PDF, updated_at=released_at.isoformat(),
            mapping={"fields": [{"path": "full_name", "page": 1, "x": 20, "y": 30}]},
        ))
        db.add(planner.PlannerSchedule(
            id=5, owner_id=1, title="Mathematics", class_name="Sampaguita", color="lavender", weekday=0,
            start_time=time(8), end_time=time(9), effective_start=date(2026, 12, 1), effective_end=date(2026, 12, 31),
        ))
        db.add(releases.ReleaseRequest(
            id=11, ticket="RPD-ABCD1234", lrn=LRN, full_name="Sample Learner",
            level_requested="JHS", last_school_year="2026-2027", purpose="Transfer", receiving_school="Next School",
            source="Walk-in", status="Released", created_at=released_at, released_at=released_at,
        ))
        db.flush()
        for day in (7, 14):
            db.add(planner_lessons.PlannerLesson(
                schedule_id=5, occurrence_day=date(2026, 12, day), assignments=["Exercise"], title="Lesson",
                description="", attachment_name="notes.pdf", attachment_type="application/pdf", attachment=PDF,
            ))
        db.add(releases.ReleaseEvent(id=17, request_id=11, staff_id=1, status="Released", created_at=released_at))
        db.add(releases.ReleasedDocument(request_id=11, access_code="existing-code", pdf=PDF))
        db.commit()
    yield sql
    sql.dispose()


@moto.mock_aws
def test_migration_preserves_access_ids_records_and_private_files(snapshot):
    with snapshot.connect() as connection:
        migration = migration_script.build_migration(connection, {"staff@example.test": ("teacher-sub", "adviser")})
    table = boto3.resource("dynamodb", region_name="us-east-1").create_table(
        TableName="records",
        KeySchema=[{"AttributeName": "pk", "KeyType": "HASH"}, {"AttributeName": "sk", "KeyType": "RANGE"}],
        AttributeDefinitions=[{"AttributeName": "pk", "AttributeType": "S"}, {"AttributeName": "sk", "AttributeType": "S"}],
        BillingMode="PAY_PER_REQUEST",
    )
    s3 = boto3.client("s3", region_name="us-east-1")
    s3.create_bucket(Bucket="private-migration-files")
    table.put_item(Item={"pk": "SCHOOL_YEARS", "sk": "YEAR#2026", "id": 2026, "name": "2026-2027"})
    assert migration_script.apply_migration(migration, table, s3, "private-migration-files") == (
        migration_script.apply_migration(migration, table, s3, "private-migration-files")
    )
    academic_store = migration_script.academic.AcademicStore(table)
    assert academic_store.section(3)["adviser_id"] == "teacher-sub"
    assert academic_store.student_history(LRN)[0]["finals"][0]["grade"] == 91
    assert academic_store.year(2026)["active"]
    store = migration_script.release.ReleaseStore(table)
    entry = store.with_reference("rpd-abcd1234")
    assert entry["access_code"] == "existing-code"
    assert next(store.query(migration_script.release.AUDIT))["pdf_available"]
    assert s3.get_object(Bucket="private-migration-files", Key=entry["document_key"])["Body"].read() == PDF
    assert len(migration.files) == 4
    assert "do-not-copy" not in repr(migration.items)
    conflicting = migration.items["SCHOOL_YEARS", "YEAR#2026"] | {"name": "wrong"}
    table.put_item(Item=conflicting)
    with pytest.raises(migration_script.MigrationConflict, match="nothing was overwritten"):
        migration_script.apply_migration(migration, table, s3, "private-migration-files")
    assert table.get_item(Key={"pk": "SCHOOL_YEARS", "sk": "YEAR#2026"})["Item"]["name"] == "wrong"


def test_migration_requires_matching_cognito_role(snapshot):
    with snapshot.connect() as connection, pytest.raises(migration_script.MigrationConflict, match="matching group"):
        migration_script.build_migration(connection, {"staff@example.test": ("wrong-role", "registrar")})


def test_migration_preserves_deleted_staff_audit_history_without_a_cognito_account(snapshot):
    with Session(snapshot) as db:
        db.get(User, 1).is_deleted = True
        db.get(academic.Section, 3).adviser_id = None
        db.get(releases.ReleaseEvent, 17).staff_name = "Teacher"
        db.commit()
    with snapshot.connect() as connection:
        migration = migration_script.build_migration(connection, {})
    key = migration_script.release.timeline_key(11, 17)
    event = migration.items[key["pk"], key["sk"]]
    assert event["staff_id"] == "deleted-local-staff:1"
    assert event["staff_name"] == "Teacher"
