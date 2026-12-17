from collections import defaultdict
from dataclasses import dataclass, field
from decimal import Decimal

from fastapi import HTTPException

from .aws_academic_domain import (
    AttendanceInput, FinalInput, GradeInput, HistoryInput, HistoryRow, MasterlistRow,
    MonthlyAttendanceInput, WorkbookAttendanceInput, sheet_model, subject, unique_subjects, xlsx_lrn,
)
from .aws_academic_storage import (
    PROFILE_COLUMNS, AcademicMutation, AcademicStore, enrollment_key, final_key, monthly_attendance_key,
    section_key, section_name_key, signatories_key, student_key, student_year_key, term_attendance_key,
    term_grade_key, workbook_attendance_key,
)
from .ecr import ParsedTerm
from .spreadsheets import SheetRow, SpreadsheetValidation, read_xlsx

MASTERLIST_COLUMNS = ("lrn", "full_name", "start_term", *PROFILE_COLUMNS)
TERM_COLUMNS = ("lrn", "full_name", "subject", "grade", "school_days", "days_present", "attendance_month")
HISTORY_COLUMNS = (
    "section_id", "lrn", "full_name", "subject", "final_grade",
    "general_average", "promotion_eligible", "status",
)


def new_section(store: AcademicStore, mutation: AcademicMutation, data) -> dict:
    key = section_name_key(data.year_id, data.grade_level, data.name)
    if store.get(key) is not None:
        raise HTTPException(409, "Records changed or conflict with existing data. Refresh and retry.")
    section_id = mutation.next_id("SECTION")
    record = data.model_dump() | {"id": section_id}
    mutation.put(section_key(section_id), record)
    mutation.put(key, {"id": section_id})
    return record


def put_signatories(store: AcademicStore, mutation: AcademicMutation, section_id: int, names: dict) -> None:
    if names:
        previous = store.signatories(section_id)
        updated = previous | names
        if updated != previous:
            mutation.put(signatories_key(section_id), updated)


def save_masterlist(store, mutation, staff, section, rows, signatories, start_term=None) -> dict:
    validation = SpreadsheetValidation(rows[0].sheet)
    records = {}
    for row in rows:
        values = row.values | {"lrn": xlsx_lrn(row.values.get("lrn"))}
        values.setdefault("start_term", start_term if start_term is not None else 1)
        if values["start_term"] in ("1", "3"):
            values["start_term"] = int(values["start_term"])
        if isinstance(values.get("sex"), str):
            sex = values["sex"].strip().lower()
            values["sex"] = {"f": "Female", "m": "Male"}.get(sex, sex.title())
        data = sheet_model(MasterlistRow, row, values, validation)
        if data is None:
            continue
        if data.start_term == 3 and section["grade_level"] != 7:
            validation.add(row.number, "start_term", "Term-3 onboarding is only available for Grade 7.")
        if data.lrn in records:
            validation.add(row.number, "lrn", "Use one row per LRN.")
        else:
            records[data.lrn] = (row.number, data, "start_term" in row.values or start_term is not None)
    validation.raise_if_invalid()

    section_id, year_id = section["id"], section["year_id"]
    students = store.many(student_key(lrn) for lrn in records)
    enrolled = store.many(student_year_key(lrn, year_id) for lrn in records)
    enrollments = store.many(enrollment_key(item["id"]) for item in enrolled.values())
    created = unchanged = updated = 0
    for lrn, (number, data, explicit_start_term) in records.items():
        profile_key = student_key(lrn)
        student = students.get(profile_key)
        reference = enrolled.get(student_year_key(lrn, year_id))
        existing = enrollments[enrollment_key(reference["id"])] if reference else None
        if existing and existing["section_id"] != section_id:
            validation.add(number, "lrn", "The learner already has an enrollment in this school year.")
        elif existing and explicit_start_term and existing["start_term"] != data.start_term:
            validation.add(number, "start_term", "An existing enrollment's start term cannot be changed here.")

        profile_changed = False
        if student:
            profile = data.model_dump(mode="json", include=set(PROFILE_COLUMNS), exclude_none=True)
            if student["full_name"].casefold() != data.full_name.casefold():
                profile["full_name"] = data.full_name
            edits = {}
            for name, value in profile.items():
                prior = student.get(name)
                if prior == value:
                    continue
                if staff.role != "registrar" and (prior is not None or (existing and existing["locked"])):
                    validation.add(number, name, "Ask the administrator to correct this learner's profile.")
                    continue
                edits[name] = value
            if edits:
                mutation.update_student(student, student | edits)
                profile_changed = True
                updated += 1
        else:
            mutation.put(profile_key, data.model_dump(mode="json", exclude={"start_term"}))
        if existing:
            unchanged += int(not profile_changed)
        else:
            mutation.add_enrollment(section, lrn, data.start_term)
            created += 1
    validation.raise_if_invalid()
    put_signatories(store, mutation, section_id, signatories)
    mutation.commit()
    result = {"created": created, "unchanged": unchanged}
    if updated:
        result["profiles_updated"] = updated
    return result


