import re
import unicodedata
from collections import defaultdict
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal
from typing import Annotated, Literal
from zoneinfo import ZoneInfo

from fastapi import APIRouter, Body, Depends, File, HTTPException, Query, UploadFile
from openpyxl import Workbook
from pydantic import AfterValidator, BaseModel, ConfigDict, Field, StringConstraints, ValidationError, model_validator
from sqlalchemy import (
    CheckConstraint,
    ForeignKey,
    ForeignKeyConstraint,
    Index,
    Numeric,
    String,
    UniqueConstraint,
    delete,
    func,
    inspect,
    select,
    update,
)
from sqlalchemy.engine import Engine
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Mapped, Session, mapped_column
from sqlalchemy.schema import AddConstraint

from .academic_year import parse_year_name
from .attendance import attendance_summary
from .auth import User, current_user, require_registrar
from .db import Base, get_db
from .ecr import (
    INPUT_SHEET, EcrClass, ParsedTerm, grade_terms, has_attendance, read_attendance,
    read_grade_workbook, read_masterlist, read_masterlist_for_year, read_sf9_signatories, read_term,
)
from .spreadsheets import SheetRow, SpreadsheetValidation, read_template_rows, read_workbook, read_xlsx, workbook_response

router = APIRouter(tags=["academic records"])
Db = Annotated[Session, Depends(get_db)]
Staff = Annotated[User, Depends(current_user)]
Registrar = Annotated[User, Depends(require_registrar)]
ExcelUpload = Annotated[UploadFile, File()]
GradeLevel = Literal[7, 8, 9, 10]
Term = Annotated[int, Field(ge=1, le=3)]
EnrollmentStatus = Literal["active", "promoted", "retained", "completed"]


def _record_text(value: str) -> str:
    if re.search(r"[\x00-\x08\x0b\x0c\x0e-\x1f]", value):
        raise ValueError("Text cannot contain control characters.")
    return " ".join(value.split())


Name = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=160),
                 AfterValidator(_record_text)]
Subject = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=100),
                    AfterValidator(_record_text)]
LRN = Annotated[str, StringConstraints(pattern=r"^[0-9]{12}$")]
GradeValue = Annotated[Decimal, Field(ge=0, le=100, decimal_places=2, allow_inf_nan=False)]

SUBJECTS = (
    "Filipino",
    "English",
    "Mathematics",
    "Science",
    "Araling Panlipunan",
    "Values Education",
    "MAPEH",
    "Technology and Livelihood Education",
)
SUBJECT_NAMES = {name.casefold(): name for name in SUBJECTS} | {
    "math": "Mathematics",
    "ap": "Araling Panlipunan",
    "tle": "Technology and Livelihood Education",
    "ve": "Values Education",
}
PROFILE_COLUMNS = ("first_name", "middle_name", "last_name", "extension_name", "birth_date", "sex")
MASTERLIST_COLUMNS = ("lrn", "full_name", "start_term", *PROFILE_COLUMNS)
TERM_COLUMNS = ("lrn", "full_name", "subject", "grade", "school_days", "days_present")
TERM_UPLOAD_COLUMNS = (*TERM_COLUMNS, "attendance_month")
HISTORY_COLUMNS = (
    "section_id", "lrn", "full_name", "subject", "final_grade",
    "general_average", "promotion_eligible", "status",
)
FINALIZATION_DESCRIPTION = (
    "SMART's default is a provisional local rule, not a DepEd conversion or rounding policy. "
    "With no confirmed finals, each recorded subject must have grades in all three terms. "
    "Its final grade is the unweighted mean of those terms. The default general average is "
    "the unweighted mean of subject finals, and default promotion eligibility requires every "
    "subject final to be at least 75. No whole-number rounding or transmutation is applied; "
    "computed decimals are stored to six decimal places. Submit confirmed finals and, "
    "when needed, a confirmed general_average or promotion_eligible to override these defaults."
)


class SchoolYear(Base):
    __tablename__ = "school_years"

    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(9), unique=True)
    start_year: Mapped[int] = mapped_column(unique=True)
    active: Mapped[bool] = mapped_column(default=False)


Index(
    "uq_school_years_single_active",
    SchoolYear.active,
    unique=True,
    sqlite_where=SchoolYear.active.is_(True),
    postgresql_where=SchoolYear.active.is_(True),
).ddl_if(dialect=("sqlite", "postgresql"))


