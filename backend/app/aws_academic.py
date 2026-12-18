import re
from collections import defaultdict
from typing import Annotated

from fastapi import APIRouter, Body, Depends, HTTPException, Query, UploadFile

from . import aws_staff
from .aws_academic_domain import (
    SUBJECTS, HistoryInput, LearnerLookup, LockInput, PromotionInput, ProvisionalFinalsInput,
    SectionAssignment, SectionCreate, SectionLearnerMatch, SectionLookupResult, Term, TermInput,
    learner_name_words, sheet_model, subject, unique_subjects,
)
from .aws_academic_imports import (
    HISTORY_COLUMNS, MASTERLIST_COLUMNS, TERM_COLUMNS, history_entries, new_section, put_grade, put_month,
    put_term_attendance, save_history, save_masterlist, save_term_imports, store_finals,
)
from .aws_academic_storage import (
    ATTENDANCE_PREFIX, MONTH_PREFIX, PROFILE_COLUMNS, PROVISIONAL_PREFIX, TERM_PREFIX, AcademicStore,
    enrollment_key, enrollment_summary, final_key, section_key, section_name_key, section_view, student_year_key,
)
from .aws_spreadsheets import aws_workbook_response
from .aws_transfers import spreadsheet_upload
from .aws_workspace import Registrar, Staff
from .ecr import (
    INPUT_SHEET, EcrClass, ParsedTerm, grade_terms, has_attendance, read_attendance,
    read_grade_workbook, read_masterlist, read_masterlist_for_year, read_sf9_signatories, read_term, workbook_roster,
)
from .spreadsheets import SheetRow, SpreadsheetValidation, read_template_rows, read_workbook

router = APIRouter(tags=["academic records"])
QueryTerm = Annotated[int, Query(ge=1, le=3)]
ExcelUpload = Annotated[UploadFile, Depends(spreadsheet_upload)]


def get_academic_store() -> AcademicStore:
    return AcademicStore()


Store = Annotated[AcademicStore, Depends(get_academic_store)]


def _year(store, year_id):
    year = store.year(year_id)
    if year is None:
        raise HTTPException(404, "School year not found.")
    return year


def _target(store, section):
    return EcrClass(_year(store, section["year_id"])["name"], section["grade_level"], section["name"])


def _require_locked(record: dict, locked: bool) -> None:
    if record["locked"] != locked:
        message = "Finalize and lock the record before processing year-end placement." if locked else (
            "The record is locked and can no longer be edited."
        )
        raise HTTPException(409, message)


@router.get("/sections")
def sections(user: Staff, store: Store, year_id: int | None = None):
    return list(map(section_view, store.sections(user, year_id)))


@router.post("/sections", status_code=201)
def create_section(data: SectionCreate, _user: Registrar, store: Store):
    mutation = store.begin()
    _year(store, data.year_id)
    if data.adviser_id is not None:
        aws_staff.require_adviser(data.adviser_id)
    section = new_section(store, mutation, data)
    mutation.commit()
    return section_view(section)


@router.put("/sections/{id}/adviser")
def assign_adviser(id: int, data: SectionAssignment, user: Registrar, store: Store):
    mutation = store.begin()
    section = store.section_for(user, id)
    if data.adviser_id is not None:
        aws_staff.require_adviser(data.adviser_id)
    if "expected_adviser_id" in data.model_fields_set and section["adviser_id"] != data.expected_adviser_id:
        raise HTTPException(409, "This section’s assignment has changed. Check the current assignments and try again.")
    if data.replace_section_id is not None:
        previous = store.section_for(user, data.replace_section_id)
        if (previous["id"] == id or previous["year_id"] != section["year_id"] or data.adviser_id is None
                or previous["adviser_id"] != data.adviser_id or section["adviser_id"] is not None):
            raise HTTPException(409, "Choose an unassigned replacement in the same school year.")
        mutation.put(section_key(previous["id"]), previous | {"adviser_id": None})
    section = section | {"adviser_id": data.adviser_id}
    mutation.put(section_key(id), section)
    mutation.commit()
    return section_view(section)


@router.get("/sections/{id}/students")
def section_students(id: int, user: Staff, store: Store, summary: bool = False):
    store.section_for(user, id)
    if summary:
        return {"has_records": store.roster_has_records(id)}
    return store.roster(id)


