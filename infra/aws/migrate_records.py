import argparse
import json
import os
import sqlite3
import sys
from collections import Counter
from dataclasses import dataclass, field
from datetime import date, datetime, time, timezone
from decimal import Decimal
from hashlib import sha256
from pathlib import Path

from botocore.config import Config
from botocore.exceptions import ClientError
from sqlalchemy import MetaData, Table, create_engine, inspect, select

BACKEND = Path(__file__).resolve().parents[2] / "backend"
sys.path.insert(0, str(BACKEND))

from app import aws_academic_storage as academic
from app import aws_release_storage as release
from app import aws_staff, aws_workspace
from app.aws_forms import PDF_TYPE, template_key
from app.aws_planner import lesson_prefix, projection_keys
from app.form_documents import TemplateMapping


class MigrationConflict(Exception):
    pass


def timestamp(value: datetime) -> str:
    return (value if value.tzinfo else value.replace(tzinfo=timezone.utc)).astimezone(timezone.utc).isoformat(timespec="microseconds")


def native(value):
    if isinstance(value, datetime):
        return timestamp(value)
    if isinstance(value, (date, time)):
        return value.isoformat()
    if isinstance(value, float):
        return Decimal(str(value))
    return value


def item_key(key: tuple[str, str]) -> dict:
    return {"pk": key[0], "sk": key[1]}


@dataclass
class FileCopy:
    body: bytes
    content_type: str
    checksum: str


@dataclass
class Migration:
    items: dict[tuple[str, str], dict] = field(default_factory=dict)
    files: dict[str, FileCopy] = field(default_factory=dict)
    source_counts: Counter = field(default_factory=Counter)

    def put(self, item: dict):
        key = item["pk"], item["sk"]
        if key in self.items:
            raise MigrationConflict("The source contains duplicate logical record keys.")
        self.items[key] = item

    def record(self, key: tuple[str, str], data: dict):
        self.put(item_key(key) | {"data": {name: native(value) for name, value in data.items()}})

    def file(self, origin: str, body: bytes, content_type: str) -> str:
        checksum = sha256(body).hexdigest()
        # A lesson replacement can delete its old object, so separate even byte-identical attachments.
        key = f"files/{sha256(f'{origin}:{content_type}:{checksum}'.encode()).hexdigest()[:32]}"
        self.files[key] = FileCopy(body, content_type, checksum)
        return key


class Snapshot:
    def __init__(self, connection, migration: Migration):
        self.connection = connection
        self.migration = migration
        self.tables = set(inspect(connection).get_table_names())
        self.metadata = MetaData()

    def rows(self, name: str):
        if name not in self.tables:
            return
        table = Table(name, self.metadata, autoload_with=self.connection)
        # Never read credentials or staff sessions from the source database.
        if name == "users":
            fields = [table.c.id, table.c.email, table.c.role]
            if "is_deleted" in table.c:
                fields.append(table.c.is_deleted)
            statement = select(*fields)
        else:
            statement = select(table)
        for row in self.connection.execute(statement).mappings():
            self.migration.source_counts[name] += 1
            yield dict(row)


def build_migration(connection, directory: dict[str, tuple[str, str]]) -> Migration:
    migration = Migration()
    source = Snapshot(connection, migration)
    users = {row["id"]: row for row in source.rows("users")}

    def subject_id(local_id):
        if local_id is None:
            return None
        user = users.get(local_id)
        if user and user.get("is_deleted"):
            # Keep historical owners and audit identities distinct without provisioning a sign-in.
            return f"deleted-local-staff:{local_id}"
        match = directory.get(user["email"].casefold()) if user else None
        if match is None or match[1] != user["role"]:
            raise MigrationConflict("A referenced staff account has no enabled Cognito user in the matching group.")
        return match[0]

    years = {}
    for row in source.rows("school_years"):
        start = row["start_year"]
        years[row["id"]] = start
        migration.put(aws_workspace.year_key(start) | {"id": start, "name": row["name"]})
        if row["active"]:
            migration.put(aws_workspace.active_year_item(start))

    for row in source.rows("students"):
        migration.record(academic.student_key(row["lrn"]), {
            "lrn": row["lrn"], **{column: row.get(column) for column in academic.PROFILE_COLUMNS},
        } | {"full_name": row["full_name"]})

    for row in source.rows("sections"):
        row["year_id"] = years[row["year_id"]]
        row["adviser_id"] = subject_id(row["adviser_id"])
        migration.record(academic.section_key(row["id"]), row)
        migration.record(academic.section_name_key(row["year_id"], row["grade_level"], row["name"]), {"id": row["id"]})
    for row in source.rows("section_sf9_signatories"):
        migration.record(academic.signatories_key(row.pop("section_id")), row)
    for row in source.rows("enrollments"):
        row["year_id"] = years[row["year_id"]]
        migration.record(academic.enrollment_key(row["id"]), row)
        migration.record(academic.student_year_key(row["lrn"], row["year_id"]), {"id": row["id"]})
        migration.record(academic.roster_key(row["section_id"], row["id"]), {"id": row["id"]})
    for kind, prefix in (("SECTION", "sections"), ("ENROLLMENT", "enrollments")):
        if prefix in source.tables:
            table = source.metadata.tables.get(prefix)
            if table is not None:
                highest = connection.execute(select(table.c.id).order_by(table.c.id.desc()).limit(1)).scalar()
                if highest is not None:
                    migration.record(("ACADEMIC#COUNTERS", kind), {"last_id": highest})

    key_builders = {
        "term_grades": lambda identity, row: academic.term_grade_key(identity, row["term"], row["subject_key"]),
        "term_attendance": lambda identity, row: academic.term_attendance_key(identity, row["term"]),
        "monthly_attendance": lambda identity, row: academic.monthly_attendance_key(identity, row["month"]),
        "workbook_attendance": lambda identity, row: academic.workbook_attendance_key(identity, row["month"]),
        "final_grades": lambda identity, row: academic.final_key(identity, row["subject_key"]),
        "provisional_final_grades": lambda identity, row: academic.final_key(identity, row["subject_key"], provisional=True),
    }
    for table, key in key_builders.items():
        for row in source.rows(table):
            identity = row.pop("enrollment_id")
            migration.record(key(identity, row), row)
    migrate_planner(source, migration, subject_id)
    migrate_documents(source, migration, subject_id)
    return migration