def put_grade(mutation, enrollment_id: int, term: int, key: str, label: str, grade: Decimal | None) -> None:
    mutation.put(term_grade_key(enrollment_id, term, key), None if grade is None else {
        "term": term, "subject_key": key, "subject": label, "grade": grade,
    })


def put_term_attendance(mutation, enrollment_id: int, term: int, data: AttendanceInput | None) -> None:
    mutation.put(term_attendance_key(enrollment_id, term), data.model_dump() | {"term": term} if data else None)


def put_month(mutation, enrollment_id: int, term: int, data: MonthlyAttendanceInput, prior: dict | None) -> None:
    if prior and prior["term"] != term:
        raise HTTPException(409, f"Month {data.month} is already reported in Term {prior['term']}.")
    mutation.put(monthly_attendance_key(enrollment_id, data.month), data.model_dump() | {"term": term})


@dataclass
class TermImport:
    grades: dict[tuple[int, str], tuple[str, Decimal | None]] = field(default_factory=dict)
    attendance: dict[int, AttendanceInput] = field(default_factory=dict)
    monthly: dict[tuple[int, int], tuple[int, MonthlyAttendanceInput]] = field(default_factory=dict)
    touched: set[int] = field(default_factory=set)


def _import_learner(row, enrolled, validation):
    learner = enrolled.get(xlsx_lrn(row.values.get("lrn")))
    if learner is None:
        validation.add(row.number, "lrn", "Use the LRN of a learner enrolled in this section.")
        return None
    supplied_name = row.values.get("full_name")
    if supplied_name is not None and (
        not isinstance(supplied_name, str) or " ".join(supplied_name.split()).casefold() != learner["full_name"].casefold()
    ):
        validation.add(row.number, "full_name", "The name does not match the learner identified by the LRN.")
        return None
    if learner["locked"]:
        validation.add(row.number, "lrn", "The learner's record is locked.")
        return None
    return learner


def _validate_term(term, rows, enrolled):
    validation = SpreadsheetValidation(rows[0].sheet)
    edits = TermImport()
    for row in rows:
        values = row.values
        month_row = "attendance_month" in values
        has_attendance = month_row or "school_days" in values or "days_present" in values
        if "grade" not in values and not has_attendance:
            continue
        record = _import_learner(row, enrolled, validation)
        if record is None:
            continue
        if record["start_term"] > term:
            validation.add(row.number, "lrn", "The learner was not enrolled for this term.")
            continue
        enrollment_id = int(record["id"])
        edits.touched.add(enrollment_id)
        if month_row:
            if "grade" in values or "subject" in values:
                validation.add(row.number, "subject", "Leave subject and grade blank for monthly attendance rows.")
                continue
            month_data = sheet_model(MonthlyAttendanceInput, row, {
                "month": values["attendance_month"],
                **{key: values[key] for key in ("school_days", "days_present") if key in values},
            }, validation)
            if month_data is not None:
                key = (enrollment_id, month_data.month)
                if key in edits.monthly:
                    validation.add(row.number, "attendance_month", "Use one row per learner and month.")
                else:
                    edits.monthly[key] = row.number, month_data
            continue
        if "grade" in values:
            grade = sheet_model(
                GradeInput, row, {"subject": values.get("subject"), "grade": values["grade"]}, validation,
            )
            if grade is not None:
                key, label = subject(grade.subject)
                if (enrollment_id, key) in edits.grades:
                    validation.add(row.number, "subject", "Use one grade per learner and subject.")
                else:
                    edits.grades[enrollment_id, key] = (label, grade.grade)
        if has_attendance:
            attendance = sheet_model(
                AttendanceInput, row, {key: values[key] for key in ("school_days", "days_present") if key in values},
                validation,
            )
            if attendance is not None:
                if enrollment_id in edits.attendance and edits.attendance[enrollment_id] != attendance:
                    validation.add(row.number, "school_days", "Attendance disagrees with another row for this learner.")
                else:
                    edits.attendance[enrollment_id] = attendance
    if not edits.touched and not validation.error_count:
        validation.add(2, "row", "Enter at least one grade or attendance entry.")
    validation.raise_if_invalid()
    return edits