@router.post("/sections/{id}/students/lookup")
def lookup_section_learner(id: int, data: LearnerLookup, user: Staff, store: Store) -> SectionLookupResult:
    section = store.section_for(user, id)
    if re.fullmatch(r"[0-9]+", data.query):
        if len(data.query) != 12:
            return SectionLookupResult()
        learner = store.roster_learner(section, data.query)
        return SectionLookupResult(learner=SectionLearnerMatch.model_validate(learner) if learner else None)
    words = learner_name_words(data.query)
    if not words:
        return SectionLookupResult()
    exact, partial = [], []
    for learner in store.roster(id):
        name_words = learner_name_words(learner["full_name"])
        if words == name_words:
            exact.append(learner)
        elif all(any(part.startswith(word) for part in name_words) for word in words):
            partial.append(learner)
    matches = exact or partial
    return SectionLookupResult(
        ambiguous=len(matches) > 1,
        learner=SectionLearnerMatch.model_validate(matches[0]) if len(matches) == 1 else None,
    )


@router.post("/students/lookup")
def lookup_learners(data: LearnerLookup, user: Staff, store: Store):
    latest = {}
    if re.fullmatch(r"[0-9]{12}", data.query):
        records = store.enrollments_for_lrn(data.query)
        visible = {section["id"]: section for section in store.sections(user, ids=(row["section_id"] for row in records))}
        record = next((row for row in reversed(records) if row["section_id"] in visible), None)
        if record and (student := store.student(data.query)):
            latest[data.query] = enrollment_summary(record, student)
    else:
        words = data.query.casefold().replace(",", " ").split()
        visible = {section["id"]: section for section in store.sections(user)} if words else {}
        # Earliest sections come first; later visible enrollments replace them.
        for section_id in visible:
            for learner in store.roster(section_id):
                name = learner["full_name"].casefold()
                if all(word in name for word in words):
                    latest[learner["lrn"]] = learner
    candidates = sorted(latest.values(), key=lambda row: (
        row["full_name"], row["year_id"], visible[row["section_id"]]["grade_level"], visible[row["section_id"]]["name"],
    ))
    years = {year_id: _year(store, year_id)["name"] for year_id in {row["year_id"] for row in candidates[:5]}}
    return {
        "learners": [{
            "full_name": row["full_name"], "school_year": years[row["year_id"]],
            "grade_level": visible[row["section_id"]]["grade_level"],
            "section_name": visible[row["section_id"]]["name"], "locked": row["locked"],
        } for row in candidates[:5]],
        "has_more": len(candidates) > 5,
    }


def _masterlist_workbook(id: int, rows):
    return aws_workbook_response(
        f"section-{id}-masterlist.xlsx", MASTERLIST_COLUMNS, rows,
        (
            "Enter one learner per row. Format the LRN as text to preserve leading zeroes.",
            "Use the learner's full name as it should appear on school forms.",
            "Leave start_term blank to keep an existing start term or start a new enrollment at term 1.",
            "Only Grade 7 may use 3 for term-3 onboarding.",
            "Optional profile fields fill the official forms. Use YYYY-MM-DD or an Excel date for birth_date.",
            "Use Female or Male for sex. Blank fields do not erase existing data.",
            "Ask the administrator to correct existing identity details. Reuploading does not remove enrollments.",
        ),
    )


@router.get("/sections/{id}/masterlist-template")
def masterlist_template(id: int, user: Staff, store: Store):
    store.section_for(user, id)
    return _masterlist_workbook(id, ())


@router.get("/sections/{id}/masterlist")
def download_masterlist(id: int, user: Staff, store: Store):
    store.section_for(user, id)
    return _masterlist_workbook(id, (
        (student["lrn"], student["full_name"], int(record["start_term"]), *(student.get(key) for key in PROFILE_COLUMNS))
        for record, student in store.class_records(id)
    ))


def _workbook_followup(workbook, detect: bool) -> dict:
    if not detect:
        return {}
    terms = grade_terms(workbook)
    followup = {"grade_terms": terms} if terms else {}
    if has_attendance(workbook):
        followup["attendance_available"] = True
    return followup


