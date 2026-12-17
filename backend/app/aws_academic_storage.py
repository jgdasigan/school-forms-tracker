from collections.abc import Iterable, Iterator
from datetime import date
from hashlib import sha256
from time import time
from uuid import uuid4

from botocore.exceptions import ClientError
from fastapi import HTTPException

from . import aws_workspace
from .attendance import attendance_summary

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
TERM_PREFIX = "TERM#"
ATTENDANCE_PREFIX = "ATTENDANCE#"
MONTH_PREFIX = "MONTH#"
WORKBOOK_PREFIX = "WORKBOOK#"
FINAL_PREFIX = "FINAL#"
PROVISIONAL_PREFIX = "PROVISIONAL#"
PROFILE_COLUMNS = ("first_name", "middle_name", "last_name", "extension_name", "birth_date", "sex")
TRANSACTION_PAGE = 99
WRITER_LEASE_SECONDS = 30
MAX_RECORD_ID = 2**53 - 1


def section_key(section_id: int) -> Key:
    return SECTIONS, f"{SECTION_PREFIX}{section_id}"


def section_name_key(year_id: int, grade: int, name: str) -> Key:
    digest = sha256(name.casefold().encode()).hexdigest()
    return SECTIONS, f"NAME#{year_id}#{grade}#{digest}"


def signatories_key(section_id: int) -> Key:
    return f"ACADEMIC#SECTION#{section_id}", "SF9"


def roster_key(section_id: int, enrollment_id: int) -> Key:
    return f"ACADEMIC#SECTION#{section_id}", f"{ROSTER_PREFIX}{enrollment_id}"


def student_key(lrn: str) -> Key:
    return f"ACADEMIC#STUDENT#{lrn}", "PROFILE"


def student_year_key(lrn: str, year_id: int) -> Key:
    return student_key(lrn)[0], f"{YEAR_PREFIX}{year_id}"


