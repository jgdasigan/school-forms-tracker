from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, EmailStr, Field, StringConstraints, model_validator

Role = Literal["registrar", "adviser"]
NamePart = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=120)]


class StaffInvitation(BaseModel):
    model_config = ConfigDict(extra="forbid")

    first_name: NamePart
    last_name: NamePart
    email: EmailStr
    role: Role
    section_id: Annotated[int, Field(gt=0)] | None = None

    @property
    def name(self) -> str:
        return f"{self.first_name} {self.last_name}"

    @model_validator(mode="after")
    def validate_account(self):
        if len(self.name) > 120:
            raise ValueError("First and last names must fit within 120 characters combined.")
        if self.section_id is not None and self.role != "adviser":
            raise ValueError("Only advisers can be assigned to a section.")
        return self


class StaffInvitationResult(BaseModel):
    invitation_sent: bool
    local_password: str | None = None


class StaffSection(BaseModel):
    id: int
    year_id: int
    grade_level: int
    name: str


class StaffDirectoryEntry(BaseModel):
    id: int | str
    name: str
    email: str
    role: Role
    status: Literal["active", "pending"]
    can_resend: bool = False
    sections: list[StaffSection]