def save_term_imports(
    store: AcademicStore, mutation: AcademicMutation, section_id: int, terms: dict[int, ParsedTerm],
    signatories: dict[str, str], workbook_rows: list[SheetRow], *, pack_workbook: bool = False,
) -> tuple[dict, int]:
    # Roster summaries already contain the import identity, name, starting term, and lock status.
    enrolled = {row["lrn"]: row for row in store.roster(section_id)}
    changes = {term: _validate_term(term, parsed.rows, enrolled) for term, parsed in terms.items()}
    months = store.many(monthly_attendance_key(*key) for edits in changes.values() for key in edits.monthly)
    month_terms = {key: value["term"] for key, value in months.items()}
    for term, edits in changes.items():
        validation = SpreadsheetValidation(terms[term].rows[0].sheet)
        for key, (number, _) in edits.monthly.items():
            previous = month_terms.setdefault(monthly_attendance_key(*key), term)
            if previous != term:
                validation.add(number, "attendance_month", f"This month is already reported in Term {previous}.")
        validation.raise_if_invalid()
    workbook_changes = {}
    if workbook_rows:
        validation = SpreadsheetValidation(workbook_rows[0].sheet)
        checked = {}
        for row in workbook_rows:
            if row.number not in checked:
                checked[row.number] = _import_learner(row, enrolled, validation)
            record = checked[row.number]
            if record is not None:
                data = sheet_model(WorkbookAttendanceInput, row, {
                    key: row.values[key] for key in ("month", "school_days", "days_present")
                }, validation)
                if data is not None:
                    workbook_changes[(record["id"], data.month)] = data
        validation.raise_if_invalid()
    results = {}
    for term, edits in changes.items():
        for (enrollment_id, key), (label, grade) in edits.grades.items():
            put_grade(mutation, enrollment_id, term, key, label, grade)
        for enrollment_id, attendance in edits.attendance.items():
            put_term_attendance(mutation, enrollment_id, term, attendance)
        for (enrollment_id, month), (_, attendance) in edits.monthly.items():
            key = monthly_attendance_key(enrollment_id, month)
            put_month(mutation, enrollment_id, term, attendance, months.get(key))
        result = {"students": len(edits.touched), "grades": len(edits.grades), "attendance": len(edits.attendance)}
        if edits.monthly:
            result["monthly_attendance"] = len(edits.monthly)
        if terms[term].skipped_heading_ranges:
            result["skipped_heading_ranges"] = terms[term].skipped_heading_ranges
        results[term] = result
    for (enrollment_id, month), data in workbook_changes.items():
        mutation.put(workbook_attendance_key(enrollment_id, month), data.model_dump())
    put_signatories(store, mutation, section_id, signatories)
    mutation.commit(pack_workbook=pack_workbook)
    return results, len(workbook_changes)


