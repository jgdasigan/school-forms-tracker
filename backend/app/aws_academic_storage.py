from collections.abc import Iterable, Iterator
from datetime import date
from hashlib import sha256
from logging import getLogger
from random import uniform
from time import sleep, time
from uuid import uuid4

from botocore.exceptions import BotoCoreError, ClientError
from fastapi import HTTPException

from . import aws_workspace
from .attendance import attendance_summary
from .aws_errors import CAPACITY_CANCELLATIONS, cancellation_reasons

# Native years are aws_workspace.year_key items. The active year is a separate pointer.
# AcademicStore exposes sections, students, rosters, enrollment details, locked history
# and workbook signatories to forms and transfers. Use the key functions below for writes;
# the underlying items are transaction envelopes and must be read through AcademicStore.
# Section/adviser authorization uses staff.subject; adviser_id is a Cognito subject, not a SQL ID.
Key = tuple[str, str]
SECTIONS = "ACADEMIC#SECTIONS"
CONTROL = ("ACADEMIC#CONTROL", "WRITER")
SECTION_PREFIX = "SECTION#"
ROSTER_PREFIX = "ENROLLMENT#"
YEAR_PREFIX = "YEAR#"
ENROLLMENT_PARTITION_PREFIX = "ACADEMIC#ENROLLMENT#"
TERM_PREFIX = "TERM#"
ATTENDANCE_PREFIX = "ATTENDANCE#"
MONTH_PREFIX = "MONTH#"
WORKBOOK_PREFIX = "WORKBOOK#"
WORKBOOK_BUNDLE = "WORKBOOK-DATA"
WORKBOOK_ENTRY_PREFIXES = (TERM_PREFIX, WORKBOOK_PREFIX)
FINAL_PREFIX = "FINAL#"
PROVISIONAL_PREFIX = "PROVISIONAL#"
PROFILE_COLUMNS = ("first_name", "middle_name", "last_name", "extension_name", "birth_date", "sex")
TRANSACTION_PAGE = 99
WRITER_LEASE_SECONDS = 30
MAX_RECORD_ID = 2**53 - 1
logger = getLogger(__name__)


def section_key(section_id: int) -> Key:
    return SECTIONS, f"{SECTION_PREFIX}{section_id}"


def section_name_prefix(year_id: int) -> str:
    return f"NAME#{year_id}#"


def section_name_key(year_id: int, grade: int, name: str) -> Key:
    digest = sha256(name.casefold().encode()).hexdigest()
    return SECTIONS, f"{section_name_prefix(year_id)}{grade}#{digest}"


def section_partition(section_id: int) -> str:
    return f"ACADEMIC#SECTION#{section_id}"


def signatories_key(section_id: int) -> Key:
    return section_partition(section_id), "SF9"


def roster_key(section_id: int, enrollment_id: int) -> Key:
    return section_partition(section_id), f"{ROSTER_PREFIX}{enrollment_id}"


def student_key(lrn: str) -> Key:
    return f"ACADEMIC#STUDENT#{lrn}", "PROFILE"


def student_year_key(lrn: str, year_id: int) -> Key:
    return student_key(lrn)[0], f"{YEAR_PREFIX}{year_id}"


def enrollment_key(enrollment_id: int) -> Key:
    return f"{ENROLLMENT_PARTITION_PREFIX}{enrollment_id}", "RECORD"


def term_grade_key(enrollment_id: int, term: int, subject_key: str) -> Key:
    return enrollment_key(enrollment_id)[0], f"{TERM_PREFIX}{term}#{subject_key}"


def term_attendance_key(enrollment_id: int, term: int) -> Key:
    return enrollment_key(enrollment_id)[0], f"{ATTENDANCE_PREFIX}{term}"


def monthly_attendance_key(enrollment_id: int, month: int) -> Key:
    return enrollment_key(enrollment_id)[0], f"{MONTH_PREFIX}{month:02d}"


def workbook_attendance_key(enrollment_id: int, month: int) -> Key:
    return enrollment_key(enrollment_id)[0], f"{WORKBOOK_PREFIX}{month:02d}"