def migrate_planner(source: Snapshot, migration: Migration, subject_id):
    owners = {}
    counters = {}
    for kind, table in (("SCHEDULE", "planner_schedules"), ("EVENT", "planner_events"), ("TASK", "planner_tasks")):
        for row in source.rows(table):
            record_id = row["id"]
            partition = f"PLANNER#{subject_id(row.pop('owner_id'))}"
            owners[kind, record_id] = partition
            if kind == "SCHEDULE":
                mask = row.pop("weekday_mask", None)
                row["weekdays"] = [index for index in range(7) if mask & (1 << index)] if mask else [row["weekday"]]
            if kind == "TASK":
                row.setdefault("stage", "not_started")
                row.setdefault("priority", "normal")
                row.setdefault("color", "lavender")
            row = {name: native(value) for name, value in row.items()}
            migration.put({"pk": partition, "sk": f"{kind}#{record_id}", "data": row, "revision": 1})
            for key in projection_keys(kind, row):
                migration.record((partition, key), row)
            counters[partition, kind] = max(record_id, counters.get((partition, kind), 0))
    for (partition, kind), identity in counters.items():
        migration.put({"pk": partition, "sk": f"COUNTER#{kind}", "last_id": identity})
    for row in source.rows("planner_lessons"):
        kind, parent_id = next((kind, row[field]) for kind, field in (
            ("SCHEDULE", "schedule_id"), ("EVENT", "event_id"), ("TASK", "task_id"),
        ) if row[field] is not None)
        data = {"details": {key: row[key] for key in ("assignments", "title", "description")}}
        if row["attachment"] is not None:
            data["attachment"] = {
                "key": migration.file(f"lesson:{row['id']}", row["attachment"], row["attachment_type"]),
                "name": row["attachment_name"], "content_type": row["attachment_type"],
                "size": len(row["attachment"]),
            }
        occurrence = row.get("occurrence_day")
        key = lesson_prefix(kind, parent_id) + (occurrence.isoformat() if occurrence else "")
        migration.put({"pk": owners[kind, parent_id], "sk": key, "data": data, "revision": 1})


def migrate_documents(source: Snapshot, migration: Migration, subject_id):
    for row in source.rows("form_templates"):
        form_type = row["form_type"]
        mapping_json = "{}" if form_type == "sf1" else TemplateMapping.model_validate(row["mapping"]).model_dump_json()
        migration.put(template_key(form_type) | {
            "pdf_key": migration.file(f"template:{form_type}", row["pdf"], PDF_TYPE), "page_count": row["page_count"],
            "mapping_json": mapping_json, "updated_at": row["updated_at"],
        })
    documents = {}
    for row in source.rows("released_sf10_documents"):
        documents[row["request_id"]] = {
            "document_key": migration.file(f"release:{row['request_id']}", row["pdf"], PDF_TYPE), "access_code": row["access_code"],
        }
    latest = {}
    for row in source.rows("release_events"):
        request_id = row.pop("request_id")
        row["staff_id"] = subject_id(row["staff_id"])
        row["description"] = row.get("description")
        row["created_at"] = timestamp(row["created_at"])
        migration.put(release.timeline_key(request_id, row["id"]) | row)
        previous_id, previous_time = latest.get(request_id, (0, ""))
        latest[request_id] = max(row["id"], previous_id), max(row["created_at"], previous_time)
    highest = 0
    for row in source.rows("release_requests"):
        request_id = row["id"]
        highest = max(highest, request_id)
        row = {name: native(value) for name, value in row.items()}
        row.setdefault("requester_name", None)
        row.setdefault("recipient_contact", None)
        row["released_by"] = subject_id(row.get("released_by"))
        event_id, updated = latest.get(request_id, (0, row["released_at"] or row["created_at"]))
        entry = release.request_key(request_id) | row | documents.get(request_id, {}) | {
            "revision": 0, "last_event_id": event_id, "last_updated_at": updated,
        }
        migration.put(entry)
        migration.put(release.reference_key(row["ticket"]) | {"id": request_id})
        migration.put(release.queue_item(entry))
        if row["status"] == "Released" and row["released_at"]:
            migration.put(release.audit_item(entry))
    if highest:
        migration.put({"pk": release.REQUESTS, "sk": "COUNTER", "last_id": highest})