def store_finals(mutation: AcademicMutation, record: dict, grades: dict, data: HistoryInput) -> dict:
    values = [value for _, value in grades.values()]
    general_average = data.general_average if data.general_average is not None else sum(values) / len(values)
    promotion_eligible = data.promotion_eligible if data.promotion_eligible is not None else all(v >= 75 for v in values)
    precision = Decimal("0.000001")
    for key, (label, grade) in grades.items():
        mutation.put(final_key(record["id"], key), {
            "subject_key": key, "subject": label, "grade": grade.quantize(precision),
        })
    record = record | {
        "locked": True, "general_average": general_average.quantize(precision), "promotion_eligible": promotion_eligible,
    }
    mutation.put(enrollment_key(record["id"]), record)
    return record


def history_entries(file) -> list[tuple[int, HistoryInput]]:
    rows = read_xlsx(file, HISTORY_COLUMNS[:5], HISTORY_COLUMNS[5:])
    validation = SpreadsheetValidation()
    groups = {}
    for row in rows:
        values = row.values | {"lrn": xlsx_lrn(row.values.get("lrn"))}
        item = sheet_model(HistoryRow, row, values, validation)
        if item is None:
            continue
        key = (item.section_id, item.lrn)
        if key not in groups:
            groups[key] = (
                row.number, {"section_id": item.section_id, "lrn": item.lrn, "full_name": item.full_name}, {},
            )
        _, group, grades = groups[key]
        if group["full_name"].casefold() != item.full_name.casefold():
            validation.add(row.number, "full_name", "The name disagrees with another row for this learner.")
        for field in ("general_average", "promotion_eligible", "status"):
            value = getattr(item, field)
            if value is not None and group.setdefault(field, value) != value:
                validation.add(row.number, field, "This value disagrees with another row for this learner.")
        key, label = subject(item.subject)
        if key in grades:
            validation.add(row.number, "subject", "Use one final grade per learner and subject.")
        else:
            grades[key] = FinalInput(subject=label, grade=item.final_grade)
    validation.raise_if_invalid()
    entries = []
    for number, group, grades in groups.values():
        data = sheet_model(HistoryInput, SheetRow(number, {}), group | {"finals": list(grades.values())}, validation)
        if data is not None:
            entries.append((number, data))
    validation.raise_if_invalid()
    return entries


def save_history(store: AcademicStore, entries: list[tuple[int, HistoryInput]]) -> list[dict]:
    mutation = store.begin()
    validation = SpreadsheetValidation()
    sections = store.many(section_key(data.section_id) for _, data in entries)
    students = store.many(student_key(data.lrn) for _, data in entries)
    supplied_names = {}
    grouped = defaultdict(set)
    prepared = []
    for number, data in entries:
        section = sections.get(section_key(data.section_id))
        if section is None:
            validation.add(number, "section_id", "Section not found.")
            continue
        if data.status == "completed" and section["grade_level"] != 10:
            validation.add(number, "status", "Only Grade 10 learners can be marked completed.")
        if data.lrn in grouped[section["year_id"]]:
            validation.add(number, "lrn", "Use only one section per learner and school year.")
        grouped[section["year_id"]].add(data.lrn)
        name = data.full_name
        previous = students.get(student_key(data.lrn), {}).get("full_name", supplied_names.get(data.lrn))
        if previous is not None and previous.casefold() != name.casefold():
            validation.add(number, "full_name", "The name does not match the learner record.")
        supplied_names.setdefault(data.lrn, name)
        prepared.append((number, data, section))
    existing = store.many(student_year_key(lrn, year_id) for year_id, lrns in grouped.items() for lrn in lrns)
    for number, data, section in prepared:
        if student_year_key(data.lrn, section["year_id"]) in existing:
            validation.add(number, "lrn", "An enrollment already exists for this learner and school year.")
    validation.raise_if_invalid()
    for lrn, name in supplied_names.items():
        if student_key(lrn) not in students:
            mutation.put(student_key(lrn), {"lrn": lrn, "full_name": name})
    records = [
        store_finals(mutation, mutation.add_enrollment(section, data.lrn, status=data.status),
                     unique_subjects(data.finals), data)
        for _, data, section in prepared
    ]
    mutation.commit()
    return records