def final_key(enrollment_id: int, subject_key: str, *, provisional: bool = False) -> Key:
    prefix = PROVISIONAL_PREFIX if provisional else FINAL_PREFIX
    return enrollment_key(enrollment_id)[0], f"{prefix}{subject_key}"


def _key(key: Key) -> dict[str, str]:
    return dict(zip(("pk", "sk"), key))


def _item_key(item: dict) -> Key:
    return item["pk"], item["sk"]


def _pages(items: list, size: int) -> Iterator[list]:
    for offset in range(0, len(items), size):
        yield items[offset:offset + size]


def section_view(section: dict) -> dict:
    return {field: section[field] for field in ("id", "year_id", "grade_level", "name", "adviser_id")}


def enrollment_summary(record: dict, student: dict) -> dict:
    return {
        **{field: record[field] for field in ("id", "section_id", "year_id", "status", "locked", "start_term")},
        "lrn": student["lrn"], "full_name": student["full_name"],
    }


def _attendance(row: dict) -> dict:
    present = row["days_present"]
    return row | {"days_absent": None if present is None else max(0, row["school_days"] - present)}


def _grades(rows: Iterable[dict]) -> list[dict]:
    return [{key: value for key, value in row.items() if key != "subject_key"} | {"grade": float(row["grade"])}
            for row in rows]


def _write_conflict() -> HTTPException:
    return HTTPException(409, "Records changed or conflict with existing data. Refresh and retry.")


def _backoff(attempt: int) -> None:
    delay = min(0.1 * 2**attempt, 0.8)
    sleep(uniform(delay / 2, delay))


