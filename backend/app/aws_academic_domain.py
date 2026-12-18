import re
import unicodedata
from datetime import date, datetime
from decimal import Decimal
from typing import Annotated, Literal
from zoneinfo import ZoneInfo

from fastapi import File, HTTPException, UploadFile
from pydantic import AfterValidator, BaseModel, ConfigDict, Field, StringConstraints, ValidationError, model_validator

from .spreadsheets import SheetRow, SpreadsheetValidation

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
AdviserSubject = Annotated[str, StringConstraints(min_length=1, max_length=128)]

SUBJECTS = (
    "Filipino", "English", "Mathematics", "Science", "Araling Panlipunan",
    "Values Education", "MAPEH", "Technology and Livelihood Education",
)
SUBJECT_NAMES = {name.casefold(): name for name in SUBJECTS} | {
    "math": "Mathematics", "ap": "Araling Panlipunan", "tle": "Technology and Livelihood Education",
    "ve": "Values Education",
}


class Input(BaseModel):
    model_config = ConfigDict(extra="forbid")


class SectionCreate(Input):
    year_id: Annotated[int, Field(gt=0)]
    grade_level: GradeLevel
    name: Name
    adviser_id: AdviserSubject | None = None


class SectionAssignment(Input):
    adviser_id: AdviserSubject | None
    expected_adviser_id: AdviserSubject | None = None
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
        if self.birth_date and self.birth_date > school_today():
            raise ValueError("Birth date cannot be in the future.")
        return self


class LearnerLookup(BaseModel):
    query: Name


class SectionLearnerMatch(BaseModel):
    id: int
    lrn: str
    full_name: str


class SectionLookupResult(BaseModel):
    learner: SectionLearnerMatch | None = None
    ambiguous: bool = False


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
            eligible = self.status != "retained"
            if self.promotion_eligible is not None and self.promotion_eligible != eligible:
                raise ValueError("Promotion eligibility conflicts with the recorded placement.")
            self.promotion_eligible = eligible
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


def subject(name: str) -> tuple[str, str]:
    label = " ".join(name.split())
    canonical = SUBJECT_NAMES.get(label.casefold(), label)
    return canonical.casefold(), canonical


def unique_subjects(grades: list[GradeInput] | list[FinalInput]) -> dict:
    result = {}
    for item in grades:
        key, label = subject(item.subject)
        if key in result:
            raise HTTPException(422, f"{label} appears more than once.")
        result[key] = (label, item.grade)
    return result


def learner_name_words(name: str) -> list[str]:
    decomposed = unicodedata.normalize("NFKD", name.casefold())
    return re.findall(r"[^\W_]+", "".join(char for char in decomposed if not unicodedata.combining(char)))


def school_today() -> date:
    return datetime.now(ZoneInfo("Asia/Manila")).date()


def student_age(birth_date: date) -> int | None:
    today = school_today()
    if birth_date > today:
        return None
    birthday_pending = (today.month, today.day) < (birth_date.month, birth_date.day)
    return today.year - birth_date.year - int(birthday_pending)


def xlsx_lrn(value: object) -> object:
    if isinstance(value, int) and not isinstance(value, bool):
        return str(value)
    if isinstance(value, float) and value.is_integer():
        return str(int(value))
    return value.strip() if isinstance(value, str) else value


def sheet_model(model, row: SheetRow, values: dict, validation: SpreadsheetValidation):
    try:
        return model.model_validate(values)
    except ValidationError as error:
        for issue in error.errors(include_url=False, include_context=False, include_input=False):
            field = ".".join(map(str, issue["loc"])) or "row"
            message = issue["msg"]
            if field == "lrn":
                message = "Enter an LRN with exactly 12 digits."
                lrn = values.get("lrn")
                if isinstance(lrn, str) and lrn.isascii() and lrn.isdigit():
                    message += f" This cell has {len(lrn)} digits."
            validation.add(row.number, field, message, cell=row.cells.get(field) if row.cells else None)
        return None