def enrollment_key(enrollment_id: int) -> Key:
    return f"ACADEMIC#ENROLLMENT#{enrollment_id}", "RECORD"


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
            for _ in range(8):
                result = self.table.meta.client.batch_get_item(RequestItems=request)
                items.update((_item_key(item), item) for item in result["Responses"].get(self.table.name, ()))
                request = result.get("UnprocessedKeys", {})
                if not request:
                    break
            else:
                raise HTTPException(503, "Academic records are temporarily busy. Please retry.")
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
        year_id = int(year_id)
        year_key = aws_workspace.year_key(year_id)
        pointer_key = _item_key(aws_workspace.active_year_item(year_id))
        rows = self._raw_many((_item_key(year_key), pointer_key))
        item = rows.get(_item_key(year_key))
        if item is None:
            return None
        return aws_workspace.year_view(item, rows.get(pointer_key, {}).get("year_id") == year_id).model_dump()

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

    def sections(self, staff: aws_workspace.StaffIdentity, year_id: int | None = None) -> list[dict]:
        return sorted(
            (row for _, row in self.query(SECTIONS, SECTION_PREFIX)
             if (year_id is None or row["year_id"] == year_id) and self._visible(staff, row)),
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

    def class_records(self, section_id: int) -> list[tuple[dict, dict]]:
        rows = self.query(roster_key(section_id, 0)[0], ROSTER_PREFIX)
        enrollments = self.many(enrollment_key(row["id"]) for _, row in rows).values()
        students = self.many(student_key(record["lrn"]) for record in enrollments)
        return sorted(
            ((record, students[student_key(record["lrn"])]) for record in enrollments),
            key=lambda pair: (pair[1]["full_name"], pair[1]["lrn"]),
        )

    def signatories(self, section_id: int) -> dict:
        return self.get(signatories_key(section_id)) or {}

    def enrollment_entries(self, enrollment_id: int, prefix: str = "") -> Iterator[tuple[Key, dict]]:
        return self.query(enrollment_key(enrollment_id)[0], prefix)

    def enrollment_detail(self, record: dict, *, student: dict | None = None, section: dict | None = None) -> dict:
        from .aws_academic_domain import student_age

        student = student if student is not None else self.student(record["lrn"])
        section = section if section is not None else self.section(record["section_id"])
        year = self.year(record["year_id"])
        rows = tuple(self.enrollment_entries(record["id"]))

        def entries(prefix):
            return [row for (_, sort_key), row in rows if sort_key.startswith(prefix)]

        term_rows = list(map(_attendance, entries(ATTENDANCE_PREFIX)))
        manual_months = sorted(map(_attendance, entries(MONTH_PREFIX)), key=lambda row: (row["term"], row["month"]))
        workbook_months = list(map(_attendance, entries(WORKBOOK_PREFIX)))
        next_id = record["next_enrollment_id"]
        next_record = self.enrollment(next_id) if next_id is not None else None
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

    def student_history(self, lrn: str) -> list[dict]:
        records = [record for record in self.enrollments_for_lrn(lrn) if record["locked"]]
        student = self.student(lrn) if records else None
        return [self.enrollment_detail(record, student=student) for record in records]

    def begin(self) -> "AcademicMutation":
        control = self._raw(CONTROL) or {}
        self._commits.clear()
        return AcademicMutation(self, int(control.get("revision", 0)))


class AcademicMutation:
    def __init__(self, store: AcademicStore, revision: int):
        self.store = store
        self.revision = revision
        self.changes: dict[Key, dict | None] = {}

    def put(self, key: Key, value: dict | None) -> None:
        self.changes[key] = value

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
        pointer = {"id": enrollment_id}
        self.put(student_year_key(lrn, section["year_id"]), pointer)
        self.put(roster_key(section["id"], enrollment_id), pointer)
        return record

    def _op(self, action: str, **fields) -> dict:
        return {action: {"TableName": self.store.table.name, **fields}}

    def _put(self, key: Key, values: dict, **conditions) -> dict:
        return self._op("Put", Item={**_key(key), **values}, **conditions)

    def _transact(self, actions: list[dict]) -> None:
        try:
            self.store.table.meta.client.transact_write_items(TransactItems=actions)
        except ClientError as error:
            if error.response["Error"]["Code"] == "TransactionCanceledException":
                reasons = {reason.get("Code") for reason in error.response.get("CancellationReasons", ())} - {"None"}
                if reasons and reasons <= {"ConditionalCheckFailed", "TransactionConflict"}:
                    raise _write_conflict() from error
            raise

    def _available(self) -> dict:
        return {
            "ConditionExpression": "(attribute_not_exists(revision) OR revision = :revision) "
                                   "AND (attribute_not_exists(writer) OR expires_at < :now)",
            "ExpressionAttributeValues": {":revision": self.revision, ":now": int(time())},
        }

    def commit(self) -> None:
        if not self.changes:
            return
        next_revision = {"revision": self.revision + 1}
        if len(self.changes) <= TRANSACTION_PAGE:
            writes = [
                self._put(key, {"data": value}) if value is not None else self._op("Delete", Key=_key(key))
                for key, value in self.changes.items()
            ]
            self._transact([self._put(CONTROL, next_revision, **self._available()), *writes])
        else:
            self._commit_large(next_revision)
        self.store._commits.clear()

    def _commit_large(self, next_revision: dict) -> None:
        # Uploads can exceed DynamoDB's transaction item limit. Stage each page under a
        # fenced writer lease and publish one marker only after every page is durable.
        # Readers see the prior data until publication, even if a Lambda invocation dies.
        transaction = uuid4().hex
        claimed = {"revision": self.revision, "writer": transaction, "expires_at": int(time()) + WRITER_LEASE_SECONDS}
        owner = {"ConditionExpression": "writer = :writer", "ExpressionAttributeValues": {":writer": transaction}}
        self._transact([self._put(CONTROL, claimed, **self._available())])
        for page in _pages(list(self.changes), TRANSACTION_PAGE):
            current = self.store.many(page)
            self._transact([
                self._op("ConditionCheck", Key=_key(CONTROL), **owner),
                *(self._put(key, {"data": current.get(key), "pending": self.changes[key], "transaction": transaction})
                  for key in page),
            ])
        self._transact([
            self._put(CONTROL, next_revision, **owner),
            self._put(("ACADEMIC#COMMITS", transaction), {}, ConditionExpression="attribute_not_exists(pk)"),
        ])