class AcademicStore:
    def __init__(self, table=None):
        self.table = table if table is not None else aws_workspace.records_table()
        self._commits: dict[str, bool] = {}

    def _raw(self, key: Key) -> dict | None:
        return self.table.get_item(Key=_key(key), ConsistentRead=True).get("Item")

    def _raw_many(self, keys: Iterable[Key]) -> dict[Key, dict]:
        items = {}
        for page in _pages(list(dict.fromkeys(keys)), 100):
            request = {self.table.name: {"Keys": [_key(key) for key in page], "ConsistentRead": True}}
            for attempt in range(8):
                result = self.table.meta.client.batch_get_item(RequestItems=request)
                items.update((_item_key(item), item) for item in result["Responses"].get(self.table.name, ()))
                request = result.get("UnprocessedKeys", {})
                if not request:
                    break
                if attempt < 7:
                    _backoff(attempt)
            else:
                raise HTTPException(503, "Academic records are temporarily busy. Please retry.", headers={"Retry-After": "2"})
        return items

    def _value(self, item: dict) -> dict | None:
        transaction = item.get("transaction")
        if transaction is not None:
            if transaction not in self._commits:
                self._commits[transaction] = self._raw(("ACADEMIC#COMMITS", transaction)) is not None
            if self._commits[transaction]:
                return item["pending"]
        return item.get("data")

    def get(self, key: Key) -> dict | None:
        item = self._raw(key)
        return self._value(item) if item else None

    def many(self, keys: Iterable[Key]) -> dict[Key, dict]:
        return {key: value for key, raw in self._raw_many(keys).items() if (value := self._value(raw)) is not None}

    def query(self, partition: str, prefix: str = "") -> Iterator[tuple[Key, dict]]:
        args = {
            "KeyConditionExpression": "pk = :partition",
            "ExpressionAttributeValues": {":partition": partition},
            "ConsistentRead": True,
        }
        if prefix:
            args["KeyConditionExpression"] += " AND begins_with(sk, :prefix)"
            args["ExpressionAttributeValues"][":prefix"] = prefix
        while True:
            page = self.table.query(**args)
            for raw in page["Items"]:
                if (value := self._value(raw)) is not None:
                    yield _item_key(raw), value
            if not (cursor := page.get("LastEvaluatedKey")):
                return
            args["ExclusiveStartKey"] = cursor

    def year(self, year_id: int) -> dict | None:
        return self.years((year_id,)).get(int(year_id))

    def years(self, year_ids: Iterable[int]) -> dict[int, dict]:
        requested = {int(year_id) for year_id in year_ids}
        if not requested:
            return {}
        keys = {year_id: _item_key(aws_workspace.year_key(year_id)) for year_id in requested}
        pointer = (aws_workspace.YEARS_PARTITION, aws_workspace.ACTIVE_YEAR_KEY)
        rows = self._raw_many((*keys.values(), pointer))
        active_id = rows.get(pointer, {}).get("year_id")
        return {year_id: aws_workspace.year_view(rows[key], year_id == active_id).model_dump()
                for year_id, key in keys.items() if key in rows}

    def section(self, section_id: int) -> dict | None:
        return self.get(section_key(section_id))

    def section_for(self, staff: aws_workspace.StaffIdentity, section_id: int) -> dict:
        section = self.section(section_id)
        if section is None or not self._visible(staff, section):
            raise HTTPException(404, "Section not found.")
        return section

    @staticmethod
    def _visible(staff: aws_workspace.StaffIdentity, section: dict) -> bool:
        return staff.role == "registrar" or section["adviser_id"] == staff.subject

    def sections(
        self, staff: aws_workspace.StaffIdentity, year_id: int | None = None, *, ids: Iterable[int] | None = None,
    ) -> list[dict]:
        rows: Iterable[dict]
        if ids is None:
            if year_id is None:
                rows = (row for _, row in self.query(SECTIONS, SECTION_PREFIX))
            else:
                # The uniqueness pointers are written with each section, including migrated records.
                references = self.query(SECTIONS, section_name_prefix(year_id))
                rows = self.many(section_key(row["id"]) for _, row in references).values()
        else:
            rows = self.many(map(section_key, ids)).values()
        return sorted(
            (row for row in rows if (year_id is None or row["year_id"] == year_id) and self._visible(staff, row)),
            key=lambda row: (row["year_id"], row["grade_level"], row["name"].casefold()),
        )

    def student(self, lrn: str) -> dict | None:
        return self.get(student_key(lrn))

    def enrollment(self, enrollment_id: int) -> dict | None:
        return self.get(enrollment_key(enrollment_id))

    def enrollment_for(self, staff: aws_workspace.StaffIdentity, enrollment_id: int) -> dict:
        record = self.enrollment(enrollment_id)
        if record is not None and (section := self.section(record["section_id"])) and self._visible(staff, section):
            return record
        raise HTTPException(404, "Enrollment not found.")

    def enrollments_for_lrn(self, lrn: str) -> list[dict]:
        rows = self.query(student_key(lrn)[0], YEAR_PREFIX)
        return sorted(
            self.many(enrollment_key(row["id"]) for _, row in rows).values(),
            key=lambda row: row["year_id"],
        )

    def _records_for_roster(self, pointers: Iterable[dict]) -> list[tuple[dict, dict]]:
        enrollments = self.many(enrollment_key(row["id"]) for row in pointers).values()
        students = self.many(student_key(record["lrn"]) for record in enrollments)
        return [(record, students[student_key(record["lrn"])]) for record in enrollments]

    def _roster_rows(self, section_id: int) -> Iterator[dict]:
        for _, row in self.query(section_partition(section_id), ROSTER_PREFIX):
            yield row

    def roster_has_records(self, section_id: int) -> bool:
        return next(self._roster_rows(section_id), None) is not None

    def class_records(self, section_id: int) -> list[tuple[dict, dict]]:
        return sorted(
            self._records_for_roster(self._roster_rows(section_id)),
            key=lambda pair: (pair[1]["full_name"], pair[1]["lrn"]),
        )

    def roster(self, section_id: int) -> list[dict]:
        summaries, legacy = [], []
        for row in self._roster_rows(section_id):
            (summaries if "full_name" in row else legacy).append(row)
        summaries.extend(enrollment_summary(record, student) for record, student in self._records_for_roster(legacy))
        return sorted(summaries, key=lambda row: (row["full_name"], row["lrn"]))

    def roster_learner(self, section: dict, lrn: str) -> dict | None:
        enrollment = self.get(student_year_key(lrn, section["year_id"]))
        row = self.get(roster_key(section["id"], enrollment["id"])) if enrollment else None
        if row and "full_name" not in row:
            records = self._records_for_roster([row])
            if not records or records[0][0]["section_id"] != section["id"]:
                return None
            return enrollment_summary(*records[0])
        return row

    def backfill_roster(self, section_id: int, *, apply: bool = False) -> int:
        mutation = self.begin() if apply else None
        legacy = [row for row in self._roster_rows(section_id) if "full_name" not in row]
        if mutation and legacy:
            records = self._records_for_roster(legacy)
            if len(records) != len(legacy) or any(record["section_id"] != section_id for record, _ in records):
                raise _write_conflict()
            for record, student in records:
                mutation.put(roster_key(section_id, record["id"]), enrollment_summary(record, student))
            mutation.commit()
        return len(legacy)

    def signatories(self, section_id: int) -> dict:
        return self.get(signatories_key(section_id)) or {}

    def enrollment_entries(self, enrollment_id: int, prefix: str = "") -> Iterator[tuple[Key, dict]]:
        partition = enrollment_key(enrollment_id)[0]
        if prefix and not any(prefix.startswith(kind) or kind.startswith(prefix) for kind in WORKBOOK_ENTRY_PREFIXES):
            yield from self.query(partition, prefix)
            return
        bundle_key = (partition, WORKBOOK_BUNDLE)
        if prefix:
            bundle = self.get(bundle_key) or {}
            entries = dict(self.query(partition, prefix))
        else:
            entries = dict(self.query(partition))
            bundle = entries.pop(bundle_key, {})
        # A newer workbook replaces only the matching entries; other legacy grades stay visible.
        entries.update(((partition, key), value) for key, value in bundle.items() if key.startswith(prefix))
        yield from ((key, value) for key, value in sorted(entries.items()) if value is not None)

    def enrollment_detail(
        self, record: dict, *, student: dict | None = None, section: dict | None = None,
        year: dict | None = None, include_next_enrollment: bool = True,
    ) -> dict:
        from .aws_academic_domain import student_age

        student = student if student is not None else self.student(record["lrn"])
        section = section if section is not None else self.section(record["section_id"])
        year = year if year is not None else self.year(record["year_id"])
        rows = tuple(self.enrollment_entries(record["id"]))

        def entries(prefix):
            return [row for (_, sort_key), row in rows if sort_key.startswith(prefix)]

        term_rows = list(map(_attendance, entries(ATTENDANCE_PREFIX)))
        manual_months = sorted(map(_attendance, entries(MONTH_PREFIX)), key=lambda row: (row["term"], row["month"]))
        workbook_months = list(map(_attendance, entries(WORKBOOK_PREFIX)))
        next_id = record["next_enrollment_id"]
        next_record = self.enrollment(next_id) if include_next_enrollment and next_id is not None else None
        average = record["general_average"]
        return {
            **enrollment_summary(record, student),
            "student": {
                "lrn": student["lrn"], "full_name": student["full_name"],
                **{name: student.get(name) for name in PROFILE_COLUMNS},
                "age": student_age(date.fromisoformat(student["birth_date"])) if student.get("birth_date") else None,
            },
            "section": section_view(section), "year": year,
            "school_year": year["name"], "grade_level": section["grade_level"], "section_name": section["name"],
            "grades": _grades(entries(TERM_PREFIX)), "attendance": term_rows,
            "monthly_attendance": manual_months, "workbook_attendance": workbook_months,
            **attendance_summary(term_rows, manual_months, workbook_months),
            "finals": _grades(entries(FINAL_PREFIX)),
            "provisional_finals": _grades(entries(PROVISIONAL_PREFIX)) if not record["locked"] else [],
            "general_average": float(average) if average is not None else None,
            "promotion_eligible": record["promotion_eligible"], "next_enrollment_id": next_id,
            "next_section_id": next_record["section_id"] if next_record else None,
        }

    def student_history(self, lrn: str, *, staff: aws_workspace.StaffIdentity | None = None) -> list[dict]:
        records = [record for record in self.enrollments_for_lrn(lrn) if record["locked"]]
        sections = {}
        if staff is not None and staff.role == "adviser":
            section_ids = (record["section_id"] for record in records)
            sections = {section["id"]: section for section in self.sections(staff, ids=section_ids)}
            records = [record for record in records if record["section_id"] in sections]
        student = self.student(lrn) if records else None
        return [
            self.enrollment_detail(record, student=student, section=sections.get(record["section_id"]), include_next_enrollment=False)
            for record in records
        ]

    def class_form_histories(self, students: Iterable[dict], staff: aws_workspace.StaffIdentity) -> list[list[dict]]:
        learners = list(students)
        # History pointers are keyed by learner; everything they reference can be loaded in batches.
        enrolled = {
            student["lrn"]: [enrollment_key(row["id"]) for _, row in self.query(student_key(student["lrn"])[0], YEAR_PREFIX)]
            for student in learners
        }
        records = {key: record for key, record in self.many(key for keys in enrolled.values() for key in keys).items()
                   if record["locked"]}
        sections = {section["id"]: section for section in self.sections(
            staff, ids=(record["section_id"] for record in records.values()),
        )}
        years = self.years(record["year_id"] for record in records.values() if record["section_id"] in sections)
        return [
            [
                self.enrollment_detail(
                    record, student=student, section=sections[record["section_id"]],
                    year=years[record["year_id"]], include_next_enrollment=False,
                )
                for record in sorted(
                    (records[key] for key in enrolled[student["lrn"]] if key in records),
                    key=lambda row: row["year_id"],
                )
                if record["section_id"] in sections
            ]
            for student in learners
        ]

    def begin(self) -> "AcademicMutation":
        control = self._raw(CONTROL) or {}
        self._commits.clear()
        return AcademicMutation(self, int(control.get("revision", 0)))