def apply_migration(migration: Migration, table, s3, bucket: str):
    def require_same_item(item):
        existing = table.get_item(Key={"pk": item["pk"], "sk": item["sk"]}, ConsistentRead=True).get("Item")
        if existing is not None and existing != item:
            raise MigrationConflict("A corresponding record already exists with different data; nothing was overwritten.")
        return existing is not None

    def require_same_file(key, copy):
        try:
            response = s3.head_object(Bucket=bucket, Key=key)
        except ClientError as error:
            if error.response["Error"]["Code"] in {"404", "NotFound", "NoSuchKey"}:
                return False
            raise
        if response["Metadata"].get("sha256") != copy.checksum or response["ContentLength"] != len(copy.body):
            raise MigrationConflict("A corresponding file already exists with different contents; nothing was overwritten.")
        return True

    todo_items = [item for item in migration.items.values() if not require_same_item(item)]
    todo_files = [(key, copy) for key, copy in migration.files.items() if not require_same_file(key, copy)]
    for key, copy in todo_files:
        try:
            s3.put_object(
                Bucket=bucket, Key=key, Body=copy.body, ContentType=copy.content_type,
                CacheControl="no-store", Metadata={"sha256": copy.checksum}, IfNoneMatch="*",
            )
        except ClientError as error:
            if error.response["Error"]["Code"] not in {"412", "PreconditionFailed"} or not require_same_file(key, copy):
                raise
    for item in todo_items:
        try:
            table.put_item(Item=item, ConditionExpression="attribute_not_exists(pk)")
        except table.meta.client.exceptions.ConditionalCheckFailedException:
            if not require_same_item(item):
                raise
    return {"records_reviewed": len(migration.items), "files_reviewed": len(migration.files)}


def main():
    parser = argparse.ArgumentParser(description="Review or copy a SMART SQLite backup to DynamoDB and S3.")
    parser.add_argument("--source", type=Path, required=True, help="Path to a SQLite backup, opened read-only.")
    parser.add_argument("--pool", required=True, help="Existing Cognito user pool ID.")
    parser.add_argument("--table", help="Target DynamoDB table name.")
    parser.add_argument("--bucket", help="Target S3 bucket name.")
    parser.add_argument("--apply", action="store_true", help="Write verified records and files; omit for a source-only rehearsal.")
    args = parser.parse_args()
    if not args.source.is_file() or "_" not in args.pool:
        parser.error("Provide an existing SQLite backup and a valid Cognito user pool ID.")
    if args.apply and (not args.table or not args.bucket):
        parser.error("--apply requires --table and --bucket.")
    region = args.pool.split("_", 1)[0]
    os.environ["SMART_COGNITO_REGION"] = region
    os.environ["SMART_COGNITO_POOL_ID"] = args.pool
    uri = f"{args.source.resolve().as_uri()}?mode=ro"
    engine = create_engine("sqlite://", creator=lambda: sqlite3.connect(uri, uri=True))
    try:
        directory = {user.email.casefold(): (user.id, user.role) for user in aws_staff.directory()}
        with engine.connect() as connection:
            migration = build_migration(connection, directory)
        print(json.dumps({"source": migration.source_counts, "dynamodb_items": len(migration.items), "s3_objects": len(migration.files)}))
        if args.apply:
            import boto3

            config = Config(retries={"mode": "adaptive", "total_max_attempts": 10})
            table = boto3.resource("dynamodb", region_name=region, config=config).Table(args.table)
            s3 = boto3.client("s3", region_name=region, config=config)
            print(json.dumps(apply_migration(migration, table, s3, args.bucket)))
    except MigrationConflict as error:
        print(str(error), file=sys.stderr)
        return 1
    except (ClientError, KeyError, ValueError, StopIteration):
        print("Migration stopped. Verify the AWS target, permissions, and source database schema before retrying.", file=sys.stderr)
        return 1
    finally:
        engine.dispose()
    return 0


if __name__ == "__main__":
    sys.exit(main())