class Section(Base):
    __tablename__ = "sections"
    __table_args__ = (
        CheckConstraint("grade_level BETWEEN 7 AND 10", name="section_grade_level"),
        UniqueConstraint("year_id", "grade_level", "name_key", name="unique_section_name"),
        UniqueConstraint("id", "year_id", name="unique_section_year"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    year_id: Mapped[int] = mapped_column(ForeignKey("school_years.id"), index=True)
    grade_level: Mapped[int]
    name: Mapped[str] = mapped_column(String(160))
    name_key: Mapped[str] = mapped_column(String(480))
    adviser_id: Mapped[int | None] = mapped_column(ForeignKey("users.id"), index=True)


class SectionSf9Signatories(Base):
    __tablename__ = "section_sf9_signatories"

    section_id: Mapped[int] = mapped_column(ForeignKey("sections.id", ondelete="CASCADE"), primary_key=True)
    school_head_name: Mapped[str | None] = mapped_column(String(160))
    adviser_name: Mapped[str | None] = mapped_column(String(160))


class Student(Base):
    __tablename__ = "students"
    __table_args__ = (CheckConstraint("length(lrn) = 12", name="student_lrn_length"),)

    lrn: Mapped[str] = mapped_column(String(12), primary_key=True)
    full_name: Mapped[str] = mapped_column(String(160))
    first_name: Mapped[str | None] = mapped_column(String(160))
    middle_name: Mapped[str | None] = mapped_column(String(160))
    last_name: Mapped[str | None] = mapped_column(String(160))
    extension_name: Mapped[str | None] = mapped_column(String(160))
    birth_date: Mapped[date | None]
    sex: Mapped[str | None] = mapped_column(String(6))


class Enrollment(Base):
    __tablename__ = "enrollments"
    __table_args__ = (
        ForeignKeyConstraint(["section_id", "year_id"], ["sections.id", "sections.year_id"]),
        UniqueConstraint("lrn", "year_id", name="unique_student_year"),
        CheckConstraint("start_term IN (1, 3)", name="enrollment_start_term"),
        CheckConstraint(
            "status IN ('active', 'promoted', 'retained', 'completed')",
            name="enrollment_status",
        ),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    lrn: Mapped[str] = mapped_column(ForeignKey("students.lrn"))
    section_id: Mapped[int] = mapped_column(index=True)
    year_id: Mapped[int] = mapped_column(ForeignKey("school_years.id"))
    start_term: Mapped[int] = mapped_column(default=1)
    status: Mapped[str] = mapped_column(String(12), default="active")
    locked: Mapped[bool] = mapped_column(default=False)
    general_average: Mapped[Decimal | None] = mapped_column(Numeric(9, 6))
    promotion_eligible: Mapped[bool | None]
    next_enrollment_id: Mapped[int | None] = mapped_column(ForeignKey("enrollments.id"))


class TermGrade(Base):
    __tablename__ = "term_grades"
    __table_args__ = (
        CheckConstraint("term BETWEEN 1 AND 3", name="term_grade_term"),
        CheckConstraint("grade BETWEEN 0 AND 100", name="term_grade_value"),
    )

    enrollment_id: Mapped[int] = mapped_column(ForeignKey("enrollments.id"), primary_key=True)
    term: Mapped[int] = mapped_column(primary_key=True)
    subject_key: Mapped[str] = mapped_column(String(300), primary_key=True)
    subject: Mapped[str] = mapped_column(String(100))
    grade: Mapped[Decimal] = mapped_column(Numeric(5, 2))


class TermAttendance(Base):
    __tablename__ = "term_attendance"
    __table_args__ = (
        CheckConstraint("term BETWEEN 1 AND 3", name="attendance_term"),
        CheckConstraint(
            "school_days BETWEEN 0 AND 366 AND days_present BETWEEN 0 AND school_days",
            name="attendance_days",
        ),
    )

    enrollment_id: Mapped[int] = mapped_column(ForeignKey("enrollments.id"), primary_key=True)
    term: Mapped[int] = mapped_column(primary_key=True)
    school_days: Mapped[int]
    days_present: Mapped[int]


class MonthlyAttendance(Base):
    __tablename__ = "monthly_attendance"
    __table_args__ = (
        CheckConstraint("term BETWEEN 1 AND 3", name="monthly_attendance_term"),
        CheckConstraint("month BETWEEN 1 AND 12", name="monthly_attendance_month"),
        CheckConstraint(
            "school_days BETWEEN 0 AND 31 AND days_present BETWEEN 0 AND 31",
            name="monthly_attendance_day_range",
        ),
    )

    enrollment_id: Mapped[int] = mapped_column(ForeignKey("enrollments.id"), primary_key=True)
    month: Mapped[int] = mapped_column(primary_key=True)
    term: Mapped[int]
    school_days: Mapped[int]
    days_present: Mapped[int | None]


class WorkbookAttendance(Base):
    __tablename__ = "workbook_attendance"
    __table_args__ = (
        CheckConstraint("month BETWEEN 1 AND 12", name="workbook_attendance_month"),
        CheckConstraint(
            "school_days BETWEEN 0 AND 31 AND days_present BETWEEN 0 AND 31",
            name="workbook_attendance_day_range",
        ),
    )

    enrollment_id: Mapped[int] = mapped_column(ForeignKey("enrollments.id", ondelete="CASCADE"), primary_key=True)
    month: Mapped[int] = mapped_column(primary_key=True)
    school_days: Mapped[int]
    days_present: Mapped[int]


def upgrade_monthly_attendance_constraints(engine: Engine) -> None:
    if engine.dialect.name not in {"sqlite", "postgresql"}:
        return
    with engine.begin() as connection:
        if connection.dialect.name == "sqlite":
            # Start an explicit transaction so SQLite can roll back the table rebuild.
            connection.exec_driver_sql("BEGIN IMMEDIATE")
        for table in (MonthlyAttendance.__table__, WorkbookAttendance.__table__):
            name = table.name
            old_check = f"{name}_days"

            def changes_needed():
                inspector = inspect(connection)
                legacy_constraint = any(check["name"] == old_check for check in inspector.get_check_constraints(name))
                requires_nullable = table.c.days_present.nullable and any(
                    column["name"] == "days_present" and not column["nullable"] for column in inspector.get_columns(name)
                )
                return legacy_constraint, requires_nullable

            legacy_constraint, requires_nullable = changes_needed()
            if not (legacy_constraint or requires_nullable):
                continue
            if connection.dialect.name == "postgresql":
                connection.exec_driver_sql(f"LOCK TABLE {name} IN ACCESS EXCLUSIVE MODE")
                legacy_constraint, requires_nullable = changes_needed()
                if legacy_constraint:
                    connection.exec_driver_sql(f"ALTER TABLE {name} DROP CONSTRAINT {old_check}")
                    constraint = next(item for item in table.constraints if item.name == f"{name}_day_range")
                    connection.execute(AddConstraint(constraint, isolate_from_table=False))
                if requires_nullable:
                    connection.exec_driver_sql(f"ALTER TABLE {name} ALTER COLUMN days_present DROP NOT NULL")
            else:
                legacy = f"{name}_legacy"
                columns = ", ".join(column.name for column in table.columns)
                connection.exec_driver_sql(f"ALTER TABLE {name} RENAME TO {legacy}")
                table.create(connection)
                connection.exec_driver_sql(f"INSERT INTO {name} ({columns}) SELECT {columns} FROM {legacy}")
                connection.exec_driver_sql(f"DROP TABLE {legacy}")


class FinalGrade(Base):
    __tablename__ = "final_grades"
    __table_args__ = (CheckConstraint("grade BETWEEN 0 AND 100", name="final_grade_value"),)

    enrollment_id: Mapped[int] = mapped_column(ForeignKey("enrollments.id"), primary_key=True)
    subject_key: Mapped[str] = mapped_column(String(300), primary_key=True)
    subject: Mapped[str] = mapped_column(String(100))
    grade: Mapped[Decimal] = mapped_column(Numeric(9, 6))


class ProvisionalFinalGrade(Base):
    __tablename__ = "provisional_final_grades"
    __table_args__ = (CheckConstraint("grade BETWEEN 0 AND 100", name="provisional_final_grade_value"),)

    enrollment_id: Mapped[int] = mapped_column(ForeignKey("enrollments.id", ondelete="CASCADE"), primary_key=True)
    subject_key: Mapped[str] = mapped_column(String(300), primary_key=True)
    subject: Mapped[str] = mapped_column(String(100))
    grade: Mapped[Decimal] = mapped_column(Numeric(5, 2))


class Input(BaseModel):
    model_config = ConfigDict(extra="forbid")


class YearCreate(Input):
    name: Name
    active: bool = False


class SectionCreate(Input):
    year_id: Annotated[int, Field(gt=0)]
    grade_level: GradeLevel
    name: Name
    adviser_id: Annotated[int, Field(gt=0)] | None = None


class SectionAssignment(Input):
    adviser_id: Annotated[int, Field(gt=0)] | None
    expected_adviser_id: Annotated[int, Field(gt=0)] | None = None
    replace_section_id: Annotated[int, Field(gt=0)] | None = None


class MasterlistRow(Input):
    lrn: LRN
    full_name: Name
    start_term: Literal[1, 3] = 1
    first_name: Name | None = None
    middle_name: Name | None = None
    last_name: Name | None = None
    extension_name: Name | None = None
    birth_date: Annotated[date, Field(ge=date(1900, 1, 1))] | None = None
    sex: Literal["Female", "Male"] | None = None

    @model_validator(mode="after")
    def validate_birth_date(self):
        if self.birth_date and self.birth_date > _school_today():
            raise ValueError("Birth date cannot be in the future.")
        return self


class GradeInput(Input):
    subject: Subject
    grade: GradeValue | None


class FinalInput(Input):
    subject: Subject
    grade: GradeValue


class AttendanceInput(Input):
    school_days: Annotated[int, Field(ge=0, le=366)]
    days_present: Annotated[int, Field(ge=0, le=366)]

    @model_validator(mode="after")
    def validate_days(self):
        if self.days_present > self.school_days:
            raise ValueError("Days present cannot exceed school days.")
        return self


class MonthlyAttendanceInput(Input):
    month: Annotated[int, Field(ge=1, le=12)]
    school_days: Annotated[int, Field(ge=0, le=31)]
    days_present: Annotated[int, Field(ge=0, le=31)] | None = None


class WorkbookAttendanceInput(MonthlyAttendanceInput):
    days_present: Annotated[int, Field(ge=0, le=31)]


class TermInput(Input):
    grades: list[GradeInput] = Field(default_factory=list, max_length=100)
    attendance: AttendanceInput | None = None
    monthly_attendance: list[MonthlyAttendanceInput] | None = Field(default=None, max_length=12)


class LockInput(Input):
    finals: list[FinalInput] | None = Field(default=None, min_length=1, max_length=100)
    general_average: GradeValue | None = None
    promotion_eligible: bool | None = None


class ProvisionalFinalsInput(Input):
    grades: list[FinalInput] = Field(max_length=100)


class PromotionInput(Input):
    section_id: Annotated[int, Field(gt=0)] | None = None


class HistoryInput(Input):
    section_id: Annotated[int, Field(gt=0)]
    lrn: LRN
    full_name: Name
    finals: list[FinalInput] = Field(min_length=1, max_length=100)
    general_average: GradeValue | None = None
    promotion_eligible: bool | None = None
    status: EnrollmentStatus = "active"

    @model_validator(mode="after")
    def apply_recorded_placement(self):
        if self.status != "active":
            # A recorded historical placement reflects the policy applied at the time.
            was_eligible = self.status != "retained"
            if self.promotion_eligible is not None and self.promotion_eligible != was_eligible:
                raise ValueError("Promotion eligibility conflicts with the recorded placement.")
            self.promotion_eligible = was_eligible
        return self


class HistoryRow(Input):
    section_id: Annotated[int, Field(gt=0)]
    lrn: LRN
    full_name: Name
    subject: Subject
    final_grade: GradeValue
    general_average: GradeValue | None = None
    promotion_eligible: bool | None = None
    status: EnrollmentStatus | None = None


def _commit(db: Session) -> None:
    try:
        db.commit()
    except IntegrityError as exc:
        db.rollback()
        raise HTTPException(409, "Records changed or conflict with existing data. Refresh and retry.") from exc


def _subject(name: str) -> tuple[str, str]:
    label = " ".join(name.split())
    canonical = SUBJECT_NAMES.get(label.casefold(), label)
    return canonical.casefold(), canonical


def _xlsx_lrn(value: object) -> object:
    if isinstance(value, int) and not isinstance(value, bool):
        return str(value)
    if isinstance(value, float) and value.is_integer():
        return str(int(value))
    return value.strip() if isinstance(value, str) else value


def _sheet_model(model, row: SheetRow, values: dict, validation: SpreadsheetValidation):
    try:
        return model.model_validate(values)
    except ValidationError as exc:
        for error in exc.errors(include_url=False, include_context=False, include_input=False):
            field = ".".join(map(str, error["loc"])) or "row"
            message = error["msg"]
            if field == "lrn":
                message = "Enter an LRN with exactly 12 digits."
                lrn = values.get("lrn")
                if isinstance(lrn, str) and lrn.isascii() and lrn.isdigit():
                    message += f" This cell has {len(lrn)} digits."
            validation.add(row.number, field, message, cell=row.cells.get(field) if row.cells else None)
        return None


def _year_view(year: SchoolYear) -> dict:
    return {"id": year.id, "name": year.name, "active": year.active, "start_year": year.start_year}


def _section_view(section: Section) -> dict:
    return {
        "id": section.id, "year_id": section.year_id, "grade_level": section.grade_level,
        "name": section.name, "adviser_id": section.adviser_id,
    }


def _section_for_user(db: Session, user: User, section_id: int) -> Section:
    query = select(Section).where(Section.id == section_id)
    if user.role != "registrar":
        query = query.where(Section.adviser_id == user.id)
    section = db.scalar(query)
    if section is None:
        raise HTTPException(404, "Section not found.")
    return section


def _ecr_class(db: Session, section: Section) -> EcrClass:
    return EcrClass(db.get(SchoolYear, section.year_id).name, section.grade_level, section.name)


def get_enrollment_for_user(db: Session, user: User, id: int) -> Enrollment:
    query = select(Enrollment).join(Section, Enrollment.section_id == Section.id).where(
        Enrollment.id == id
    )
    if user.role != "registrar":
        query = query.where(Section.adviser_id == user.id)
    enrollment = db.scalar(query)
    if enrollment is None:
        raise HTTPException(404, "Enrollment not found.")
    return enrollment


def _enrollment_summary(enrollment: Enrollment, student: Student) -> dict:
    return {
        "id": enrollment.id, "lrn": student.lrn, "full_name": student.full_name,
        "section_id": enrollment.section_id, "year_id": enrollment.year_id,
        "status": enrollment.status, "locked": enrollment.locked, "start_term": enrollment.start_term,
    }


def _school_today() -> date:
    return datetime.now(ZoneInfo("Asia/Manila")).date()


def _student_age(birth_date: date | None) -> int | None:
    if birth_date is None:
        return None
    today = _school_today()
    if birth_date > today:
        return None
    birthday_pending = (today.month, today.day) < (birth_date.month, birth_date.day)
    return today.year - birth_date.year - int(birthday_pending)


def enrollment_detail(db: Session, enrollment: Enrollment) -> dict:
    student = db.get(Student, enrollment.lrn)
    section = db.get(Section, enrollment.section_id)
    year = db.get(SchoolYear, enrollment.year_id)
    grades = db.scalars(
        select(TermGrade).where(TermGrade.enrollment_id == enrollment.id)
        .order_by(TermGrade.term, TermGrade.subject_key)
    )
    attendance = db.scalars(
        select(TermAttendance).where(TermAttendance.enrollment_id == enrollment.id)
        .order_by(TermAttendance.term)
    )
    monthly_attendance = db.scalars(
        select(MonthlyAttendance).where(MonthlyAttendance.enrollment_id == enrollment.id)
        .order_by(MonthlyAttendance.term, MonthlyAttendance.month)
    )
    workbook_attendance = db.scalars(
        select(WorkbookAttendance).where(WorkbookAttendance.enrollment_id == enrollment.id)
        .order_by(WorkbookAttendance.month)
    )
    finals = db.scalars(
        select(FinalGrade).where(FinalGrade.enrollment_id == enrollment.id)
        .order_by(FinalGrade.subject_key)
    )
    next_enrollment = (
        db.get(Enrollment, enrollment.next_enrollment_id) if enrollment.next_enrollment_id else None
    )
    term_rows = [
        {"term": item.term, "school_days": item.school_days, "days_present": item.days_present,
         "days_absent": item.school_days - item.days_present}
        for item in attendance
    ]
    manual_months = [
        {"term": item.term, "month": item.month, "school_days": item.school_days,
         "days_present": item.days_present,
         "days_absent": None if item.days_present is None else max(0, item.school_days - item.days_present)}
        for item in monthly_attendance
    ]
    workbook_months = [
        {"month": item.month, "school_days": item.school_days,
         "days_present": item.days_present, "days_absent": max(0, item.school_days - item.days_present)}
        for item in workbook_attendance
    ]
    return {
        **_enrollment_summary(enrollment, student),
        "student": {
            "lrn": student.lrn, "full_name": student.full_name,
            **{name: getattr(student, name) for name in PROFILE_COLUMNS if name != "birth_date"},
            "birth_date": student.birth_date.isoformat() if student.birth_date else None,
            "age": _student_age(student.birth_date),
        },
        "section": _section_view(section),
        "year": _year_view(year),
        "school_year": year.name,
        "grade_level": section.grade_level,
        "section_name": section.name,
        "grades": [
            {"term": item.term, "subject": item.subject, "grade": float(item.grade)} for item in grades
        ],
        "attendance": term_rows,
        "monthly_attendance": manual_months,
        "workbook_attendance": workbook_months,
        **attendance_summary(term_rows, manual_months, workbook_months),
        "finals": [{"subject": item.subject, "grade": float(item.grade)} for item in finals],
        "provisional_finals": [
            {"subject": item.subject, "grade": float(item.grade)}
            for item in _provisional_finals(db, enrollment.id)
        ] if not enrollment.locked else [],
        "general_average": (
            float(enrollment.general_average) if enrollment.general_average is not None else None
        ),
        "promotion_eligible": enrollment.promotion_eligible,
        "next_enrollment_id": enrollment.next_enrollment_id,
        "next_section_id": next_enrollment.section_id if next_enrollment is not None else None,
    }


def student_history(db: Session, lrn: str, *, adviser_id: int | None = None) -> list[dict]:
    records = select(Enrollment).join(SchoolYear, Enrollment.year_id == SchoolYear.id).where(
        Enrollment.lrn == lrn, Enrollment.locked.is_(True),
    )
    if adviser_id is not None:
        records = records.join(Section, Enrollment.section_id == Section.id).where(Section.adviser_id == adviser_id)
    return [enrollment_detail(db, record) for record in db.scalars(records.order_by(SchoolYear.start_year))]


def _class_records(db: Session, section_id: int):
    return db.execute(
        select(Enrollment, Student).join(Student, Enrollment.lrn == Student.lrn)
        .where(Enrollment.section_id == section_id).order_by(Student.full_name, Student.lrn)
    ).all()


def _activate(db: Session, year: SchoolYear) -> None:
    try:
        db.execute(update(SchoolYear).where(SchoolYear.id != year.id, SchoolYear.active.is_(True))
                   .values(active=False))
        db.execute(update(SchoolYear).where(SchoolYear.id == year.id).values(active=True))
    except IntegrityError as exc:
        db.rollback()
        raise HTTPException(409, "School-year activation changed. Refresh and retry.") from exc
    _commit(db)


@router.get("/years")
def years(_user: Staff, db: Db):
    return [_year_view(year) for year in db.scalars(select(SchoolYear).order_by(SchoolYear.start_year.desc()))]


@router.post("/years", status_code=201)
def create_year(data: YearCreate, _user: Registrar, db: Db):
    name, start_year = parse_year_name(data.name)
    if data.active:
        db.execute(update(SchoolYear).where(SchoolYear.active.is_(True)).values(active=False))
    year = SchoolYear(name=name, start_year=start_year, active=data.active)
    db.add(year)
    _commit(db)
    return _year_view(year)


@router.post("/years/{id}/activate")
def activate_year(id: int, _user: Registrar, db: Db):
    year = db.get(SchoolYear, id)
    if year is None:
        raise HTTPException(404, "School year not found.")
    _activate(db, year)
    return _year_view(year)


@router.get("/sections")
def sections(user: Staff, db: Db, year_id: int | None = None):
    query = select(Section).order_by(Section.year_id, Section.grade_level, Section.name_key)
    if year_id is not None:
        query = query.where(Section.year_id == year_id)
    if user.role != "registrar":
        query = query.where(Section.adviser_id == user.id)
    return [_section_view(section) for section in db.scalars(query)]


@router.post("/sections", status_code=201)
def create_section(data: SectionCreate, _user: Registrar, db: Db):
    if db.get(SchoolYear, data.year_id) is None:
        raise HTTPException(404, "School year not found.")
    _validate_adviser(db, data.adviser_id)
    section = Section(**data.model_dump(), name_key=data.name.casefold())
    db.add(section)
    _commit(db)
    return _section_view(section)


def _validate_adviser(db: Session, adviser_id: int | None):
    if adviser_id is not None:
        adviser = db.get(User, adviser_id)
        if adviser is None or adviser.is_deleted or adviser.role != "adviser":
            raise HTTPException(422, "Assign a staff account with the adviser role.")


@router.put("/sections/{id}/adviser")
def assign_adviser(id: int, data: SectionAssignment, user: Registrar, db: Db):
    section = _section_for_user(db, user, id)
    _validate_adviser(db, data.adviser_id)
    if "expected_adviser_id" in data.model_fields_set and section.adviser_id != data.expected_adviser_id:
        raise HTTPException(409, "This section’s assignment has changed. Check the current assignments and try again.")
    if data.replace_section_id is not None:
        previous = _section_for_user(db, user, data.replace_section_id)
        if (previous.id == id or previous.year_id != section.year_id or data.adviser_id is None
                or previous.adviser_id != data.adviser_id or section.adviser_id is not None):
            raise HTTPException(409, "Choose an unassigned replacement in the same school year.")
        _update_section_adviser(db, previous, None)
    _update_section_adviser(db, section, data.adviser_id)
    _commit(db)
    return _section_view(section)


def _update_section_adviser(db: Session, section: Section, adviser_id: int | None):
    result = db.execute(update(Section).where(
        Section.id == section.id, Section.adviser_id == section.adviser_id,
    ).values(adviser_id=adviser_id))
    if result.rowcount != 1:
        db.rollback()
        raise HTTPException(409, "This section’s assignment has changed. Check the current assignments and try again.")


@router.get("/sections/{id}/students")
def section_students(id: int, user: Staff, db: Db, summary: bool = False):
    _section_for_user(db, user, id)
    if summary:
        return {"has_records": db.scalar(select(Enrollment.id).where(Enrollment.section_id == id).limit(1)) is not None}
    return [_enrollment_summary(enrollment, student) for enrollment, student in _class_records(db, id)]


class LearnerLookup(BaseModel):
    query: Name


class SectionLearnerMatch(BaseModel):
    id: int
    lrn: str
    full_name: str


class SectionLookupResult(BaseModel):
    learner: SectionLearnerMatch | None = None
    ambiguous: bool = False


def _learner_name_words(name: str) -> list[str]:
    decomposed = unicodedata.normalize("NFKD", name.casefold())
    return re.findall(r"[^\W_]+", "".join(char for char in decomposed if not unicodedata.combining(char)))


@router.post("/sections/{id}/students/lookup")
def lookup_section_learner(id: int, data: LearnerLookup, user: Staff, db: Db) -> SectionLookupResult:
    _section_for_user(db, user, id)
    query = select(Enrollment.id, Student.lrn, Student.full_name).join(Student, Enrollment.lrn == Student.lrn)
    query = query.where(Enrollment.section_id == id)
    if re.fullmatch(r"[0-9]+", data.query):
        row = db.execute(query.where(Student.lrn == data.query)).mappings().one_or_none()
        return SectionLookupResult(learner=SectionLearnerMatch.model_validate(row) if row is not None else None)

    words = _learner_name_words(data.query)
    if not words:
        return SectionLookupResult()
    exact = []
    partial = []
    for row in db.execute(query).mappings():
        name_words = _learner_name_words(row["full_name"])
        if words == name_words:
            exact.append(row)
        elif all(any(part.startswith(word) for part in name_words) for word in words):
            partial.append(row)

    # Prefer the exact full name, but never choose between equally good matches.
    matches = exact or partial
    if len(matches) > 1:
        return SectionLookupResult(ambiguous=True)
    return SectionLookupResult(learner=SectionLearnerMatch.model_validate(matches[0]) if matches else None)


@router.post("/students/lookup")
def lookup_learners(data: LearnerLookup, user: Staff, db: Db):
    # Rank only visible enrollments so a newer record in another class cannot hide a valid match.
    matches = (
        select(
            Student.full_name, SchoolYear.name.label("school_year"), Section.grade_level,
            Section.name.label("section_name"), Enrollment.locked,
            func.row_number().over(partition_by=Student.lrn, order_by=SchoolYear.start_year.desc()).label("rank"),
        )
        .join(Enrollment, Enrollment.lrn == Student.lrn)
        .join(Section, Section.id == Enrollment.section_id)
        .join(SchoolYear, SchoolYear.id == Enrollment.year_id)
    )
    if user.role != "registrar":
        matches = matches.where(Section.adviser_id == user.id)
    if re.fullmatch(r"[0-9]{12}", data.query):
        matches = matches.where(Student.lrn == data.query)
    else:
        words = data.query.replace(",", " ").split()
        if not words:
            return {"learners": [], "has_more": False}
        matches = matches.where(*(Student.full_name.icontains(word, autoescape=True) for word in words))
    latest = matches.subquery()
    limit = 5
    learners = db.execute(
        select(latest.c.full_name, latest.c.school_year, latest.c.grade_level, latest.c.section_name, latest.c.locked)
        .where(latest.c.rank == 1)
        .order_by(latest.c.full_name, latest.c.school_year, latest.c.grade_level, latest.c.section_name)
        .limit(limit + 1)
    ).mappings().all()
    return {"learners": learners[:limit], "has_more": len(learners) > limit}


def _masterlist_workbook(id: int, rows):
    return workbook_response(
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
def masterlist_template(id: int, user: Staff, db: Db):
    _section_for_user(db, user, id)
    return _masterlist_workbook(id, ())


@router.get("/sections/{id}/masterlist")
def download_masterlist(id: int, user: Staff, db: Db):
    _section_for_user(db, user, id)
    return _masterlist_workbook(
        id, (
            (student.lrn, student.full_name, record.start_term, *(
                value.isoformat() if isinstance(value, date) else value
                for value in (getattr(student, name) for name in PROFILE_COLUMNS)
            ))
            for record, student in _class_records(db, id)
        ),
    )


def _by_lrn(db: Session, model, lrns: set[str], *conditions) -> dict:
    result = {}
    keys = sorted(lrns)
    # Keep batches below SQLite's parameter limit, including additional filters.
    for offset in range(0, len(keys), 500):
        rows = db.scalars(select(model).where(model.lrn.in_(keys[offset:offset + 500]), *conditions))
        result.update((row.lrn, row) for row in rows)
    return result


@router.post("/sections/{id}/masterlist")
def import_masterlist(
    id: int, file: ExcelUpload, user: Staff, db: Db,
    start_term: Annotated[int | None, Query(ge=1, le=3)] = None,
    detect_grades: bool = False,
):
    section = _section_for_user(db, user, id)
    if start_term == 2:
        raise HTTPException(422, "Use start_term 1 or 3.")
    target = _ecr_class(db, section)

    def parse(workbook: Workbook):
        roster = read_masterlist(workbook, target)
        if roster is None:
            return read_template_rows(workbook, MASTERLIST_COLUMNS[:2], MASTERLIST_COLUMNS[2:]), {}, {}
        return roster, _workbook_followup(workbook, detect_grades), read_sf9_signatories(workbook)

    rows, followup, signatories = read_workbook(file, parse)
    result = _save_masterlist(db, user, section, rows, signatories, start_term)
    return result | followup


def _workbook_followup(workbook: Workbook, detect: bool) -> dict[str, list[int] | bool]:
    if not detect:
        return {}
    terms = grade_terms(workbook)
    followup: dict[str, list[int] | bool] = {"grade_terms": terms} if terms else {}
    if has_attendance(workbook):
        followup["attendance_available"] = True
    return followup


@router.post("/years/{id}/masterlist")
def import_masterlist_by_workbook_section(id: int, file: ExcelUpload, user: Registrar, db: Db, detect_grades: bool = False):
    year = db.get(SchoolYear, id)
    if year is None:
        raise HTTPException(404, "School year not found.")
    def parse(workbook: Workbook):
        target, roster = read_masterlist_for_year(workbook, year.name)
        return target, roster, _workbook_followup(workbook, detect_grades), read_sf9_signatories(workbook)

    target, rows, followup, signatories = read_workbook(file, parse)
    validation = SpreadsheetValidation(INPUT_SHEET)
    data = _sheet_model(
        SectionCreate, SheetRow(28, {}, INPUT_SHEET),
        {"year_id": year.id, "grade_level": target.grade_level, "name": target.section}, validation,
    )
    validation.raise_if_invalid()
    name_key = data.name.casefold()
    section = db.scalar(select(Section).where(
        Section.year_id == year.id, Section.grade_level == data.grade_level, Section.name_key == name_key,
    ))
    section_created = section is None
    if section is None:
        section = Section(**data.model_dump(), name_key=name_key)
    result = _save_masterlist(db, user, section, rows, signatories)
    return result | {"section": _section_view(section), "section_created": section_created} | followup


def _save_sf9_signatories(db: Session, section_id: int, names: dict[str, str]) -> None:
    if not names:
        return
    with db.no_autoflush:
        signatories = db.get(SectionSf9Signatories, section_id)
    if signatories is None:
        db.add(SectionSf9Signatories(section_id=section_id, **names))
    else:
        for field, name in names.items():
            setattr(signatories, field, name)


def _save_masterlist(
    db: Session, user: User, section: Section, rows: list[SheetRow],
    signatories: dict[str, str], start_term: int | None = None,
) -> dict:
    validation = SpreadsheetValidation(rows[0].sheet)
    records = {}
    for row in rows:
        values = row.values | {"lrn": _xlsx_lrn(row.values.get("lrn"))}
        values.setdefault("start_term", start_term if start_term is not None else 1)
        if values["start_term"] in ("1", "3"):
            values["start_term"] = int(values["start_term"])
        if isinstance(values.get("sex"), str):
            sex = values["sex"].strip().lower()
            values["sex"] = {"f": "Female", "m": "Male"}.get(sex, sex.title())
        data = _sheet_model(MasterlistRow, row, values, validation)
        if data is None:
            continue
        if data.start_term == 3 and section.grade_level != 7:
            validation.add(row.number, "start_term", "Term-3 onboarding is only available for Grade 7.")
        if data.lrn in records:
            validation.add(row.number, "lrn", "Use one row per LRN.")
        else:
            records[data.lrn] = (row.number, data, "start_term" in row.values or start_term is not None)
    validation.raise_if_invalid()

    lrns = set(records)
    students = _by_lrn(db, Student, lrns)
    enrolled = _by_lrn(db, Enrollment, lrns, Enrollment.year_id == section.year_id)
    changed_profiles = set()
    for lrn, (number, data, explicit_start_term) in records.items():
        existing = enrolled.get(lrn)
        student = students.get(lrn)
        if existing and existing.section_id != section.id:
            validation.add(number, "lrn", "The learner already has an enrollment in this school year.")
        elif existing and explicit_start_term and existing.start_term != data.start_term:
            validation.add(number, "start_term", "An existing enrollment's start term cannot be changed here.")
        if student:
            profile = data.model_dump(include=set(PROFILE_COLUMNS), exclude_none=True)
            if student.full_name.casefold() != data.full_name.casefold():
                profile["full_name"] = data.full_name
            for name, value in profile.items():
                prior = getattr(student, name)
                if prior == value:
                    continue
                if user.role != "registrar" and (prior is not None or (existing and existing.locked)):
                    validation.add(number, name, "Ask the administrator to correct this learner's profile.")
                    continue
                setattr(student, name, value)
                changed_profiles.add(lrn)
    validation.raise_if_invalid()

    pending = [data for _, data, _ in records.values() if data.lrn not in enrolled]
    if section.id is None:
        db.add(section)
    db.add_all(
        Student(**data.model_dump(exclude={"start_term"}))
        for data in pending if data.lrn not in students
    )
    try:
        db.flush()
    except IntegrityError as exc:
        db.rollback()
        raise HTTPException(409, "A section or learner record changed. Refresh and retry.") from exc
    db.add_all(Enrollment(lrn=data.lrn, section_id=section.id, year_id=section.year_id, start_term=data.start_term)
               for data in pending)
    _save_sf9_signatories(db, section.id, signatories)
    _commit(db)
    unchanged = len(enrolled) - len(changed_profiles.intersection(enrolled))
    result = {"created": len(pending), "unchanged": unchanged}
    if changed_profiles:
        result["profiles_updated"] = len(changed_profiles)
    return result


@router.get("/sections/{id}/grade-template")
def grade_template(id: int, term: Annotated[int, Query(ge=1, le=3)], user: Staff, db: Db):
    _section_for_user(db, user, id)
    records = [
        (record, student) for record, student in _class_records(db, id)
        if not record.locked and record.start_term <= term
    ]
    grades = defaultdict(dict)
    for item in db.scalars(
        select(TermGrade).join(Enrollment, Enrollment.id == TermGrade.enrollment_id)
        .where(Enrollment.section_id == id, Enrollment.locked.is_(False))
        .order_by(TermGrade.subject_key, TermGrade.term)
    ):
        grades[item.enrollment_id].setdefault(item.subject_key, {})[item.term] = item
    attendance = {
        item.enrollment_id: item
        for item in db.scalars(
            select(TermAttendance).join(Enrollment, Enrollment.id == TermAttendance.enrollment_id)
            .where(Enrollment.section_id == id, Enrollment.locked.is_(False), TermAttendance.term == term)
        )
    }
    monthly = defaultdict(list)
    for item in db.scalars(
        select(MonthlyAttendance).join(Enrollment, Enrollment.id == MonthlyAttendance.enrollment_id)
        .where(Enrollment.section_id == id, Enrollment.locked.is_(False), MonthlyAttendance.term == term)
        .order_by(MonthlyAttendance.month)
    ):
        monthly[item.enrollment_id].append(item)

    def rows():
        for record, student in records:
            subjects = {_subject(name)[0]: name for name in SUBJECTS}
            for key, items in grades[record.id].items():
                subjects[key] = next(iter(items.values())).subject
            days = attendance.get(record.id)
            for index, (key, subject) in enumerate(subjects.items()):
                item = grades[record.id].get(key, {}).get(term)
                yield (
                    student.lrn, student.full_name, subject, float(item.grade) if item else None,
                    days.school_days if days and index == 0 else None,
                    days.days_present if days and index == 0 else None, None,
                )
            for month in monthly[record.id]:
                yield student.lrn, student.full_name, None, None, month.school_days, month.days_present, month.month

    return workbook_response(
        f"section-{id}-term-{term}.xlsx", TERM_UPLOAD_COLUMNS, rows(),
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
def get_enrollment(id: int, user: Staff, db: Db):
    return enrollment_detail(db, get_enrollment_for_user(db, user, id))


def _write_enrollment(db: Session, id: int, *, locked: bool) -> None:
    # A conditional write serializes grade edits with finalization on SQLite and PostgreSQL.
    result = db.execute(
        update(Enrollment).where(Enrollment.id == id, Enrollment.locked.is_(locked))
        .values(locked=locked).execution_options(synchronize_session=False)
    )
    if result.rowcount != 1:
        message = "Finalize and lock the record before processing year-end placement." if locked else (
            "The record is locked and can no longer be edited."
        )
        raise HTTPException(409, message)


def _upsert_grade(db: Session, id: int, term: int, key: str, subject: str, grade: Decimal | None):
    item = db.get(TermGrade, (id, term, key))
    if grade is None:
        if item is not None:
            db.delete(item)
    elif item is not None:
        item.grade = grade
    else:
        db.add(TermGrade(enrollment_id=id, term=term, subject_key=key, subject=subject, grade=grade))


def _upsert_attendance(db: Session, id: int, term: int, attendance: AttendanceInput | None):
    if attendance is None:
        db.execute(delete(TermAttendance).where(
            TermAttendance.enrollment_id == id, TermAttendance.term == term
        ))
        return
    item = db.get(TermAttendance, (id, term))
    if item is None:
        db.add(TermAttendance(enrollment_id=id, term=term, **attendance.model_dump()))
    else:
        item.school_days = attendance.school_days
        item.days_present = attendance.days_present


def _upsert_month(db: Session, id: int, term: int, data: MonthlyAttendanceInput):
    stored = db.get(MonthlyAttendance, (id, data.month))
    if stored is None:
        db.add(MonthlyAttendance(enrollment_id=id, term=term, **data.model_dump()))
    elif stored.term != term:
        raise HTTPException(409, f"Month {data.month} is already reported in Term {stored.term}.")
    else:
        stored.school_days = data.school_days
        stored.days_present = data.days_present


@router.put(
    "/enrollments/{id}/terms/{term}",
    description="Submit only grades to change. An explicit null grade removes that subject's term grade. "
                "Omit attendance to leave it untouched, or submit null to remove it.",
)
def edit_term(id: int, term: Term, data: TermInput, user: Staff, db: Db):
    record = get_enrollment_for_user(db, user, id)
    if term < record.start_term:
        raise HTTPException(422, "The term is before the learner's enrollment start term.")
    grades = _unique_subjects(data.grades)
    _write_enrollment(db, id, locked=False)
    for key, (subject, grade) in grades.items():
        _upsert_grade(db, id, term, key, subject, grade)
    if "attendance" in data.model_fields_set:
        _upsert_attendance(db, id, term, data.attendance)
    if "monthly_attendance" in data.model_fields_set:
        months = {entry.month: entry for entry in data.monthly_attendance or []}
        if len(months) != len(data.monthly_attendance or []):
            raise HTTPException(422, "Each attendance month can appear only once.")
        to_remove = delete(MonthlyAttendance).where(
            MonthlyAttendance.enrollment_id == id, MonthlyAttendance.term == term,
        )
        if months:
            to_remove = to_remove.where(MonthlyAttendance.month.not_in(months))
        db.execute(to_remove)
        for month in months.values():
            _upsert_month(db, id, term, month)
    _commit(db)
    return enrollment_detail(db, record)


@router.post("/sections/{id}/grades/import")
def import_term(id: int, term: Annotated[int, Query(ge=1, le=3)], file: ExcelUpload, user: Staff, db: Db, include_attendance: bool = True):
    section = _section_for_user(db, user, id)
    target = _ecr_class(db, section)

    def parse(workbook: Workbook):
        attendance = read_attendance(workbook, target) if include_attendance else []
        if attendance and term not in grade_terms(workbook):
            return {}, attendance, read_sf9_signatories(workbook)
        ecr_term = read_term(workbook, target, term)
        if ecr_term is not None:
            return {term: ecr_term}, attendance, read_sf9_signatories(workbook)
        if not include_attendance:
            raise HTTPException(422, "Retry without attendance is only available for ECR workbooks with term grades.")
        rows = read_template_rows(
            workbook, ("lrn", "subject", "grade"), ("full_name", "school_days", "days_present", "attendance_month"),
        )
        return {term: ParsedTerm(rows, [])}, [], {}

    terms, attendance, signatories = read_workbook(file, parse)
    results, workbook_count = _save_term_imports(db, id, terms, signatories, attendance)
    result = results.get(term, {"students": 0, "grades": 0, "attendance": 0})
    return result | ({"workbook_attendance": workbook_count} if workbook_count else {})


@router.post("/sections/{id}/grades/import-workbook")
def import_grade_workbook(
    id: int, file: ExcelUpload, user: Staff, db: Db, include_grades: bool = True, include_attendance: bool = True,
):
    section = _section_for_user(db, user, id)
    target = _ecr_class(db, section)

    def parse(workbook: Workbook):
        attendance = read_attendance(workbook, target) if include_attendance else []
        terms = read_grade_workbook(workbook, target) if include_grades and (not attendance or grade_terms(workbook)) else {}
        if not terms and not attendance:
            raise HTTPException(422, "The selected workbook sheets contain no grades or attendance to import.")
        return terms, attendance, read_sf9_signatories(workbook)

    terms, attendance, signatories = read_workbook(file, parse)
    results, workbook_count = _save_term_imports(db, id, terms, signatories, attendance)
    return {"terms": results} | ({"workbook_attendance": workbook_count} if workbook_count else {})


@dataclass
class TermImport:
    grades: dict[tuple[int, str], tuple[str, Decimal | None]]
    attendance: dict[int, AttendanceInput]
    monthly: dict[tuple[int, int], MonthlyAttendanceInput]
    touched: set[int]


def _import_learner(row: SheetRow, enrolled: dict[str, tuple[Enrollment, str]], validation: SpreadsheetValidation):
    learner = enrolled.get(_xlsx_lrn(row.values.get("lrn")))
    if learner is None:
        validation.add(row.number, "lrn", "Use the LRN of a learner enrolled in this section.")
        return None
    record, full_name = learner
    supplied_name = row.values.get("full_name")
    if supplied_name is not None and (
        not isinstance(supplied_name, str) or " ".join(supplied_name.split()).casefold() != full_name.casefold()
    ):
        validation.add(row.number, "full_name", "The name does not match the learner identified by the LRN.")
        return None
    if record.locked:
        validation.add(row.number, "lrn", "The learner's record is locked.")
        return None
    return record


def _validate_term(
    db: Session, term: int, rows: list[SheetRow], enrolled: dict[str, tuple[Enrollment, str]],
) -> TermImport:
    validation = SpreadsheetValidation(rows[0].sheet)
    grade_edits = {}
    attendance_edits = {}
    monthly_edits = {}
    touched = set()
    for row in rows:
        values = row.values
        month_row = "attendance_month" in values
        has_attendance = month_row or "school_days" in values or "days_present" in values
        if "grade" not in values and not has_attendance:
            continue
        record = _import_learner(row, enrolled, validation)
        if record is None:
            continue
        if record.start_term > term:
            validation.add(row.number, "lrn", "The learner was not enrolled for this term.")
            continue
        touched.add(record.id)
        if month_row:
            if "grade" in values or "subject" in values:
                validation.add(row.number, "subject", "Leave subject and grade blank for monthly attendance rows.")
                continue
            month_data = _sheet_model(MonthlyAttendanceInput, row, {
                "month": values["attendance_month"],
                **{key: values[key] for key in ("school_days", "days_present") if key in values},
            }, validation)
            if month_data is not None:
                key = (record.id, month_data.month)
                previous = db.get(MonthlyAttendance, key)
                if key in monthly_edits:
                    validation.add(row.number, "attendance_month", "Use one row per learner and month.")
                elif previous is not None and previous.term != term:
                    validation.add(row.number, "attendance_month", f"This month is already reported in Term {previous.term}.")
                else:
                    monthly_edits[key] = month_data
            continue
        if "grade" in values:
            grade = _sheet_model(
                GradeInput, row, {"subject": values.get("subject"), "grade": values["grade"]}, validation
            )
            if grade is not None:
                key, subject = _subject(grade.subject)
                if (record.id, key) in grade_edits:
                    validation.add(row.number, "subject", "Use one grade per learner and subject.")
                else:
                    grade_edits[record.id, key] = (subject, grade.grade)
        if has_attendance:
            attendance = _sheet_model(
                AttendanceInput, row, {key: values[key] for key in ("school_days", "days_present") if key in values},
                validation,
            )
            if attendance is not None:
                if record.id in attendance_edits and attendance_edits[record.id] != attendance:
                    validation.add(row.number, "school_days", "Attendance disagrees with another row for this learner.")
                else:
                    attendance_edits[record.id] = attendance
    if not touched and not validation.error_count:
        validation.add(2, "row", "Enter at least one grade or attendance entry.")
    validation.raise_if_invalid()
    return TermImport(grade_edits, attendance_edits, monthly_edits, touched)


def _save_term_imports(
    db: Session, section_id: int, terms: dict[int, ParsedTerm], signatories: dict[str, str], workbook_rows: list[SheetRow],
) -> tuple[dict[int, dict], int]:
    enrolled = {student.lrn: (record, student.full_name) for record, student in _class_records(db, section_id)}
    changes = {term: _validate_term(db, term, parsed.rows, enrolled) for term, parsed in terms.items()}
    workbook_changes = {}
    if workbook_rows:
        validation = SpreadsheetValidation(workbook_rows[0].sheet)
        checked: dict[int, Enrollment | None] = {}
        for row in workbook_rows:
            if row.number not in checked:
                checked[row.number] = _import_learner(row, enrolled, validation)
            record = checked[row.number]
            if record is not None:
                data = _sheet_model(WorkbookAttendanceInput, row, {
                    key: row.values[key] for key in ("month", "school_days", "days_present")
                }, validation)
                if data is not None:
                    workbook_changes[(record.id, data.month)] = data
        validation.raise_if_invalid()
    workbook_learners = {enrollment_id for enrollment_id, _ in workbook_changes}
    # Validate all terms before writing, and lock learners in one order across the whole workbook.
    for enrollment_id in sorted(workbook_learners.union(*(term.touched for term in changes.values()))):
        _write_enrollment(db, enrollment_id, locked=False)
    results = {}
    for term, edits in changes.items():
        for (enrollment_id, key), (subject, grade) in edits.grades.items():
            _upsert_grade(db, enrollment_id, term, key, subject, grade)
        for enrollment_id, attendance in edits.attendance.items():
            _upsert_attendance(db, enrollment_id, term, attendance)
        for (enrollment_id, _month), monthly_attendance in edits.monthly.items():
            _upsert_month(db, enrollment_id, term, monthly_attendance)
        results[term] = {"students": len(edits.touched), "grades": len(edits.grades), "attendance": len(edits.attendance)}
        if edits.monthly:
            results[term]["monthly_attendance"] = len(edits.monthly)
        if terms[term].skipped_heading_ranges:
            results[term]["skipped_heading_ranges"] = terms[term].skipped_heading_ranges
    if workbook_changes:
        stored = {
            (row.enrollment_id, row.month): row for row in db.scalars(
                select(WorkbookAttendance).where(WorkbookAttendance.enrollment_id.in_(workbook_learners))
            )
        }
        for (enrollment_id, month), data in workbook_changes.items():
            row = stored.get((enrollment_id, month))
            if row is None:
                db.add(WorkbookAttendance(enrollment_id=enrollment_id, **data.model_dump()))
            else:
                row.school_days = data.school_days
                row.days_present = data.days_present
    _save_sf9_signatories(db, section_id, signatories)
    _commit(db)
    return results, len(workbook_changes)


def _unique_subjects(grades: list[GradeInput] | list[FinalInput]) -> dict:
    result = {}
    for item in grades:
        key, subject = _subject(item.subject)
        if key in result:
            raise HTTPException(422, f"{subject} appears more than once.")
        result[key] = (subject, item.grade)
    return result


def _provisional_finals(db: Session, enrollment_id: int):
    return db.scalars(select(ProvisionalFinalGrade).where(
        ProvisionalFinalGrade.enrollment_id == enrollment_id,
    ).order_by(ProvisionalFinalGrade.subject_key))


@router.put("/enrollments/{id}/provisional-finals")
def save_provisional_finals(id: int, data: ProvisionalFinalsInput, user: Registrar, db: Db):
    get_enrollment_for_user(db, user, id)
    grades = _unique_subjects(data.grades)
    _write_enrollment(db, id, locked=False)
    db.execute(delete(ProvisionalFinalGrade).where(ProvisionalFinalGrade.enrollment_id == id))
    db.add_all(
        ProvisionalFinalGrade(enrollment_id=id, subject_key=key, subject=subject, grade=grade)
        for key, (subject, grade) in grades.items()
    )
    _commit(db)
    return {"provisional_finals": [{"subject": subject, "grade": float(grade)} for subject, grade in grades.values()]}


def _store_finals(
    db: Session, record: Enrollment, grades: dict,
    general_average: Decimal | None, promotion_eligible: bool | None,
) -> None:
    values = [value for _, value in grades.values()]
    record.general_average = general_average if general_average is not None else sum(values) / len(values)
    record.promotion_eligible = (
        promotion_eligible if promotion_eligible is not None else all(value >= 75 for value in values)
    )
    record.locked = True
    db.add_all(
        FinalGrade(enrollment_id=record.id, subject_key=key, subject=subject, grade=grade)
        for key, (subject, grade) in grades.items()
    )


@router.post("/enrollments/{id}/lock", description=FINALIZATION_DESCRIPTION)
def lock_enrollment(id: int, user: Registrar, db: Db, data: Annotated[LockInput | None, Body()] = None):
    record = get_enrollment_for_user(db, user, id)
    _write_enrollment(db, id, locked=False)
    data = data or LockInput()
    terms = defaultdict(dict)
    for item in db.scalars(select(TermGrade).where(TermGrade.enrollment_id == id)):
        terms[item.subject_key][item.term] = item
    if data.finals is not None:
        grades = _unique_subjects(data.finals)
        missing = {next(iter(items.values())).subject for key, items in terms.items() if key not in grades}
        if missing:
            raise HTTPException(422, f"Confirmed finals are missing for: {', '.join(sorted(missing))}.")
    else:
        grades = {item.subject_key: (item.subject, item.grade) for item in _provisional_finals(db, id)}
        if record.start_term != 1 and not grades:
            raise HTTPException(422, "Term-3 onboarding requires confirmed final grades.")
        if not terms and not grades:
            raise HTTPException(422, "Enter term grades or provide confirmed final grades.")
        incomplete = []
        for key, items in terms.items():
            if key in grades:
                continue
            if record.start_term == 1 and len(items) == 3:
                grades[key] = (items[1].subject, sum(item.grade for item in items.values()) / 3)
            else:
                incomplete.append(next(iter(items.values())).subject)
        if incomplete:
            raise HTTPException(422, f"Enter confirmed final grades for: {', '.join(sorted(incomplete))}.")
    _store_finals(db, record, grades, data.general_average, data.promotion_eligible)
    db.execute(delete(ProvisionalFinalGrade).where(ProvisionalFinalGrade.enrollment_id == id))
    _commit(db)
    return enrollment_detail(db, record)


@router.post(
    "/enrollments/{id}/promote",
    description="Use the immediately following school year. Eligible learners move up one grade; "
                "ineligible learners repeat their grade. An eligible Grade 10 learner completes "
                "junior high school without a destination section.",
)
def promote(id: int, user: Registrar, db: Db, data: Annotated[PromotionInput | None, Body()] = None):
    record = get_enrollment_for_user(db, user, id)
    _write_enrollment(db, id, locked=True)
    db.refresh(record)
    section_id = data.section_id if data else None
    if record.status != "active":
        detail = enrollment_detail(db, record)
        if (record.status == "completed" or record.next_enrollment_id) and detail["next_section_id"] == section_id:
            db.commit()
            return detail
        raise HTTPException(409, "Year-end placement was already recorded.")
    current_section = db.get(Section, record.section_id)
    if record.promotion_eligible is None:
        raise HTTPException(409, "Year-end placement requires a final promotion evaluation.")
    if current_section.grade_level == 10 and record.promotion_eligible:
        if section_id is not None:
            raise HTTPException(422, "Grade 10 completion does not take a destination section.")
        record.status = "completed"
    else:
        if section_id is None:
            raise HTTPException(422, "Select a destination section for the following school year.")
        target = _section_for_user(db, user, section_id)
        year = db.get(SchoolYear, record.year_id)
        target_year = db.get(SchoolYear, target.year_id)
        expected_grade = current_section.grade_level + int(record.promotion_eligible)
        if target_year.start_year != year.start_year + 1 or target.grade_level != expected_grade:
            raise HTTPException(422, f"Select a Grade {expected_grade} section in the next school year.")
        next_record = db.scalar(select(Enrollment).where(
            Enrollment.lrn == record.lrn, Enrollment.year_id == target.year_id
        ))
        if next_record is None:
            next_record = Enrollment(lrn=record.lrn, section_id=target.id, year_id=target.year_id)
            db.add(next_record)
            try:
                db.flush()
            except IntegrityError as exc:
                db.rollback()
                raise HTTPException(409, "The learner already has an enrollment for the following year.") from exc
        elif next_record.section_id != target.id:
            raise HTTPException(409, "The learner is already enrolled in a different section for the following year.")
        record.next_enrollment_id = next_record.id
        record.status = "promoted" if record.promotion_eligible else "retained"
    _commit(db)
    return enrollment_detail(db, record)


def _save_history(db: Session, entries: list[tuple[int, HistoryInput]]) -> list[Enrollment]:
    validation = SpreadsheetValidation()
    sections = {}
    known_students = _by_lrn(db, Student, {data.lrn for _, data in entries})
    supplied_names = {}
    grouped = defaultdict(set)
    prepared = []
    for number, data in entries:
        if data.section_id not in sections:
            sections[data.section_id] = db.get(Section, data.section_id)
        section = sections[data.section_id]
        if section is None:
            validation.add(number, "section_id", "Section not found.")
            continue
        if data.status == "completed" and section.grade_level != 10:
            validation.add(number, "status", "Only Grade 10 learners can be marked completed.")
        if data.lrn in grouped[section.year_id]:
            validation.add(number, "lrn", "Use only one section per learner and school year.")
        grouped[section.year_id].add(data.lrn)
        name = data.full_name
        previous = known_students[data.lrn].full_name if data.lrn in known_students else supplied_names.get(data.lrn)
        if previous is not None and previous.casefold() != name.casefold():
            validation.add(number, "full_name", "The name does not match the learner record.")
        supplied_names.setdefault(data.lrn, name)
        prepared.append((number, data, section))
    existing = {
        (year_id, lrn)
        for year_id, lrns in grouped.items()
        for lrn in _by_lrn(db, Enrollment, lrns, Enrollment.year_id == year_id)
    }
    for number, data, section in prepared:
        if (section.year_id, data.lrn) in existing:
            validation.add(number, "lrn", "An enrollment already exists for this learner and school year.")
    validation.raise_if_invalid()

    db.add_all(
        Student(lrn=lrn, full_name=name) for lrn, name in supplied_names.items() if lrn not in known_students
    )
    try:
        db.flush()
        records = [
            Enrollment(lrn=data.lrn, section_id=section.id, year_id=section.year_id, status=data.status)
            for _, data, section in prepared
        ]
        db.add_all(records)
        db.flush()
    except IntegrityError as exc:
        db.rollback()
        raise HTTPException(409, "The historical records conflict with existing data.") from exc
    for record, (_, data, _) in zip(records, prepared):
        _store_finals(db, record, _unique_subjects(data.finals), data.general_average, data.promotion_eligible)
    _commit(db)
    return records


@router.get("/history/template")
def history_template(_user: Registrar):
    return workbook_response(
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


@router.post(
    "/history",
    status_code=201,
    description="Record confirmed final grades against an existing historical section. "
                "The enrollment is locked on creation. A recorded placement determines eligibility. "
                "Otherwise, if general_average or promotion_eligible are omitted, the provisional "
                "local defaults are the mean of the supplied finals and requiring every supplied "
                "final to be at least 75.",
)
def create_history(data: HistoryInput, _user: Registrar, db: Db):
    return enrollment_detail(db, _save_history(db, [(1, data)])[0])


@router.post("/history/import", status_code=201)
def import_history(file: ExcelUpload, _user: Registrar, db: Db):
    rows = read_xlsx(file, HISTORY_COLUMNS[:5], HISTORY_COLUMNS[5:])
    validation = SpreadsheetValidation()
    groups = {}
    for row in rows:
        values = row.values | {"lrn": _xlsx_lrn(row.values.get("lrn"))}
        item = _sheet_model(HistoryRow, row, values, validation)
        if item is None:
            continue
        key = (item.section_id, item.lrn)
        if key not in groups:
            groups[key] = (
                row.number, {"section_id": item.section_id, "lrn": item.lrn, "full_name": item.full_name}, {}
            )
        _, group, grades = groups[key]
        if group["full_name"].casefold() != item.full_name.casefold():
            validation.add(row.number, "full_name", "The name disagrees with another row for this learner.")
        for field in ("general_average", "promotion_eligible", "status"):
            value = getattr(item, field)
            if value is not None and group.setdefault(field, value) != value:
                validation.add(row.number, field, "This value disagrees with another row for this learner.")
        subject_key, subject = _subject(item.subject)
        if subject_key in grades:
            validation.add(row.number, "subject", "Use one final grade per learner and subject.")
        else:
            grades[subject_key] = FinalInput(subject=subject, grade=item.final_grade)
    validation.raise_if_invalid()
    entries = []
    for number, group, grades in groups.values():
        data = _sheet_model(
            HistoryInput, SheetRow(number, {}), group | {"finals": list(grades.values())}, validation
        )
        if data is not None:
            entries.append((number, data))
    validation.raise_if_invalid()
    records = _save_history(db, entries)
    return {"created": len(records)}