@router.post("/sections/{id}/masterlist")
def import_masterlist(
    id: int, file: ExcelUpload, user: Staff, store: Store,
    start_term: Annotated[int | None, Query(ge=1, le=3)] = None, detect_grades: bool = False,
):
    mutation = store.begin()
    section = store.section_for(user, id)
    if start_term == 2:
        raise HTTPException(422, "Use start_term 1 or 3.")
    target = _target(store, section)

    def parse(workbook):
        roster = read_masterlist(workbook, target)
        if roster is None:
            return read_template_rows(workbook, MASTERLIST_COLUMNS[:2], MASTERLIST_COLUMNS[2:]), {}, {}
        return roster, _workbook_followup(workbook, detect_grades), read_sf9_signatories(workbook)

    rows, followup, signatories = read_workbook(file, parse)
    return save_masterlist(store, mutation, user, section, rows, signatories, start_term) | followup


@router.post("/years/{id}/masterlist")
def import_masterlist_by_workbook_section(id: int, file: ExcelUpload, user: Registrar, store: Store, detect_grades: bool = False):
    mutation = store.begin()
    year = _year(store, id)

    def parse(workbook):
        target, roster = read_masterlist_for_year(workbook, year["name"])
        return target, roster, _workbook_followup(workbook, detect_grades), read_sf9_signatories(workbook)

    target, rows, followup, signatories = read_workbook(file, parse)
    validation = SpreadsheetValidation(INPUT_SHEET)
    data = sheet_model(SectionCreate, SheetRow(28, {}, INPUT_SHEET), {
        "year_id": id, "grade_level": target.grade_level, "name": target.section,
    }, validation)
    validation.raise_if_invalid()
    reference = store.get(section_name_key(id, data.grade_level, data.name))
    section = store.section(reference["id"]) if reference else new_section(store, mutation, data)
    result = save_masterlist(store, mutation, user, section, rows, signatories)
    return result | {"section": section_view(section), "section_created": reference is None} | followup


@router.get("/sections/{id}/grade-template")
def grade_template(id: int, term: QueryTerm, user: Staff, store: Store):
    store.section_for(user, id)

    def rows():
        for record, student in store.class_records(id):
            if record["locked"] or record["start_term"] > term:
                continue
            subjects = {subject(name)[0]: name for name in SUBJECTS}
            entries = tuple(store.enrollment_entries(record["id"]))
            grades, months, days = {}, [], None
            custom_subjects = {}
            for (_, sort_key), row in entries:
                if sort_key.startswith(TERM_PREFIX):
                    custom_subjects.setdefault(row["subject_key"], row["subject"])
                    if row["term"] == term:
                        grades[row["subject_key"]] = float(row["grade"])
                elif sort_key.startswith(MONTH_PREFIX) and row["term"] == term:
                    months.append(row)
                elif sort_key.startswith(ATTENDANCE_PREFIX) and row["term"] == term:
                    days = row
            subjects.update(sorted(custom_subjects.items()))
            for index, (key, label) in enumerate(subjects.items()):
                yield (
                    student["lrn"], student["full_name"], label, grades.get(key),
                    int(days["school_days"]) if days and index == 0 else None,
                    int(days["days_present"]) if days and index == 0 else None, None,
                )
            for month in months:
                present = month["days_present"]
                yield (student["lrn"], student["full_name"], None, None, int(month["school_days"]),
                       int(present) if present is not None else None, int(month["month"]))

    return aws_workbook_response(
        f"section-{id}-term-{term}.xlsx", TERM_COLUMNS, rows(),
        (
            "Use one row per learner and subject. Leave the LRN unchanged.",
            "Enter grades from 0 to 100. Blank grades do not erase existing grades.",
            "Enter school_days and days_present together, once per learner. Days absent are calculated.",
            "To record monthly SF2 data, add a separate row for each month, with the LRN and attendance_month (1–12).",
            "Leave subject and grade blank on monthly rows. Register each month in only one term.",
            "Only eligible, unlocked learners are listed. For corrections, download a fresh template.",
        ),
    )


@router.get("/enrollments/{id}")
def get_enrollment(id: int, user: Staff, store: Store):
    return store.enrollment_detail(store.enrollment_for(user, id))