class AcademicMutation:
    def __init__(self, store: AcademicStore, revision: int):
        self.store = store
        self.revision = revision
        self.changes: dict[Key, dict | None] = {}
        self.renamed_students: set[str] = set()

    def put(self, key: Key, value: dict | None) -> None:
        self.changes[key] = value

    def update_student(self, previous: dict, updated: dict) -> None:
        lrn = updated["lrn"]
        self.put(student_key(lrn), updated)
        if previous["full_name"] != updated["full_name"]:
            self.renamed_students.add(lrn)

    def next_id(self, kind: str) -> int:
        key = ("ACADEMIC#COUNTERS", kind)
        counter = self.changes.get(key) or self.store.get(key) or {}
        value = int(counter.get("last_id", 0)) + 1
        if value > MAX_RECORD_ID:
            raise HTTPException(409, "No more academic record IDs are available.")
        self.put(key, {"last_id": value})
        return value

    def add_enrollment(self, section: dict, lrn: str, start_term: int = 1, status: str = "active") -> dict:
        enrollment_id = self.next_id("ENROLLMENT")
        record = {
            "id": enrollment_id, "lrn": lrn, "section_id": section["id"], "year_id": section["year_id"],
            "start_term": start_term, "status": status, "locked": False, "general_average": None,
            "promotion_eligible": None, "next_enrollment_id": None,
        }
        self.put(enrollment_key(enrollment_id), record)
        self.put(student_year_key(lrn, section["year_id"]), {"id": enrollment_id})
        return record

    def _op(self, action: str, **fields) -> dict:
        return {action: {"TableName": self.store.table.name, **fields}}

    def _put(self, key: Key, values: dict, **conditions) -> dict:
        return self._op("Put", Item={**_key(key), **values}, **conditions)

    def _transact(self, actions: list[dict]) -> None:
        request_token = uuid4().hex
        last_attempt = 4
        for attempt in range(last_attempt + 1):
            try:
                self.store.table.meta.client.transact_write_items(TransactItems=actions, ClientRequestToken=request_token)
                return
            except ClientError as error:
                reasons = cancellation_reasons(error)
                if reasons and reasons <= {"ConditionalCheckFailed", "TransactionConflict"}:
                    raise _write_conflict() from error
                # The SDK retries throttled requests, but not capacity failures inside a canceled transaction.
                if not reasons or not reasons <= CAPACITY_CANCELLATIONS or attempt == last_attempt:
                    raise
                _backoff(attempt)

    def _available(self) -> dict:
        return {
            "ConditionExpression": "(attribute_not_exists(revision) OR revision = :revision) "
                                   "AND (attribute_not_exists(writer) OR expires_at < :now)",
            "ExpressionAttributeValues": {":revision": self.revision, ":now": int(time())},
        }

    def _workbook_changes(self, pack_workbook: bool) -> dict[Key, dict | None]:
        grouped: dict[Key, dict[str, dict | None]] = {}
        for (partition, key), value in self.changes.items():
            if key.startswith(WORKBOOK_ENTRY_PREFIXES):
                grouped.setdefault((partition, WORKBOOK_BUNDLE), {})[key] = value
        if not grouped:
            return self.changes

        changes = self.changes.copy()
        stored = self.store.many(grouped)
        for bundle_key, edits in grouped.items():
            previous = stored.get(bundle_key, {})
            if pack_workbook:
                # Whole-class imports otherwise spend a transaction write on every subject and month.
                bundle = previous | edits
                for key in edits:
                    del changes[bundle_key[0], key]
            else:
                # Manual edits and single-term imports still write individual rows. Unshadow them atomically.
                bundle = {key: value for key, value in previous.items() if key not in edits}
            if bundle != previous:
                changes[bundle_key] = bundle or None
        return changes

    def _roster_projections(self, changes: dict[Key, dict | None]) -> dict[Key, dict]:
        affected = {
            record["id"]: record for (partition, sort_key), record in changes.items()
            if record is not None and partition.startswith(ENROLLMENT_PARTITION_PREFIX) and sort_key == "RECORD"
        }
        for lrn in self.renamed_students:
            for record in self.store.enrollments_for_lrn(lrn):
                affected.setdefault(record["id"], record)
        keys = {student_key(record["lrn"]) for record in affected.values()}
        students = self.store.many(keys - changes.keys())
        for key in keys & changes.keys():
            if (student := changes[key]) is not None:
                students[key] = student
        # Publish the visible summary in the same commit as the enrollment or name change.
        return {
            roster_key(record["section_id"], record["id"]): enrollment_summary(record, students[student_key(record["lrn"])])
            for record in affected.values()
        }

    def commit(self, *, pack_workbook: bool = False) -> None:
        changes = self._workbook_changes(pack_workbook)
        changes = changes | self._roster_projections(changes)
        if not changes:
            return
        next_revision = {"revision": self.revision + 1}
        if len(changes) <= TRANSACTION_PAGE:
            writes = [
                self._put(key, {"data": value}) if value is not None else self._op("Delete", Key=_key(key))
                for key, value in changes.items()
            ]
            self._transact([self._put(CONTROL, next_revision, **self._available()), *writes])
        else:
            self._commit_large(changes, next_revision)
        self.store._commits.clear()

    def _commit_large(self, changes: dict[Key, dict | None], next_revision: dict) -> None:
        # Uploads can exceed DynamoDB's transaction item limit. Stage each page under a
        # fenced writer lease and publish one marker only after every page is durable.
        # Readers see the prior data until publication, even if a Lambda invocation dies.
        transaction = uuid4().hex
        claimed = {"revision": self.revision, "writer": transaction, "expires_at": int(time()) + WRITER_LEASE_SECONDS}
        owner = {"ConditionExpression": "writer = :writer", "ExpressionAttributeValues": {":writer": transaction}}
        self._transact([self._put(CONTROL, claimed, **self._available())])
        try:
            for page in _pages(list(changes), TRANSACTION_PAGE):
                current = self.store.many(page)
                self._transact([
                    self._op("ConditionCheck", Key=_key(CONTROL), **owner),
                    *(self._put(key, {"data": current.get(key), "pending": changes[key], "transaction": transaction})
                      for key in page),
                ])
            self._transact([
                self._put(CONTROL, next_revision, **owner),
                self._put(("ACADEMIC#COMMITS", transaction), {}, ConditionExpression="attribute_not_exists(pk)"),
            ])
        except Exception:
            # Unpublished pages still expose the prior data. Release only this writer so a retry can start immediately.
            try:
                self.store.table.update_item(Key=_key(CONTROL), UpdateExpression="REMOVE writer, expires_at", **owner)
            except ClientError as error:
                if error.response["Error"]["Code"] != "ConditionalCheckFailedException":
                    logger.warning("Could not release the academic writer lease: %s", error.response["Error"]["Code"])
            except BotoCoreError as error:
                logger.warning("Could not release the academic writer lease: %s", type(error).__name__)
            raise