@router.put("/enrollments/{id}/terms/{term}")
def edit_term(id: int, term: Term, data: TermInput, user: Staff, store: Store):
    mutation = store.begin()
    record = store.enrollment_for(user, id)
    if term < record["start_term"]:
        raise HTTPException(422, "The term is before the learner's enrollment start term.")
    grades = unique_subjects(data.grades)
    _require_locked(record, False)
    for key, (label, grade) in grades.items():
        put_grade(mutation, id, term, key, label, grade)
    if "attendance" in data.model_fields_set:
        put_term_attendance(mutation, id, term, data.attendance)
    if "monthly_attendance" in data.model_fields_set:
        months = {entry.month: entry for entry in data.monthly_attendance or []}
        if len(months) != len(data.monthly_attendance or []):
            raise HTTPException(422, "Each attendance month can appear only once.")
        stored = {}
        for key, row in store.enrollment_entries(id, MONTH_PREFIX):
            stored[row["month"]] = row
            if row["term"] == term and row["month"] not in months:
                mutation.put(key, None)
        for month, attendance in months.items():
            put_month(mutation, id, term, attendance, stored.get(month))
    mutation.commit()
    return store.enrollment_detail(record)


@router.post("/sections/{id}/grades/import")
def import_term(id: int, term: QueryTerm, file: ExcelUpload, user: Staff, store: Store, include_attendance: bool = True):
    mutation = store.begin()
    section = store.section_for(user, id)
    target = _target(store, section)

    def parse(workbook):
        load_roster = workbook_roster(workbook, target)
        attendance = read_attendance(workbook, target, load_roster=load_roster) if include_attendance else []
        if attendance and not grade_terms(workbook, only=term):
            return {}, attendance, read_sf9_signatories(workbook), True
        ecr_term = read_term(workbook, target, term, load_roster=load_roster)
        if ecr_term is not None:
            return {term: ecr_term}, attendance, read_sf9_signatories(workbook), True
        if not include_attendance:
            raise HTTPException(422, "Retry without attendance is only available for ECR workbooks with term grades.")
        rows = read_template_rows(
            workbook, ("lrn", "subject", "grade"), ("full_name", "school_days", "days_present", "attendance_month"),
        )
        return {term: ParsedTerm(rows, [])}, [], {}, False

    terms, attendance, signatories, is_ecr = read_workbook(file, parse)
    results, workbook_count = save_term_imports(store, mutation, id, terms, signatories, attendance, pack_workbook=is_ecr)
    result = results.get(term, {"students": 0, "grades": 0, "attendance": 0})
    return result | ({"workbook_attendance": workbook_count} if workbook_count else {})


@router.post("/sections/{id}/grades/import-workbook")
def import_grade_workbook(
    id: int, file: ExcelUpload, user: Staff, store: Store, include_grades: bool = True, include_attendance: bool = True,
):
    mutation = store.begin()
    target = _target(store, store.section_for(user, id))

    def parse(workbook):
        load_roster = workbook_roster(workbook, target)
        attendance = read_attendance(workbook, target, load_roster=load_roster) if include_attendance else []
        terms = {}
        if include_grades:
            populated_terms = grade_terms(workbook) if attendance else None
            if not attendance or populated_terms:
                terms = read_grade_workbook(workbook, target, terms=populated_terms, load_roster=load_roster)
        if not terms and not attendance:
            raise HTTPException(422, "The selected workbook sheets contain no grades or attendance to import.")
        return terms, attendance, read_sf9_signatories(workbook)

    terms, attendance, signatories = read_workbook(file, parse)
    results, workbook_count = save_term_imports(store, mutation, id, terms, signatories, attendance, pack_workbook=True)
    return {"terms": results} | ({"workbook_attendance": workbook_count} if workbook_count else {})


@router.put("/enrollments/{id}/provisional-finals")
def save_provisional_finals(id: int, data: ProvisionalFinalsInput, user: Registrar, store: Store):
    mutation = store.begin()
    record = store.enrollment_for(user, id)
    grades = unique_subjects(data.grades)
    _require_locked(record, False)
    for key, _ in store.enrollment_entries(id, PROVISIONAL_PREFIX):
        mutation.put(key, None)
    for key, (label, grade) in grades.items():
        mutation.put(final_key(id, key, provisional=True), {"subject_key": key, "subject": label, "grade": grade})
    mutation.commit()
    return {"provisional_finals": [{"subject": label, "grade": float(grade)} for label, grade in grades.values()]}


@router.post("/enrollments/{id}/lock")
def lock_enrollment(id: int, user: Registrar, store: Store, data: Annotated[LockInput | None, Body()] = None):
    mutation = store.begin()
    record = store.enrollment_for(user, id)
    _require_locked(record, False)
    data = data or LockInput()
    terms = defaultdict(dict)
    for _, row in store.enrollment_entries(id, TERM_PREFIX):
        terms[row["subject_key"]][row["term"]] = row
    provisional = tuple(store.enrollment_entries(id, PROVISIONAL_PREFIX))
    if data.finals is not None:
        grades = unique_subjects(data.finals)
        missing = {next(iter(items.values()))["subject"] for key, items in terms.items() if key not in grades}
        if missing:
            raise HTTPException(422, f"Confirmed finals are missing for: {', '.join(sorted(missing))}.")
    else:
        grades = {row["subject_key"]: (row["subject"], row["grade"]) for _, row in provisional}
        if record["start_term"] != 1 and not grades:
            raise HTTPException(422, "Term-3 onboarding requires confirmed final grades.")
        if not terms and not grades:
            raise HTTPException(422, "Enter term grades or provide confirmed final grades.")
        incomplete = []
        for key, items in terms.items():
            if key in grades:
                continue
            if record["start_term"] == 1 and len(items) == 3:
                grades[key] = (items[1]["subject"], sum(item["grade"] for item in items.values()) / 3)
            else:
                incomplete.append(next(iter(items.values()))["subject"])
        if incomplete:
            raise HTTPException(422, f"Enter confirmed final grades for: {', '.join(sorted(incomplete))}.")
    record = store_finals(mutation, record, grades, data)
    for key, _ in provisional:
        mutation.put(key, None)
    mutation.commit()
    return store.enrollment_detail(record)


@router.post("/enrollments/{id}/promote")
def promote(id: int, user: Registrar, store: Store, data: Annotated[PromotionInput | None, Body()] = None):
    mutation = store.begin()
    record = store.enrollment_for(user, id)
    _require_locked(record, True)
    section_id = data.section_id if data else None
    if record["status"] != "active":
        detail = store.enrollment_detail(record)
        if (record["status"] == "completed" or record["next_enrollment_id"]) and detail["next_section_id"] == section_id:
            return detail
        raise HTTPException(409, "Year-end placement was already recorded.")
    section = store.section(record["section_id"])
    eligible = record["promotion_eligible"]
    if eligible is None:
        raise HTTPException(409, "Year-end placement requires a final promotion evaluation.")
    if section["grade_level"] == 10 and eligible:
        if section_id is not None:
            raise HTTPException(422, "Grade 10 completion does not take a destination section.")
        record = record | {"status": "completed"}
    else:
        if section_id is None:
            raise HTTPException(422, "Select a destination section for the following school year.")
        target = store.section_for(user, section_id)
        year = _year(store, record["year_id"])
        target_year = _year(store, target["year_id"])
        expected_grade = int(section["grade_level"]) + int(eligible)
        if target_year["start_year"] != year["start_year"] + 1 or target["grade_level"] != expected_grade:
            raise HTTPException(422, f"Select a Grade {expected_grade} section in the next school year.")
        reference = store.get(student_year_key(record["lrn"], target["year_id"]))
        if reference is None:
            next_record = mutation.add_enrollment(target, record["lrn"])
        else:
            next_record = store.enrollment(reference["id"])
            if next_record["section_id"] != target["id"]:
                raise HTTPException(409, "The learner is already enrolled in a different section for the following year.")
        record = record | {"next_enrollment_id": next_record["id"], "status": "promoted" if eligible else "retained"}
    mutation.put(enrollment_key(id), record)
    mutation.commit()
    return store.enrollment_detail(record)


@router.get("/history/template")
def history_template(_user: Registrar):
    return aws_workbook_response(
        "historical-grades.xlsx", HISTORY_COLUMNS, (),
        (
            "Create historical years and sections first. Use the existing section ID.",
            "Enter one row per learner and subject. Format LRNs as text to preserve leading zeroes.",
            "Optional general_average, promotion_eligible, and status may be entered once per learner.",
            "Status: active (locked, placement not recorded), promoted, retained, or completed (Grade 10 only).",
            "A recorded placement sets promotion eligibility and must agree with any explicit eligibility value.",
            "Historical records are imported as locked. Existing enrollments are never overwritten.",
        ),
    )


@router.post("/history", status_code=201)
def create_history(data: HistoryInput, _user: Registrar, store: Store):
    return store.enrollment_detail(save_history(store, [(1, data)])[0])


@router.post("/history/import", status_code=201)
def import_history(file: ExcelUpload, _user: Registrar, store: Store):
    return {"created": len(save_history(store, history_entries(file)))}
